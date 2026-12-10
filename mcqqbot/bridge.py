"""MC 与 QQ 群之间的桥接核心。

线程模型：

* MCDR 回调线程（任务执行器）调用 :meth:`Bridge.on_mc_chat`，只做格式化和入队；
* QQ 网关线程调用 :meth:`Bridge.on_qq_event`，只做校验、去重和投递到游戏；
* 独立的发送线程按群做限速、被动优先/主动兜底、失败重试。

这样任何一端卡住都不会阻塞服务器的 tick 或 QQ 网关的读取。
"""

from __future__ import annotations

import logging
import queue
import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Protocol, Sequence, Tuple

from .config import AppConfig
from .minecraft import normalize_message, qq_chat_component, tellraw
from .qq.errors import QQApiError
from .qq.models import GroupMessage
from .state import StateStore
from .templates import TemplateError, render
from .text import normalize, render_mentions, shorten_openid

__all__ = ['Bridge', 'Outgoing', 'PassiveWindow', 'GroupSender']

_DEDUPE_TTL_SECONDS = 600.0
_DEDUPE_MAX_SIZE = 2048
_MERGE_BATCH_LIMIT = 50
_COMMAND_MAX_LENGTH = 256
_MAX_BATCH_COMMANDS = 20
_COMMAND_CAPTURE_QUIET_SECONDS = 0.8
_COMMAND_CAPTURE_MAX_SECONDS = 5.0
_COMMAND_CAPTURE_MAX_LINES = 50
_IGNORED_SERVER_OUTPUT = frozenset({'No player was found'})
_COMMAND_BATCH_SEPARATOR = re.compile(r'\s+/\s+')
_KNOWN_COMMAND_NAMES = frozenset({
    'help', '?', '帮助',
    'status', '状态',
    'whoami', 'id', '我的openid', '我的id',
    'send', '发送',
    'cmd', 'command', '命令',
    'mcdr', 'mcdr命令',
})


class GroupSender(Protocol):
    """发送端接口，便于用假客户端做单元测试。"""

    def send_group_message(
        self,
        group_openid: str,
        content: str,
        *,
        msg_id: Optional[str] = None,
        msg_seq: Optional[int] = None,
    ) -> Dict[str, Any]: ...


@dataclass
class Outgoing:
    group_openid: str
    content: str
    created_at: float
    source: str = 'chat'  # chat / command / notify


@dataclass
class PassiveWindow:
    """一次 @ 消息打开的被动回复窗口。"""

    msg_id: str
    expires_at: float
    sent: int = 0


@dataclass
class _CommandCapture:
    reply: Callable[[str], None]
    commands: List[str]
    deadline: float
    groups: List[List[str]]
    server_lines: List[str]
    errors: List[str]
    stdin_indices: List[int]
    pending_mcdr: int = 0
    has_server_commands: bool = False
    direct: bool = False
    timer: Optional[threading.Timer] = None


