"""MCDReforged 插件入口。

MCDR 通过模块级函数派发事件，这里只做薄薄一层适配：

* ``on_load`` 读取配置、注册 ``!!mcqq`` 命令、启动 QQ 网关与发送线程；
* ``on_user_info`` 把玩家聊天交给 :class:`Bridge`；
* QQ 网关线程需要操作服务器时，统一通过 ``schedule_task`` 回到 MCDR 的
  任务执行器线程，避免在非预期线程调用服务器接口。
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Optional

from mcdreforged.api.all import (
    CommandSource,
    GreedyText,
    Info,
    Literal,
    PermissionLevel,
    PluginServerInterface,
)

from . import __version__
from .bridge import Bridge
from .config import AppConfig, ConfigError, apply_env_overrides
from .events import parse_advancement, parse_named_entity_death, parse_player_death, translate_death_message
from .geo import GeoResolver
from .mcdr_compat import SystemChatVanillaHandler
from .minecraft import extract_player_ip, parse_player_chat, strip_system_chat_prefix
from .qq import GatewayClient, QQApi, QQApiError
from .state import StateStore
from .text import shorten_openid

PLUGIN_ID = 'mcqqbot'
COMMAND_PREFIX = '!!mcqq'
_MCDR_COMMAND_MAX_LENGTH = 256

_plugin: Optional['McQQBotPlugin'] = None


class QQCommandSource(CommandSource):
    """把 MCDR 命令的回复收集起来，随后转发到 QQ。"""

    def __init__(self, server: PluginServerInterface, replies: list):
        self._server = server
        self._replies = replies

    def get_server(self):
        getter = getattr(self._server, 'as_basic_server_interface', None)
        return getter() if callable(getter) else self._server

    def get_permission_level(self) -> int:
        return PermissionLevel.OWNER

    def reply(self, message, **kwargs) -> None:
        try:
            text = message.to_plain_text() if hasattr(message, 'to_plain_text') else str(message)
        except Exception:
            text = str(message)
        if text.strip():
            self._replies.append(text)


class _LogCaptureHandler(logging.Handler):
    """捕获 MCDR 插件写到日志里的输出（例如 PB 的备份列表）。"""

    def __init__(self, lines: list):
        super().__init__(level=logging.INFO)
        self._lines = lines

    def emit(self, record: logging.LogRecord) -> None:
        if record.name.startswith(('mcdreforged', 'mcqqbot')):
            return
        try:
            text = record.getMessage()
        except Exception:
            return
        if text.strip():
            self._lines.append(text.strip())


class McQQBotPlugin:
    def __init__(self, server: PluginServerInterface):
        self.server = server
        self.logger: logging.Logger = server.logger
        self.config = AppConfig()
        self.api: Optional[QQApi] = None
        self.gateway: Optional[GatewayClient] = None
        self.bridge: Optional[Bridge] = None
        self.state: Optional[StateStore] = None
        self.geo: Optional[GeoResolver] = None
        self._config_error = ''
        self._mcdr_command_prefix = '!!'
        self._mcdr_log_quiet_seconds = 0.8

    # -------------------------------------------------------------- 生命周期

    def load(self) -> None:
        try:
            self._register_commands()
        except Exception:
            self.logger.exception('注册 !!mcqq 命令失败')
        try:
            self._install_server_handler()
        except Exception:
            self.logger.exception('安装 Minecraft 26.3+ 聊天日志兼容处理器失败')
        try:
            self._mcdr_command_prefix = str(self.server.get_mcdr_config().get('command_prefix') or '!!')
        except Exception:
            self._mcdr_command_prefix = '!!'
        if self._load_config():
            self._start_bot()
        else:
            self.logger.error('McQQBot 未启动，请修正配置后执行 !!mcqq reload')

    def _install_server_handler(self) -> None:
        """让 MCDR 重新识别带 ``System chat: `` 前缀的玩家聊天。"""
        try:
            handler_name = str(self.server.get_mcdr_config().get('handler') or 'vanilla_handler')
        except Exception:
            handler_name = 'vanilla_handler'
        if handler_name != 'vanilla_handler':
            return
        self.server.register_server_handler(SystemChatVanillaHandler())

    def unload(self) -> None:
        self._stop_bot()

    def _start_bot(self) -> None:
        try:
            data_folder = Path(self.server.get_data_folder())
            data_folder.mkdir(parents=True, exist_ok=True)
        except Exception:
            self.logger.exception('创建插件数据目录失败')
            return

        self.state = StateStore(data_folder / 'state.json', logger=self.logger)
        self.api = QQApi(
            self.config.qq.appid,
            self.config.qq.secret,
            api_base=self.config.qq.api_base,
            timeout=self.config.qq.request_timeout,
            proxy=self.config.qq.proxy,
            logger=self.logger,
        )
        self.bridge = Bridge(
            self.config,
            self.api,
            mc_sink=self._mc_sink,
            command_sink=self._command_sink,
            mcdr_command_sink=self._execute_mcdr_command,
            rcon_sink=self._rcon_sink,
            logger=self.logger,
            state=self.state,
            status_provider=self.status_text,
        )
        self.bridge.start()
        if self.config.geo.enabled:
            self.geo = GeoResolver(
                self.config.geo.api_url,
                timeout=self.config.geo.timeout,
                cache_seconds=self.config.geo.cache_seconds,
                logger=self.logger,
            )
        self.gateway = GatewayClient(
            self.api,
            self.bridge.on_qq_event,
            intents=self.config.qq.intents,
            logger=self.logger,
            on_ready=self._on_ready,
            connect_timeout=self.config.qq.request_timeout,
            max_backoff=float(self.config.qq.reconnect_max_seconds),
        )
        self.gateway.start()
        self.logger.info(
            'McQQBot v%s 已启动：%s 个群，reply_mode=%s',
            __version__,
            len(self.config.qq.group_openids),
            self.config.qq.reply_mode,
        )
        threading.Thread(target=self._verify_credentials, name='McQQBot-Verify', daemon=True).start()

    def _stop_bot(self) -> None:
        gateway, bridge, api, geo = self.gateway, self.bridge, self.api, self.geo
        self.gateway = None
        self.bridge = None
        self.api = None
        self.geo = None
        if gateway is not None:
            try:
                gateway.stop()
            except Exception:
                self.logger.exception('停止 QQ 网关失败')
        if bridge is not None:
            try:
                bridge.stop()
            except Exception:
                self.logger.exception('停止发送线程失败')
        if geo is not None:
            geo.close()
        if api is not None:
            api.close()
        self.logger.info('McQQBot 已停止')

    def _restart(self) -> bool:
        self._stop_bot()
        if not self._load_config():
            return False
        self._start_bot()
        return True

    # ---------------------------------------------------------------- 配置

    def _load_config(self) -> bool:
        self._config_error = ''
        try:
            raw = self.server.load_config_simple(
                'config.json',
                default_config=AppConfig().to_dict(),
                failure_policy='regen',
            )
        except Exception as exc:
            self._config_error = f'读取配置失败：{exc}'
            self.logger.exception(self._config_error)
            return False

        try:
            config = AppConfig.from_dict(raw)
        except ConfigError as exc:
            for message in exc.errors:
                self.logger.error('配置错误：%s', message)
            self._config_error = '配置格式错误'
            return False

        applied = apply_env_overrides(config)
        if applied:
            self.logger.info('已应用环境变量覆盖：%s', ', '.join(applied))

        errors, warnings = config.validate()
        for warning in warnings:
            self.logger.warning('配置提醒：%s', warning)
        if errors:
            for message in errors:
                self.logger.error('配置错误：%s', message)
            self._config_error = '配置校验失败'
            return False

        self.config = config
        self.logger.info(
            '配置加载完成：%s 个互通群，主动消息上限 %s 条/群/天',
            len(config.qq.group_openids),
            config.qq.active_daily_limit,
        )
        return True

    # ------------------------------------------------------------ 线程调度

    def _run_on_executor(self, callback) -> None:
        """把回调切到 MCDR 任务执行器线程，避免跨线程调用服务器接口。"""
        try:
            on_executor = self.server.is_on_executor_thread()
        except Exception:
            on_executor = False
        if on_executor:
            try:
                callback()
            except Exception:
                self.logger.exception('执行服务器任务失败')
            return
        try:
            self.server.schedule_task(callback)
        except Exception:
            self.logger.exception('调度服务器任务失败')

    def _mc_sink(self, command: str) -> None:
        def run() -> None:
            if not self.server.is_server_running():
                self.logger.debug('服务器未运行，丢弃发往游戏的消息：%s', command)
                return
            try:
                self.server.execute(command)
            except Exception:
                self.logger.exception('向服务器发送消息失败')

        self._run_on_executor(run)

    def _command_sink(self, command: str) -> None:
        def run() -> None:
            if not self.server.is_server_running():
                self.logger.warning('服务器未运行，忽略来自 QQ 的命令：%s', command)
                return
            try:
                self.server.execute(command)
            except Exception:
                self.logger.exception('执行来自 QQ 的服务器命令失败')

        self._run_on_executor(run)

    def _rcon_sink(self, command: str):
        """优先通过 MCDR 的 RCON 连接执行服务器命令。"""
        if not self.server.is_rcon_running():
            return False, ''
        try:
            result = self.server.rcon_query(command)
        except Exception:
            self.logger.exception('RCON 查询失败：%s', command)
            return False, ''
        if result is None:
            return False, ''
        return True, str(result)

    def _execute_mcdr_command(self, command: str, callback) -> None:
        """执行 ``!!`` 命令，捕获 source 回复与插件日志后回调。"""
        def run() -> None:
            replies = []
            logs = []
            handler = _LogCaptureHandler(logs)
            root_logger = logging.getLogger()
            root_logger.addHandler(handler)
            try:
                self.server.execute_command(command, QQCommandSource(self.server, replies))
            except Exception as exc:
                self.logger.exception('执行 MCDR 命令失败：%s', command)
                replies.append(f'执行失败：{exc}')

            def finish() -> None:
                try:
                    root_logger.removeHandler(handler)
                except Exception:
                    pass
                lines = []
                for text in replies + logs:
                    for line in str(text).splitlines():
                        line = line.strip()
                        if line and line not in lines:
                            lines.append(line)
                try:
                    callback('\n'.join(lines))
                except Exception:
                    self.logger.exception('回传 MCDR 命令结果失败')

            timer = threading.Timer(self._mcdr_log_quiet_seconds, finish)
            timer.daemon = True
            timer.start()

        try:
            self.server.schedule_task(run)
        except Exception as exc:
            self.logger.exception('调度 MCDR 命令失败')
            try:
                callback(f'调度失败：{exc}')
            except Exception:
                self.logger.exception('回传 MCDR 命令调度错误失败')

    def _reply_later(self, source: CommandSource, text: str) -> None:
        def reply() -> None:
            try:
                source.reply(text)
            except Exception:
                self.logger.exception('回复命令来源失败')

        self._run_on_executor(reply)

    def _reply_lines_later(self, source: CommandSource, text: str) -> None:
        """直接按行回复，保留命令之间的空行。"""
        lines = (text or '').splitlines()
        if not lines:
            lines = ['']

        def reply() -> None:
            for line in lines:
                try:
                    # 空行用单个空格占位，确保游戏聊天里能看到分隔
                    source.reply(line if line.strip() else ' ')
                except Exception:
                    self.logger.exception('回复命令来源失败')

        self._run_on_executor(reply)

    # ---------------------------------------------------------------- QQ 回调

    def _verify_credentials(self) -> None:
        api = self.api
        if api is None:
            return
        try:
            me = api.get_me()
        except QQApiError as exc:
            hint = exc.hint()
            self.logger.error('QQ 接口鉴权失败：%s%s', exc, f'（{hint}）' if hint else '')
            return
        except Exception as exc:
            self.logger.warning('校验 QQ 机器人身份时出错：%s', exc)
            return
        if api is not self.api:
            return
        self.logger.info(
            'QQ 机器人身份：%s（AppID %s）',
            me.get('username') or me.get('id') or '未知',
            self.config.qq.appid,
        )

    def _on_ready(self, data: dict) -> None:
        user = data.get('user') or {}
        openid = str(user.get('id') or user.get('openid') or '').strip()
        name = str(user.get('username') or user.get('nickname') or '').strip()
        if self.bridge is not None:
            self.bridge.set_bot_identity(openid, name)
        self.logger.info('QQ 网关连接就绪：%s', name or openid or '未知')

    def _forward_player_chat(self, player: str, text: str) -> None:
        bridge = self.bridge
        if bridge is None or not player or not text:
            return
        if self._mcdr_command_prefix and text.startswith(self._mcdr_command_prefix):
            return
        bridge.on_mc_chat(player, text)

    def on_user_info(self, info: Info) -> None:
        if not info.is_player or not info.player:
            return
        self._forward_player_chat(info.player, info.content or '')

    def on_info(self, info: Info) -> None:
        bridge = self.bridge
        if bridge is None or not info.is_from_server:
            return
        content = (info.content or '').strip()
        if not content:
            return
        if not info.is_player:
            chat = parse_player_chat(content)
            if chat is not None:
                # MC 26.3+ 的 Styled Chat 等模组用系统消息输出玩家聊天时，MCDR
                # 不会触发 on_user_info；这里作为玩家聊天兜底转发。
                self._forward_player_chat(chat.player, chat.message)
                return
            content = strip_system_chat_prefix(content)
            if not content:
                return
            bridge.on_server_output(content)
        if self.config.notify.advancements:
            advancement = parse_advancement(content)
            if advancement is not None:
                bridge.notify_advancement(advancement.player, advancement.kind, advancement.title)
                return
        if self.config.notify.named_entity_deaths:
            death = parse_named_entity_death(content, self.config.notify.entity_names)
            if death is not None:
                action = translate_death_message(death.message, include_victim=False)
                bridge.notify_named_entity_death(death.name, death.entity, action)
                return
        if self.config.notify.player_deaths:
            death = parse_player_death(content)
            if death is not None:
                bridge.notify_player_death(translate_death_message(death.message))

    def on_server_startup(self) -> None:
        if self.bridge is not None:
            self.bridge.notify_server_started()

    def on_server_stop(self, return_code: int) -> None:
        if self.bridge is not None:
            self.bridge.notify_server_stopped()

    def on_player_joined(self, player: str, info: Optional[Info]) -> None:
        if self.bridge is None:
            return
        if not self.config.geo.enabled:
            self.bridge.notify_player_joined(player)
            return

        text = ''
        if info is not None:
            text = info.content or info.raw_content or ''
        ip = extract_player_ip(text)
        if not ip:
            self.bridge.notify_player_joined(player, '未知')
            return
        threading.Thread(
            target=self._notify_join_with_geo,
            args=(player, ip),
            name='McQQBot-Geo',
            daemon=True,
        ).start()

    def _notify_join_with_geo(self, player: str, ip: str) -> None:
        resolver = self.geo
        region = resolver.resolve(ip) if resolver is not None else '未知'
        bridge = self.bridge
        if bridge is not None:
            bridge.notify_player_joined(player, region)

    def on_player_left(self, player: str) -> None:
        if self.bridge is not None:
            self.bridge.notify_player_left(player)

    # ---------------------------------------------------------------- 状态

    def status_text(self) -> str:
        if self._config_error:
            return f'McQQBot v{__version__} 未启动：{self._config_error}'
        if self.bridge is None or self.gateway is None:
            return f'McQQBot v{__version__} 未启动'

        snapshot = self.bridge.snapshot()
        connected = '已连接' if self.gateway.connected else '未连接'
        lines = [
            f'McQQBot v{__version__} | QQ 网关：{connected}',
            (
                f'互通群：{len(self.config.qq.group_openids)} 个 | 队列：{snapshot["queue"]} | '
                f'已发送 {snapshot["sent"]} / 失败 {snapshot["failed"]} / 丢弃 {snapshot["dropped"]}'
            ),
        ]
        if self.gateway.last_error:
            lines.append(f'最近错误：{self.gateway.last_error}')
        if self.gateway.fatal:
            lines.append(f'网关已停止：{self.gateway.fatal_reason}')
        rcon_running = bool(self.server.is_rcon_running())
        rcon_state = '已连接' if rcon_running else '未连接'
        executor = self.config.commands.server_executor
        if executor == 'stdin':
            command_channel = 'stdin'
        elif rcon_running:
            command_channel = 'RCON'
        elif executor == 'rcon':
            command_channel = 'RCON 不可用'
        else:
            command_channel = 'stdin（RCON 未连接，已回退）'
        lines.append(f'RCON：{rcon_state} | 服务器命令：{command_channel}')
        if snapshot['member_count']:
            lines.append(f'已记录 QQ 成员：{snapshot["member_count"]} 人（{COMMAND_PREFIX} members 查看）')

        windows = snapshot['windows']
        if windows:
            parts = []
            for group, info in windows.items():
                remaining = max(0, self.config.qq.passive_max_replies - int(info['sent']))
                parts.append(f'{shorten_openid(group, 6)} 剩 {remaining} 条')
            lines.append('被动窗口：' + '；'.join(parts))

        for group, usage in snapshot['active'].get('groups', {}).items():
            if usage.get('blocked'):
                state = '已停用（' + str(usage.get('block_reason') or '平台拒绝') + '）'
            else:
                state = f"{usage.get('active_sent', 0)}/{self.config.qq.active_daily_limit}"
            lines.append(f'主动消息（{shorten_openid(group, 6)}）：{state}')
        return '\n'.join(lines)

    # ---------------------------------------------------------------- 命令

    def _register_commands(self) -> None:
        tree = (
            Literal(COMMAND_PREFIX)
            .runs(self._cmd_help)
            .then(Literal('status').runs(self._cmd_status))
            .then(
                Literal('send')
                .requires(lambda source: source.has_permission(PermissionLevel.ADMIN))
                .then(GreedyText('text').runs(self._cmd_send))
            )
            .then(
                Literal('members')
                .requires(lambda source: source.has_permission(PermissionLevel.ADMIN))
                .runs(self._cmd_members)
            )
            .then(
                Literal('cmd')
                .requires(lambda source: source.has_permission(PermissionLevel.ADMIN))
                .runs(self._cmd_cmd)
                .then(GreedyText('command').runs(self._cmd_cmd))
            )
            .then(
                Literal('mcdr')
                .requires(lambda source: source.has_permission(PermissionLevel.ADMIN))
                .runs(self._cmd_mcdr)
                .then(GreedyText('command').runs(self._cmd_mcdr))
            )
            .then(
                Literal('reload')
                .requires(lambda source: source.has_permission(PermissionLevel.ADMIN))
                .runs(self._cmd_reload)
            )
            .then(
                Literal('reconnect')
                .requires(lambda source: source.has_permission(PermissionLevel.ADMIN))
                .runs(self._cmd_reconnect)
            )
        )
        self.server.register_command(tree)
        self.server.register_help_message(
            COMMAND_PREFIX,
            'QQ 群互通管理：status / members / cmd <命令> / send <消息> / mcdr <MCDR命令> / reload / reconnect',
        )

    def _cmd_help(self, source: CommandSource) -> None:
        source.reply(
            f'McQQBot v{__version__}\n'
            f'{COMMAND_PREFIX} status 查看状态\n'
            f'{COMMAND_PREFIX} members 查看已记录的 QQ 成员 openid（权限 3）\n'
            f'{COMMAND_PREFIX} cmd <命令1> / <命令2> 执行服务器/MCDR 命令（权限 3）\n'
            f'{COMMAND_PREFIX} send <消息> 向 QQ 群发送消息（权限 3）\n'
            f'{COMMAND_PREFIX} mcdr <MCDR命令> 以 owner 权限执行 MCDR 命令（权限 3）\n'
            f'{COMMAND_PREFIX} reload 重载配置并重启机器人（权限 3）\n'
            f'{COMMAND_PREFIX} reconnect 重连 QQ 网关（权限 3）'
        )

    def _cmd_status(self, source: CommandSource) -> None:
        source.reply(self.status_text())

    def _cmd_members(self, source: CommandSource) -> None:
        if self.bridge is None:
            source.reply('McQQBot 未启动')
            return
        members = self.bridge.member_list()
        if not members:
            source.reply('还没有记录到 QQ 成员：让群成员先 @机器人 发一条消息（或开启群全量消息）')
            return
        lines = ['最近记录的 QQ 成员（openid → 昵称）：']
        lines.extend(f'{item["openid"]} → {item["name"]}' for item in members[-50:])
        if len(members) > 50:
            lines.append(f'……共 {len(members)} 人，仅显示最近 50 个')
        source.reply('\n'.join(lines))

    def _cmd_cmd(self, source: CommandSource, context: dict) -> None:
        if not source.has_permission(PermissionLevel.ADMIN):
            source.reply(f'权限不足：至少需要 admin 权限才能使用 {COMMAND_PREFIX} cmd')
            return
        if self.bridge is None:
            source.reply('McQQBot 未启动')
            return
        argument = str(context.get('command') or '').strip()
        if not argument:
            source.reply(f'用法：{COMMAND_PREFIX} cmd <命令1> [ / <命令2> ... ]')
            return

        def log_command(command: str) -> None:
            self.logger.warning(
                '管理员 %s 通过游戏内命令执行：%s',
                getattr(source, 'player', None) or '控制台',
                command,
            )

        self.bridge.run_console_commands(
            argument,
            lambda text: self._reply_lines_later(source, text),
            log=log_command,
            direct=True,
        )

    def _cmd_mcdr(self, source: CommandSource, context: dict) -> None:
        if not source.has_permission(PermissionLevel.ADMIN):
            source.reply(f'权限不足：至少需要 admin 权限才能使用 {COMMAND_PREFIX} mcdr')
            return
        command = str(context.get('command') or '').strip()
        if not command:
            source.reply(f'用法：{COMMAND_PREFIX} mcdr <MCDR命令>')
            return
        if not command.startswith('!!'):
            command = '!!' + command
        if len(command) > _MCDR_COMMAND_MAX_LENGTH or '\n' in command or '\r' in command:
            source.reply('命令过长或包含换行，已拒绝')
            return
        if ' '.join(command.split()).lower().startswith('!!mcqq mcdr'):
            source.reply(f'不能通过 {COMMAND_PREFIX} mcdr 递归执行自身')
            return

        def deliver(text: str) -> None:
            content = text.strip()
            self._reply_lines_later(source, content or f'已执行：{command}')

        self._execute_mcdr_command(command, deliver)

    def _cmd_send(self, source: CommandSource, context: dict) -> None:
        if self.bridge is None:
            source.reply('McQQBot 未启动')
            return
        text = str(context.get('text') or '').strip()
        if not text:
            source.reply(f'用法：{COMMAND_PREFIX} send <消息>')
            return
        if len(text) > self.config.bridge.max_qq_length:
            source.reply(f'消息过长（上限 {self.config.bridge.max_qq_length} 字符）')
            return
        self.bridge.notify(text)
        source.reply('已加入 QQ 发送队列（受主动消息配额与限速影响）')

    def _cmd_reload(self, source: CommandSource) -> None:
        source.reply('正在重载 McQQBot...')
        threading.Thread(target=self._reload_task, args=(source,), name='McQQBot-Reload', daemon=True).start()

    def _reload_task(self, source: CommandSource) -> None:
        try:
            ok = self._restart()
            message = 'McQQBot 重载完成' if ok else f'McQQBot 重载失败：{self._config_error}'
        except Exception as exc:
            self.logger.exception('重载 McQQBot 失败')
            message = f'McQQBot 重载异常：{exc}'
        self._reply_later(source, message)

    def _cmd_reconnect(self, source: CommandSource) -> None:
        if self.gateway is None:
            source.reply('McQQBot 未启动')
            return
        source.reply('正在重连 QQ 网关...')
        threading.Thread(target=self._reconnect_task, args=(source,), name='McQQBot-Reconnect', daemon=True).start()

    def _reconnect_task(self, source: CommandSource) -> None:
        gateway = self.gateway
        try:
            if gateway is None:
                message = 'McQQBot 未启动'
            else:
                gateway.stop()
                gateway.start()
                message = '重连请求已发出，等待 QQ 网关握手'
        except Exception as exc:
            self.logger.exception('重连 QQ 网关失败')
            message = f'重连失败：{exc}'
        self._reply_later(source, message)


# ---------------------------------------------------------------- MCDR 事件


def on_load(server: PluginServerInterface, prev_module) -> None:
    global _plugin
    try:
        _plugin = McQQBotPlugin(server)
        _plugin.load()
    except Exception:
        server.logger.exception('McQQBot 加载失败')
        _plugin = None


def on_unload(server: PluginServerInterface) -> None:
    global _plugin
    plugin = _plugin
    _plugin = None
    if plugin is not None:
        try:
            plugin.unload()
        except Exception:
            server.logger.exception('McQQBot 卸载失败')


def on_user_info(server: PluginServerInterface, info: Info) -> None:
    if _plugin is not None:
        try:
            _plugin.on_user_info(info)
        except Exception:
            server.logger.exception('处理玩家聊天失败')


def on_info(server: PluginServerInterface, info: Info) -> None:
    if _plugin is not None:
        try:
            _plugin.on_info(info)
        except Exception:
            server.logger.exception('处理服务器输出失败')


def on_server_startup(server: PluginServerInterface) -> None:
    if _plugin is not None:
        _plugin.on_server_startup()


def on_server_stop(server: PluginServerInterface, return_code: int) -> None:
    if _plugin is not None:
        _plugin.on_server_stop(return_code)


def on_player_joined(server: PluginServerInterface, player: str, info: Info) -> None:
    if _plugin is not None:
        _plugin.on_player_joined(player, info)


def on_player_left(server: PluginServerInterface, player: str) -> None:
    if _plugin is not None:
        _plugin.on_player_left(player)