class Bridge:
    def __init__(
        self,
        config: AppConfig,
        sender: GroupSender,
        *,
        mc_sink: Callable[[str], None],
        command_sink: Optional[Callable[[str], None]] = None,
        mcdr_command_sink: Optional[Callable[[str, Callable[[str], None]], None]] = None,
        rcon_sink: Optional[Callable[[str], Tuple[bool, str]]] = None,
        logger: Optional[logging.Logger] = None,
        state: Optional[StateStore] = None,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
        status_provider: Optional[Callable[[], str]] = None,
    ):
        self.config = config
        self._sender = sender
        self._mc_sink = mc_sink
        self._command_sink = command_sink
        self._mcdr_command_sink = mcdr_command_sink
        self._rcon_sink = rcon_sink
        self._status_provider = status_provider
        self._bot_openid = ''
        self._bot_name = ''
        self.logger = logger or logging.getLogger('mcqqbot.bridge')
        self._state = state or StateStore(logger=self.logger)
        self._clock = clock
        self._sleep = sleep

        self._queue: 'queue.Queue[Optional[Outgoing]]' = queue.Queue(maxsize=config.qq.max_queue_size)
        self._stop = threading.Event()
        self._worker: Optional[threading.Thread] = None
        self._started_at = 0.0

        self._lock = threading.RLock()
        self._windows: Dict[str, PassiveWindow] = {}
        self._last_sent: Dict[str, float] = {}
        self._seen: 'OrderedDict[str, float]' = OrderedDict()
        self._warn_times: Dict[str, float] = {}
        self._members: Dict[str, str] = {}
        self._member_limit = 200
        self._command_capture: Optional[_CommandCapture] = None
        self._command_capture_lock = threading.Lock()
        self._block_patterns = [re.compile(pattern) for pattern in config.bridge.block_patterns]
        self._url_pattern = re.compile(r'(?:https?://|www\.)[^\s\u3000]+', re.IGNORECASE)
        self._template_error_logged = False

        self.sent = 0
        self.failed = 0
        self.dropped = 0

    # -------------------------------------------------------------- 生命周期

    def start(self) -> None:
        if self._worker is not None and self._worker.is_alive():
            return
        self._stop.clear()
        self._started_at = self._clock()
        self._worker = threading.Thread(target=self._worker_loop, name='McQQBot-Sender', daemon=True)
        self._worker.start()

    def stop(self, timeout: float = 3.0) -> None:
        with self._command_capture_lock:
            capture = self._command_capture
            self._command_capture = None
            if capture is not None and capture.timer is not None:
                capture.timer.cancel()
        self._stop.set()
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
        worker = self._worker
        if worker is not None:
            worker.join(timeout)
        self._worker = None

    @property
    def running(self) -> bool:
        return self._worker is not None and self._worker.is_alive()

    # ------------------------------------------------------------ 游戏 → QQ

    def on_mc_chat(self, player: str, message: str) -> None:
        """玩家聊天入队；格式化与过滤都在这里完成。"""
        bridge = self.config.bridge
        if not bridge.mc_to_qq:
            return
        groups = [group for group in self.config.qq.group_openids if group]
        if not groups:
            return

        text = normalize_message(message, bridge.max_mc_length)
        if not text:
            return
        if any(text.startswith(prefix) for prefix in bridge.ignore_prefixes if prefix):
            return
        if any(pattern.search(text) for pattern in self._block_patterns):
            self.logger.debug('过滤玩家 %s 的聊天：命中 block_patterns', player)
            return

        now = self._clock()
        time_text = datetime.fromtimestamp(now).strftime('%H:%M:%S')
        for group in groups:
            fields = {
                'server': bridge.server_name,
                'player': player,
                'message': text,
                'time': time_text,
                'group': shorten_openid(group),
            }
            try:
                content = render(bridge.mc_chat_template, fields)
            except TemplateError as exc:
                if not self._template_error_logged:
                    self._template_error_logged = True
                    self.logger.error('mc_chat_template 渲染失败，已改用默认格式：%s', exc)
                content = f'[{bridge.server_name}] <{player}> {text}'
            content = normalize(content, self.config.bridge.max_qq_length)
            if not content:
                continue
            if not bridge.allow_urls:
                content = self._strip_urls(content)
            self._enqueue(Outgoing(group, content, now, source='chat'))

    def notify(self, text: str) -> None:
        """向所有配置群推送一条系统消息（消耗主动消息配额）。"""
        content = normalize(text, self.config.bridge.max_qq_length)
        if not content:
            return
        for group in self.config.qq.group_openids:
            if group:
                self._enqueue(Outgoing(group, content, self._clock(), source='notify'))

    def notify_server_started(self) -> None:
        if self.config.notify.server_startup:
            self.notify(f'[{self.config.bridge.server_name}] 服务器已启动')

    def notify_server_stopped(self) -> None:
        if self.config.notify.server_stop:
            self.notify(f'[{self.config.bridge.server_name}] 服务器已停止')

    def notify_player_joined(self, player: str, region: str = '') -> None:
        if self.config.notify.player_join:
            suffix = f'，来自：{region}' if region else ''
            self.notify(f'[{self.config.bridge.server_name}] {player} 加入了游戏{suffix}')

    def notify_player_left(self, player: str) -> None:
        if self.config.notify.player_left:
            self.notify(f'[{self.config.bridge.server_name}] {player} 离开了游戏')

    def notify_advancement(self, player: str, kind: str, title: str) -> None:
        if self.config.notify.advancements:
            self.notify(f'[{self.config.bridge.server_name}] {player} {kind}：{title}')

    def notify_named_entity_death(self, name: str, entity: str, action: str) -> None:
        if self.config.notify.named_entity_deaths:
            label = f'{entity}「{name}」' if name else entity
            self.notify(f'[{self.config.bridge.server_name}] {label} {action}')

    def notify_player_death(self, message: str) -> None:
        if self.config.notify.player_deaths:
            self.notify(f'[{self.config.bridge.server_name}] {message}')

    # ------------------------------------------------------------ QQ → 游戏

    def set_bot_identity(self, openid: str, name: str = '') -> None:
        """记录机器人自身身份，用于全量模式下识别 @机器人。"""
        self._bot_openid = str(openid or '').strip()
        self._bot_name = normalize(str(name or '').strip(), max_length=32, allow_newlines=False)

    def on_qq_event(self, event_type: str, data: Dict[str, Any]) -> None:
        """网关事件入口，兼容 @ 消息与「接收全量消息」两种模式。"""
        if event_type == 'GROUP_ADD_ROBOT':
            group = str((data or {}).get('group_openid') or '')
            self.logger.info('机器人被添加到群 %s；如需互通请把该 openid 加入 qq.group_openids', group or '（未知）')
            return
        if event_type == 'GROUP_DEL_ROBOT':
            self.logger.info('机器人被移出群 %s', (data or {}).get('group_openid'))
            return
        if event_type not in ('GROUP_AT_MESSAGE_CREATE', 'GROUP_MESSAGE_CREATE'):
            self.logger.debug('忽略 QQ 事件 %s', event_type)
            return

        message = GroupMessage.from_event(data or {})
        if message is None:
            self.logger.debug('无法解析群消息事件：%r', data)
            return
        if message.is_bot and not self.config.bridge.accept_bot_messages:
            self.logger.debug('忽略机器人消息 %s（bridge.accept_bot_messages=false）', message.id)
            return
        if self._is_duplicate(message.id):
            self.logger.debug('忽略重复推送的消息 %s', message.id)
            return
        if message.group_openid not in self.config.qq.group_openids:
            self._warn_once(
                'unknown-group:' + message.group_openid,
                f'收到未配置群的 QQ 消息（group_openid={message.group_openid}），已忽略；'
                '如确认要互通，请把它加入 qq.group_openids',
                interval=600.0,
            )
            return

        self._open_window(message)
        self._remember_members(message)
        text = self._message_text(message)
        if not text:
            return
        command_text = self._strip_at_mention(
            message, text, is_at=event_type == 'GROUP_AT_MESSAGE_CREATE'
        )
        if self._looks_like_command(command_text):
            if message.is_bot:
                name = self._command_name(command_text)
                if name not in ('send', '发送'):
                    self.logger.debug('忽略机器人发来的非发送命令 %s', message.id)
                    return
            self._handle_command(message, command_text)
            return
        if not self.config.bridge.qq_to_mc:
            return
        if event_type == 'GROUP_AT_MESSAGE_CREATE':
            if not message.is_bot:
                self._reply(
                    message,
                    f'请使用 {self.config.commands.prefix}send <消息> 发送到游戏；@机器人 不再自动转发。',
                )
            return
        self._relay_to_mc(message, text)

    def _strip_at_mention(self, message: GroupMessage, text: str, *, is_at: bool = False) -> str:
        """去掉 @机器人，让 ``@机器人#help`` / ``@机器人 #help`` 都能识别命令。

        群 @ 事件（``is_at=True``）一定是在对机器人说话，可以直接去掉开头
        的 mention；全量消息只有确认 mention 是机器人自己时才去掉，避免把
        用户之间的 ``@某人 #help`` 误当命令。
        """
        prefix = self.config.commands.prefix
        if not prefix or not text.startswith('@'):
            return text

        names = message.mention_names(self.config.bridge.member_aliases)
        for mention in message.mentions:
            if mention.is_all or not mention.openid:
                continue
            if not is_at and self._bot_openid and mention.openid != self._bot_openid:
                continue
            label = names.get(mention.openid) or mention.name
            if label and text.startswith('@' + label):
                rest = text[len('@' + label):].lstrip()
                if rest.startswith(prefix):
                    return rest

        if not is_at and self._bot_name and text.startswith('@' + self._bot_name):
            rest = text[len('@' + self._bot_name):].lstrip()
            if rest.startswith(prefix):
                return rest

        if not is_at:
            # 全量模式下有时拿不到机器人自身 openid/昵称；此时若开头是
            # @某人 + 已知命令，也按命令处理，保证 @机器人#whoami 可用。
            index = text.find(prefix, 1)
            if index > 0 and self._command_name(text[index:]) in _KNOWN_COMMAND_NAMES:
                return text[index:]
            return text

        head, separator, rest = text.partition(' ')
        if separator and rest.lstrip().startswith(prefix):
            return rest.lstrip()

        # 没有空格：@机器人#help；只接受开头的单一 mention，避免把
        # “@某人 说 #标签”误识别成命令。
        index = text.find(prefix, 1)
        if index > 0:
            mention = text[1:index]
            if mention and not any(char.isspace() for char in mention):
                return text[index:]
        return text

    def _open_window(self, message: GroupMessage) -> None:
        qq = self.config.qq
        with self._lock:
            self._windows[message.group_openid] = PassiveWindow(
                msg_id=message.id,
                expires_at=self._clock() + qq.passive_window_seconds,
                sent=0,
            )

    def _remember_members(self, message: GroupMessage) -> None:
        """记录发送者与被 @ 成员，方便后续配置 admins / member_aliases。"""
        if message.is_bot:
            return
        names = message.mention_names(self.config.bridge.member_aliases)
        entries = [(message.member_openid, self._member_name(message))]
        for mention in message.mentions:
            if mention.is_all or not mention.openid:
                continue
            entries.append((mention.openid, names.get(mention.openid) or mention.name))

        with self._lock:
            for openid, name in entries:
                if not openid:
                    continue
                label = normalize(str(name or ''), max_length=32) or shorten_openid(openid)
                if openid not in self._members:
                    self._members[openid] = label
                elif self._members[openid] != label:
                    self._members[openid] = label
            while len(self._members) > self._member_limit:
                self._members.pop(next(iter(self._members)))

    def member_list(self) -> List[Dict[str, str]]:
        """返回最近见到的 QQ 成员（按首次出现顺序）。"""
        with self._lock:
            return [{'openid': openid, 'name': name} for openid, name in self._members.items()]

    def _relay_to_mc(self, message: GroupMessage, text: str) -> None:
        bridge = self.config.bridge
        member = self._member_name(message)
        hover = [
            f'来自 QQ 群（openid：{shorten_openid(message.group_openid, 8)}）',
            f'发送者 openid：{message.member_openid or "未知"}',
            f'时间：{message.timestamp.strftime("%Y-%m-%d %H:%M:%S")}',
        ]
        component = qq_chat_component(bridge.qq_prefix, member, text, hover=hover)
        self._safe_call(self._mc_sink, tellraw(component), action='转发 QQ 消息到游戏')

    def _message_text(self, message: GroupMessage) -> str:
        bridge = self.config.bridge
        raw = render_mentions(message.content or '', message.mention_names(bridge.member_aliases))
        text = normalize(raw, max_length=bridge.max_mc_length, allow_newlines=False)
        labels = ' '.join(attachment.label for attachment in message.attachments)
        if labels:
            text = f'{text} {labels}'.strip() if text else labels
            text = normalize(text, max_length=bridge.max_mc_length)
        return text

    def _member_name(self, message: GroupMessage) -> str:
        alias = self.config.bridge.member_aliases.get(message.member_openid)
        if alias and str(alias).strip():
            name = str(alias).strip()
        else:
            name = message.display_name
        # 昵称来自 QQ，可能带 § 格式符或换行；进入 tellraw 前统一清洗
        name = normalize(name, max_length=32, allow_newlines=False)
        return name or shorten_openid(message.member_openid)

    def _looks_like_command(self, text: str) -> bool:
        prefix = self.config.commands.prefix
        return bool(prefix) and text.startswith(prefix) and len(text) > len(prefix)

    def _is_admin(self, message: GroupMessage) -> bool:
        commands = self.config.commands
        if message.member_openid in commands.admins:
            return True
        return commands.allow_group_admins and message.is_from_admin

    def _command_name(self, text: str) -> str:
        body = text[len(self.config.commands.prefix):].strip()
        return body.partition(' ')[0].lower() if body else ''

    def _handle_command(self, message: GroupMessage, text: str) -> None:
        commands = self.config.commands
        body = text[len(commands.prefix):].strip()
        if not body:
            self._reply(message, self._help_text())
            return
        name, _, argument = body.partition(' ')
        name = name.strip().lower()
        argument = argument.strip()

        if name in ('help', '?', '帮助'):
            self._reply(message, self._help_text())
        elif name in ('status', '状态'):
            self._reply(message, self._status_text())
        elif name in ('whoami', 'id', '我的openid', '我的id'):
            self._reply(
                message,
                f'你的 openid：{message.member_openid or "未知"}\n昵称：{self._member_name(message)}',
            )
        elif name in ('send', '发送'):
            self._handle_send(message, argument)
        elif name in ('cmd', 'command', '命令'):
            self._handle_mc_command(message, argument)
        elif name in ('mcdr', 'mcdr命令'):
            self._handle_mcdr_command(message, argument)
        elif commands.reply_unknown:
            self._reply(message, f'未知命令：{name}。发送 {commands.prefix}help 查看帮助')

    def _handle_send(self, message: GroupMessage, argument: str) -> None:
        if not self.config.bridge.qq_to_mc:
            self._reply(message, 'QQ → 游戏转发已关闭（bridge.qq_to_mc=false）')
            return
        if not argument:
            self._reply(message, f'用法：{self.config.commands.prefix}send <消息>')
            return
        self._relay_to_mc(message, argument)

    def _handle_mc_command(self, message: GroupMessage, argument: str) -> None:
        commands = self.config.commands
        if not commands.allow_mc_command:
            self._reply(message, '管理员未开启从 QQ 执行命令（commands.allow_mc_command=false）')
            return
        if not self._is_admin(message):
            self._reply(message, '你没有执行服务器命令的权限')
            return

        def log_command(command: str) -> None:
            self.logger.warning(
                '管理员 %s（%s）通过 QQ 执行命令：%s',
                self._member_name(message),
                message.member_openid,
                command,
            )

        self.run_console_commands(
            argument,
            lambda text: self._reply(
                message,
                text,
                allow_newlines=True,
                preserve_blank_lines=True,
            ),
            log=log_command,
        )

    @staticmethod
    def _split_mc_commands(argument: str) -> List[str]:
        """按 `` / `` 拆分批量命令，并去掉每条命令的前导 `/`。

        只把「两侧有空格的斜杠」当分隔符，``https://...``、``a/b`` 这类内容
        不会被误切。
        """
        parts = _COMMAND_BATCH_SEPARATOR.split(argument.strip())
        commands = [part.strip().lstrip('/').strip() for part in parts]
        return [command for command in commands if command]

    def run_console_commands(
        self,
        argument: str,
        reply: Callable[[str], None],
        *,
        log: Optional[Callable[[str], None]] = None,
        direct: bool = False,
    ) -> None:
        """执行 ``/`` 服务器命令与 ``!!`` MCDR 命令的混合批次。"""
        commands = self.config.commands
        batch = self._split_mc_commands(argument)
        if not batch:
            reply(f'用法：{commands.prefix}cmd <命令1> [ / <命令2> ... ]')
            return
        if len(batch) > _MAX_BATCH_COMMANDS:
            reply(f'一次最多执行 {_MAX_BATCH_COMMANDS} 条命令')
            return
        for index, command in enumerate(batch, 1):
            if len(command) > _COMMAND_MAX_LENGTH or '\n' in command or '\r' in command:
                reply(f'第 {index} 条命令过长或包含非法字符，已拒绝')
                return

        if self._command_sink is None and self._mcdr_command_sink is None:
            reply('当前插件未接入命令执行接口')
            return
        has_server = any(not command.startswith('!!') for command in batch)
        mcdr_indices = [
            index
            for index, command in enumerate(batch)
            if command.startswith('!!')
            and not ' '.join(command.split()).lower().startswith('!!mcqq cmd')
        ]
        pending_mcdr = len(mcdr_indices) if self._mcdr_command_sink is not None else 0
        if not self._begin_command_capture(batch, reply, pending_mcdr, has_server, direct=direct):
            reply('上一条 cmd 还在收集输出，请稍候再试')
            return

        for index, command in enumerate(batch):
            normalized = ' '.join(command.split()).lower()
            if normalized.startswith('!!mcqq cmd'):
                self._append_error_output('不能通过 !!mcqq cmd 递归执行自身')
                continue
            if log is not None:
                log(command)
            if command.startswith('!!'):
                if self._mcdr_command_sink is None:
                    self._append_error_output('当前插件未接入 MCDR 命令接口')
                else:
                    try:
                        self._mcdr_command_sink(
                            command,
                            lambda text, target=index: self._append_mcdr_output(target, text),
                        )
                    except Exception as exc:
                        self.logger.exception('提交 MCDR 命令失败')
                        self._append_mcdr_output(index, f'执行失败：{exc}')
            else:
                rcon_ok = False
                executor = self.config.commands.server_executor
                if executor in ('auto', 'rcon') and self._rcon_sink is not None:
                    try:
                        rcon_ok, rcon_text = self._rcon_sink(command)
                    except Exception:
                        self.logger.exception('RCON 执行命令失败：%s', command)
                        rcon_ok = False
                        rcon_text = ''
                    if rcon_ok:
                        self._append_group_output(index, rcon_text)
                    elif executor == 'rcon':
                        self._append_error_output(f'RCON 不可用，未执行：/{command}')
                        rcon_ok = True

                if not rcon_ok:
                    if self._command_sink is None:
                        self._append_error_output('当前插件未接入服务器命令接口')
                    else:
                        with self._command_capture_lock:
                            capture = self._command_capture
                            if capture is not None:
                                capture.stdin_indices.append(index)
                        self._safe_call(self._command_sink, command, action='执行服务器命令')
        self._schedule_command_capture_flush()

    def _begin_command_capture(
        self,
        commands: List[str],
        reply: Callable[[str], None],
        pending_mcdr: int,
        has_server_commands: bool,
        *,
        direct: bool = False,
    ) -> bool:
        with self._command_capture_lock:
            if self._command_capture is not None:
                return False
            self._command_capture = _CommandCapture(
                reply=reply,
                commands=list(commands),
                deadline=time.monotonic() + _COMMAND_CAPTURE_MAX_SECONDS,
                groups=[[] for _ in commands],
                server_lines=[],
                errors=[],
                stdin_indices=[],
                pending_mcdr=pending_mcdr,
                has_server_commands=has_server_commands,
                direct=direct,
            )
        return True

    def _schedule_command_capture_flush(self, capture: Optional[_CommandCapture] = None) -> None:
        with self._command_capture_lock:
            current = capture or self._command_capture
            if current is None or self._command_capture is not current:
                return
            if current.timer is not None:
                current.timer.cancel()
            remaining = max(0.0, current.deadline - time.monotonic())
            if current.pending_mcdr > 0:
                delay = remaining
            else:
                delay = min(_COMMAND_CAPTURE_QUIET_SECONDS, remaining)
            timer = threading.Timer(delay, self._flush_command_capture)
            timer.daemon = True
            current.timer = timer
            timer.start()

    def on_server_output(self, content: str) -> None:
        """服务器日志行入口；只在批次包含服务器命令时收集。"""
        self._append_server_output(content)

    def _append_server_output(self, content: str) -> None:
        lines = [
            line
            for line in self._normalize_output_lines(content)
            if line not in _IGNORED_SERVER_OUTPUT
        ]
        if not lines:
            return
        with self._command_capture_lock:
            capture = self._command_capture
            if capture is None or not capture.stdin_indices:
                return
            capture.server_lines.extend(lines)
            if len(capture.server_lines) > _COMMAND_CAPTURE_MAX_LINES:
                del capture.server_lines[:-_COMMAND_CAPTURE_MAX_LINES]
        self._schedule_command_capture_flush(capture)

    def _append_group_output(self, index: int, content: str) -> None:
        lines = self._normalize_output_lines(content)
        with self._command_capture_lock:
            capture = self._command_capture
            if capture is None:
                return
            if 0 <= index < len(capture.groups):
                capture.groups[index].extend(lines)
        self._schedule_command_capture_flush(capture)

    def _append_mcdr_output(self, index: int, content: str) -> None:
        lines = self._normalize_output_lines(content)
        with self._command_capture_lock:
            capture = self._command_capture
            if capture is None:
                return
            if capture.pending_mcdr > 0:
                capture.pending_mcdr -= 1
            if 0 <= index < len(capture.groups):
                capture.groups[index].extend(lines)
        self._schedule_command_capture_flush(capture)

    def _append_error_output(self, content: str) -> None:
        lines = self._normalize_output_lines(content)
        if not lines:
            return
        with self._command_capture_lock:
            capture = self._command_capture
            if capture is None:
                return
            capture.errors.extend(lines)
        self._schedule_command_capture_flush(capture)

    @staticmethod
    def _normalize_output_lines(content: str) -> List[str]:
        lines = [
            normalize(line, max_length=500, allow_newlines=False)
            for line in (content or '').splitlines()
        ]
        return [line for line in lines if line]

    def _flush_command_capture(self) -> None:
        with self._command_capture_lock:
            capture = self._command_capture
            if capture is None:
                return
            self._command_capture = None
            if capture.timer is not None:
                capture.timer.cancel()
            groups = [list(group) for group in capture.groups]
            server_lines = list(capture.server_lines)
            errors = list(capture.errors)

        if capture.stdin_indices and server_lines:
            chunks = self._group_command_lines(server_lines, len(capture.stdin_indices))
            for index, chunk in zip(capture.stdin_indices, chunks):
                groups[index].extend(chunk)

        parts = ['\n'.join(group) for group in groups if group]
        if errors:
            parts.insert(0, '\n'.join(errors))
        text = '\n\n'.join(part for part in parts if part)

        if not text:
            display = [
                command if command.startswith('!!') else '/' + command
                for command in capture.commands
            ]
            text = f'已执行：{" / ".join(display)}，未收到服务器返回内容'
        try:
            capture.reply(text)
        except Exception:
            self.logger.exception('回传 cmd 执行结果失败')

    @staticmethod
    def _group_command_lines(lines: List[str], command_count: int) -> List[List[str]]:
        """把服务器输出按服务器命令数量尽量均匀分组。"""
        if command_count <= 1 or not lines:
            return [lines]
        groups = []
        for index in range(command_count):
            start = index * len(lines) // command_count
            end = (index + 1) * len(lines) // command_count
            groups.append(lines[start:end])
        return groups

    def _handle_mcdr_command(self, message: GroupMessage, argument: str) -> None:
        """通过 MCDR 命令系统执行 ``!!`` 命令，并把回复转发回 QQ。"""
        commands = self.config.commands
        if not commands.allow_mcdr_command:
            self._reply(message, '管理员未开启从 QQ 执行 MCDR 命令（commands.allow_mcdr_command=false）')
            return
        if not self._is_admin(message):
            self._reply(message, '你没有执行 MCDR 命令的权限')
            return
        if self._mcdr_command_sink is None:
            self._reply(message, '当前插件未接入 MCDR 命令接口')
            return

        command = argument.strip()
        if not command:
            self._reply(message, f'用法：{commands.prefix}mcdr <MCDR命令>')
            return
        if not command.startswith('!!'):
            command = '!!' + command
        if len(command) > _COMMAND_MAX_LENGTH or '\n' in command or '\r' in command:
            self._reply(message, '命令过长或包含非法字符，已拒绝')
            return

        self.logger.warning(
            '管理员 %s（%s）通过 QQ 执行 MCDR 命令：%s',
            self._member_name(message),
            message.member_openid,
            command,
        )

        def deliver(text: str) -> None:
            content = (text or '').strip()
            self._reply(
                message,
                content or f'已执行：{command}',
                allow_newlines=True,
                preserve_blank_lines=True,
            )

        try:
            self._mcdr_command_sink(command, deliver)
        except Exception as exc:
            self.logger.exception('提交 MCDR 命令失败')
            self._reply(message, f'执行 MCDR 命令失败：{exc}')

    def _reply(
        self,
        message: GroupMessage,
        text: str,
        *,
        allow_newlines: bool = False,
        preserve_blank_lines: bool = False,
    ) -> None:
        content = normalize(
            text,
            self.config.bridge.max_qq_length,
            allow_newlines=allow_newlines,
            preserve_blank_lines=preserve_blank_lines,
        )
        if content:
            self._enqueue(Outgoing(message.group_openid, content, self._clock(), source='command'))

    def _help_text(self) -> str:
        commands = self.config.commands
        prefix = commands.prefix
        lines = [
            'McQQBot 群服互通',
            f'{prefix}help 显示本帮助',
            f'{prefix}status 查看互通状态',
            f'{prefix}whoami 查看自己的 openid',
            f'{prefix}send <消息> 发送到游戏（全量消息模式会自动转发）',
        ]
        if commands.allow_mc_command:
            lines.append(f'{prefix}cmd <命令1> / <命令2> ... 在服务端控制台执行命令（仅管理员，最多 {_MAX_BATCH_COMMANDS} 条，返回结果回传 QQ）')
        if commands.allow_mcdr_command:
            lines.append(f'{prefix}mcdr <MCDR命令> 通过 MCDR 命令系统执行（仅管理员）')
        configured = commands.help_text.strip()
        if configured:
            lines.append(configured)
        return '\n'.join(lines)

    def _status_text(self) -> str:
        if self._status_provider is not None:
            try:
                return str(self._status_provider())
            except Exception:
                self.logger.exception('status_provider 调用失败')
        snapshot = self.snapshot()
        return (
            f"互通状态：{'运行中' if snapshot['running'] else '已停止'}，"
            f"待发送 {snapshot['queue']}，已发送 {snapshot['sent']}，"
            f"失败 {snapshot['failed']}，丢弃 {snapshot['dropped']}"
        )

    # -------------------------------------------------------------- 发送线程

    def _worker_loop(self) -> None:
        while not self._stop.is_set():
            try:
                first = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if first is None:
                break
            batch = self._collect_batch(first)
            if self._stop.is_set():
                break
            for item in self._merge_batch(batch):
                if self._stop.is_set():
                    break
                self._deliver(item)
        self.logger.debug('QQ 发送线程已退出')

    def _collect_batch(self, first: Outgoing) -> List[Outgoing]:
        batch = [first]
        window = self.config.bridge.merge_window_seconds
        if window <= 0:
            return batch
        deadline = self._clock() + window
        while len(batch) < _MERGE_BATCH_LIMIT:
            timeout = deadline - self._clock()
            if timeout <= 0:
                break
            try:
                item = self._queue.get(timeout=timeout)
            except queue.Empty:
                break
            if item is None:
                try:
                    self._queue.put_nowait(None)
                except queue.Full:
                    pass
                break
            batch.append(item)
        return batch

    def _merge_batch(self, batch: Sequence[Outgoing]) -> List[Outgoing]:
        if self.config.bridge.merge_window_seconds <= 0:
            return list(batch)
        merged: List[Outgoing] = []
        buffers: Dict[str, Outgoing] = {}
        for item in batch:
            if item.source != 'chat':
                merged.append(item)
                buffers.pop(item.group_openid, None)
                continue
            existing = buffers.get(item.group_openid)
            if existing is None:
                copy = replace(item)
                merged.append(copy)
                buffers[item.group_openid] = copy
            else:
                existing.content = normalize(
                    existing.content + '\n' + item.content,
                    self.config.bridge.max_qq_length,
                    allow_newlines=True,
                )
        return merged

    def _deliver(self, item: Outgoing) -> None:
        bridge = self.config.bridge
        content = normalize(
            item.content,
            bridge.max_qq_length,
            allow_newlines=(
                item.source == 'command'
                or (item.source == 'chat' and bridge.merge_window_seconds > 0)
            ),
            preserve_blank_lines=item.source == 'command',
        )
        if not bridge.allow_urls:
            content = self._strip_urls(content)
        if not content:
            return
        try:
            ok = self._send_content(item.group_openid, content)
        except Exception:
            self.logger.exception('发送 QQ 消息时出现未预期异常')
            ok = False
        if not ok:
            self.failed += 1

    def _send_content(self, group: str, content: str) -> bool:
        mode = self.config.qq.reply_mode
        if mode == 'passive':
            window = self._passive_window(group)
            if window is None:
                self._warn_once(
                    'passive-only:' + group,
                    f'群 {group} 当前没有可用的被动回复窗口，消息被丢弃（qq.reply_mode=passive）',
                )
                return False
            return self._send_passive(group, window, content) == 'sent'
        if mode == 'active':
            return self._send_active(group, content)

        window = self._passive_window(group)
        if window is not None:
            result = self._send_passive(group, window, content)
            if result == 'sent':
                return True
            if result == 'failed':
                return False
            # 'expired'：继续走主动消息
        return self._send_active(group, content)

    def _send_passive(self, group: str, window: PassiveWindow, content: str) -> str:
        for attempt in range(3):
            with self._lock:
                seq = window.sent + 1
            if seq > self.config.qq.passive_max_replies:
                return 'expired'
            self._wait_for_slot(group)
            try:
                self._sender.send_group_message(group, content, msg_id=window.msg_id, msg_seq=seq)
            except QQApiError as exc:
                if exc.is_duplicate:
                    with self._lock:
                        window.sent = max(window.sent, seq)
                    self._mark_sent(group)
                    return 'sent'
                if exc.is_audit_pending:
                    with self._lock:
                        window.sent = seq
                    self._mark_sent(group)
                    self.logger.info('群 %s 的被动回复已提交人工审核（%s）', group, exc.code)
                    return 'sent'
                if exc.is_passive_expired:
                    with self._lock:
                        if self._windows.get(group) is window:
                            self._windows.pop(group, None)
                    self.logger.info('群 %s 的被动回复窗口已失效，将尝试主动消息', group)
                    return 'expired'
                if exc.is_rate_limited and attempt < 2:
                    self._sleep(min(2.0 * (attempt + 1), 5.0))
                    continue
                self._log_api_error('被动回复', group, exc)
                return 'failed'
            except Exception as exc:
                if attempt < 2:
                    self._sleep(min(2.0 * (attempt + 1), 5.0))
                    continue
                self.logger.warning('被动回复网络异常（群 %s）：%s', group, exc)
                return 'failed'
            with self._lock:
                window.sent = seq
            self._mark_sent(group)
            return 'sent'
        return 'failed'

    def _send_active(self, group: str, content: str) -> bool:
        limit = self.config.qq.active_daily_limit
        if limit <= 0:
            self._warn_once(
                'active-disabled:' + group,
                f'群 {group} 没有可用的被动窗口，且 qq.active_daily_limit=0，消息被丢弃',
            )
            return False
        if self._state.is_active_blocked(group):
            self._warn_once(
                'active-blocked:' + group,
                f'群 {group} 今日主动消息已被平台拒绝，暂停主动推送；将等待下一次 @ 消息打开被动窗口',
                interval=600.0,
            )
            return False
        if not self._state.take_active(group, limit):
            self._warn_once(
                'active-quota:' + group,
                f'群 {group} 今日主动消息配额（{limit} 条）已用完，后续消息只会在被动窗口内发送',
                interval=600.0,
            )
            return False

        for attempt in range(3):
            self._wait_for_slot(group)
            try:
                self._sender.send_group_message(group, content)
            except QQApiError as exc:
                if exc.is_audit_pending:
                    self._mark_sent(group)
                    self.logger.info('群 %s 的主动消息已提交人工审核（%s）', group, exc.code)
                    return True
                if exc.is_active_forbidden:
                    self._state.refund_active(group)
                    self._state.block_active(group, exc.hint() or str(exc))
                    return False
                if exc.is_rate_limited and attempt < 2:
                    self._sleep(min(2.0 * (attempt + 1), 5.0))
                    continue
                self._state.refund_active(group)
                self._log_api_error('主动消息', group, exc)
                return False
            except Exception as exc:
                if attempt < 2:
                    self._sleep(min(2.0 * (attempt + 1), 5.0))
                    continue
                self._state.refund_active(group)
                self.logger.warning('主动消息网络异常（群 %s）：%s', group, exc)
                return False
            self._mark_sent(group)
            return True
        self._state.refund_active(group)
        return False

    def _passive_window(self, group: str) -> Optional[PassiveWindow]:
        with self._lock:
            window = self._windows.get(group)
            if window is None:
                return None
            if self._clock() >= window.expires_at or window.sent >= self.config.qq.passive_max_replies:
                self._windows.pop(group, None)
                return None
            return window

    def _wait_for_slot(self, group: str) -> None:
        interval = self.config.qq.min_interval_seconds
        if interval <= 0:
            return
        last = self._last_sent.get(group)
        if last is None:
            return
        delay = interval - (self._clock() - last)
        if delay > 0:
            self._sleep(delay)

    def _mark_sent(self, group: str) -> None:
        self._last_sent[group] = self._clock()
        self.sent += 1
        self.logger.debug('已发送 QQ 消息（群 %s）', group)

    # ---------------------------------------------------------------- 杂项

    def _enqueue(self, item: Outgoing) -> None:
        try:
            self._queue.put_nowait(item)
            return
        except queue.Full:
            pass
        # 队列满：丢弃最旧的一条，保证最新聊天仍能送达
        try:
            self._queue.get_nowait()
            self.dropped += 1
        except queue.Empty:
            pass
        try:
            self._queue.put_nowait(item)
        except queue.Full:
            self.dropped += 1
            self._warn_once('queue-full', 'QQ 发送队列持续满载，正在丢弃消息；请检查网络或降低服务器聊天频率')

    def _is_duplicate(self, message_id: str) -> bool:
        if not message_id:
            return False
        now = self._clock()
        with self._lock:
            while self._seen:
                timestamp = next(iter(self._seen.values()))
                if now - timestamp > _DEDUPE_TTL_SECONDS or len(self._seen) > _DEDUPE_MAX_SIZE:
                    self._seen.popitem(last=False)
                else:
                    break
            if message_id in self._seen:
                return True
            self._seen[message_id] = now
            return False

    def _strip_urls(self, text: str) -> str:
        return self._url_pattern.sub('[链接]', text)

    def _safe_call(self, callback: Optional[Callable[[str], None]], value: str, *, action: str) -> None:
        if callback is None:
            return
        try:
            callback(value)
        except Exception:
            self.logger.exception('%s失败', action)

    def _log_api_error(self, action: str, group: str, exc: QQApiError) -> None:
        hint = exc.hint()
        self._warn_once(
            f'api:{group}:{exc.code}',
            f'{action}失败（群 {group}）：{exc}' + (f'（{hint}）' if hint else ''),
            interval=300.0,
        )

    def _warn_once(self, key: str, message: str, interval: float = 60.0) -> None:
        now = self._clock()
        last = self._warn_times.get(key)
        if last is not None and now - last < interval:
            return
        self._warn_times[key] = now
        self.logger.warning(message)

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            windows = {
                group: {'sent': window.sent, 'expires_at': window.expires_at}
                for group, window in self._windows.items()
            }
            member_count = len(self._members)
        return {
            'running': self.running,
            'queue': self._queue.qsize(),
            'sent': self.sent,
            'failed': self.failed,
            'dropped': self.dropped,
            'windows': windows,
            'member_count': member_count,
            'active': self._state.snapshot(),
            'uptime': max(0.0, self._clock() - self._started_at) if self._started_at else 0.0,
        }
