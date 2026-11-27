"""QQ 机器人 WebSocket 网关客户端。

协议要点（https://bot.q.qq.com/wiki/develop/api-v2/dev-prepare/event-emit/websocket.html）：

* 先 ``GET /gateway`` 拿 wss 地址；
* 连上后服务端先发 ``op 10 Hello``，里面的 ``heartbeat_interval`` 是毫秒；
* 鉴权 ``op 2`` 的 token 必须带 ``QQBot `` 前缀，intents 群聊为 ``1 << 25``；
* 心跳 ``op 1`` 的 ``d`` 是最近一次事件的 ``s``，首次为 ``null``；
* 断线优先 ``op 6 Resume``（带 session_id + seq），不要重新 Identify；
* ``op 7`` 要求重连，``op 9`` 表示会话失效需要重新 Identify。
"""

from __future__ import annotations

import json
import logging
import random
import threading
import time
from typing import Any, Callable, Dict, Optional

import websocket

from .api import QQApi
from .errors import QQApiError

__all__ = ['GatewayClient', 'GatewayError']

OP_DISPATCH = 0
OP_HEARTBEAT = 1
OP_IDENTIFY = 2
OP_RESUME = 6
OP_RECONNECT = 7
OP_INVALID_SESSION = 9
OP_HELLO = 10
OP_HEARTBEAT_ACK = 11

#: 这些关闭码说明机器人已下架/封禁，或事件订阅本身无权限，重连没有意义
FATAL_CLOSE_CODES = frozenset({4013, 4014, 4914, 4915})
#: 这些关闭码说明 session 已不可恢复，需要重新 Identify
REIDENTIFY_CLOSE_CODES = frozenset(
    {4001, 4002, 4003, 4004, 4005, 4006, 4007, 4010, 4011, 4012, 4900, 4901, 4902, 4903, 4904, 4905,
     4906, 4907, 4908, 4909, 4910, 4911, 4912, 4913}
)

_EVENT_HANDLER = Callable[[str, Dict[str, Any]], None]
_READY_HANDLER = Callable[[Dict[str, Any]], None]
_CONNECTOR = Callable[[str, float, Dict[str, str]], Any]


class GatewayError(RuntimeError):
    """网关握手或协议错误。"""


def _default_connector(url: str, timeout: float, headers: Dict[str, str]) -> Any:
    return websocket.create_connection(
        url,
        timeout=timeout,
        header=headers,
        enable_multithread=True,
    )


class GatewayClient:
    """在后台线程里维持一条网关连接，断线自动重连/恢复。"""

    def __init__(
        self,
        api: QQApi,
        on_event: _EVENT_HANDLER,
        *,
        intents: int,
        logger: Optional[logging.Logger] = None,
        on_ready: Optional[_READY_HANDLER] = None,
        connector: Optional[_CONNECTOR] = None,
        connect_timeout: float = 15.0,
        max_backoff: float = 60.0,
        clock: Callable[[], float] = time.time,
    ):
        self._api = api
        self._on_event = on_event
        self._on_ready = on_ready
        self._intents = intents
        self.logger = logger or logging.getLogger('mcqqbot.qq.gateway')
        self._connector = connector or _default_connector
        self._connect_timeout = connect_timeout
        self._max_backoff = max(1.0, max_backoff)
        self._clock = clock

        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._fatal = threading.Event()
        self._fatal_reason = ''

        self._ws: Any = None
        self._ws_lock = threading.Lock()
        self._send_lock = threading.Lock()
        self._heartbeat_stop = threading.Event()
        self._ack_event = threading.Event()

        self._session_id: Optional[str] = None
        self._seq: Optional[int] = None
        self._connected = threading.Event()
        self._last_event_at = 0.0
        self._last_error = ''
        self._backoff_reset = False

    # ------------------------------------------------------------------ 状态

    @property
    def connected(self) -> bool:
        return self._connected.is_set()

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def session_id(self) -> Optional[str]:
        return self._session_id

    @property
    def seq(self) -> Optional[int]:
        return self._seq

    @property
    def last_event_at(self) -> float:
        return self._last_event_at

    @property
    def last_error(self) -> str:
        return self._last_error

    @property
    def fatal(self) -> bool:
        return self._fatal.is_set()

    @property
    def fatal_reason(self) -> str:
        return self._fatal_reason

    def wait_connected(self, timeout: float) -> bool:
        return self._connected.wait(timeout)

    # -------------------------------------------------------------- 生命周期

    def start(self) -> 'GatewayClient':
        if self._thread is not None and self._thread.is_alive():
            return self
        self._stop.clear()
        self._fatal.clear()
        self._fatal_reason = ''
        self._thread = threading.Thread(target=self._run, name='McQQBot-Gateway', daemon=True)
        self._thread.start()
        return self

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        self._heartbeat_stop.set()
        self._close_ws()
        thread = self._thread
        if thread is not None:
            thread.join(timeout)
        self._thread = None
        self._connected.clear()

    # ------------------------------------------------------------- 主循环

    def _run(self) -> None:
        backoff = 1.0
        while not self._stop.is_set() and not self._fatal.is_set():
            self._backoff_reset = False
            action = 'error'
            try:
                url = self._api.get_gateway()
                self.logger.debug('连接网关：%s', url)
                action = self._session(url)
            except QQApiError as exc:
                if self._stop.is_set():
                    break
                self._last_error = str(exc)
                hint = exc.hint()
                self.logger.warning('获取网关失败：%s%s', exc, f'（{hint}）' if hint else '')
                if exc.is_token_invalid:
                    self._api.invalidate_token()
            except Exception as exc:  # 网络异常、握手异常等
                if self._stop.is_set():
                    break
                self._last_error = str(exc)
                self.logger.warning('网关连接中断：%s', exc)
            finally:
                self._connected.clear()
                self._close_ws()

            if self._stop.is_set() or self._fatal.is_set():
                break
            if action == 'reidentify':
                self._reset_session()
            if action == 'fatal':
                break
            if self._backoff_reset:
                backoff = 1.0

            delay = min(backoff, self._max_backoff) + random.uniform(0, 0.5)
            self.logger.info('%.1f 秒后重连 QQ 网关（第 %s 次退避）', delay, int(backoff))
            if self._stop.wait(delay):
                break
            backoff = min(backoff * 2, self._max_backoff)

    def _session(self, url: str) -> str:
        """建立一次连接并读取事件，返回下一步动作。"""
        headers = {
            'Authorization': f'QQBot {self._api.get_access_token()}',
            'User-Agent': 'McQQBot/0.1 (MCDReforged)',
        }
        try:
            ws = self._connector(url, self._connect_timeout, headers)
        except Exception as exc:
            # 握手阶段 401 说明 access_token 失效，刷新后下一轮重试用新 token
            if isinstance(exc, websocket.WebSocketBadStatusException) and getattr(exc, 'status_code', None) == 401:
                self._api.invalidate_token()
            raise
        with self._ws_lock:
            self._ws = ws
        try:
            try:
                ws.settimeout(1.0)
            except Exception:  # pragma: no cover - 部分实现不支持
                pass

            hello = self._wait_hello(ws)
            interval_ms = float((hello.get('d') or {}).get('heartbeat_interval') or 45000)
            interval = max(0.2, interval_ms / 1000.0)
            self.logger.debug('网关 Hello，心跳间隔 %.1f 秒', interval)

            heartbeat = threading.Thread(
                target=self._heartbeat_loop,
                args=(ws, interval),
                name='McQQBot-Heartbeat',
                daemon=True,
            )
            self._heartbeat_stop.clear()
            heartbeat.start()
            try:
                if self._can_resume():
                    self.logger.info('尝试恢复 QQ 网关会话 %s（seq=%s）', self._session_id, self._seq)
                    self._send(self._resume_payload())
                else:
                    self._send(self._identify_payload())
                return self._read_loop(ws)
            finally:
                self._heartbeat_stop.set()
                heartbeat.join(min(interval + 1.0, 3.0))
        except GatewayError:
            raise
        except Exception:
            code = getattr(ws, 'close_status_code', None)
            if code in FATAL_CLOSE_CODES:
                self._fatal_reason = _fatal_message(code)
                self.logger.error(self._fatal_reason)
                self._fatal.set()
                return 'fatal'
            raise
        finally:
            with self._ws_lock:
                if self._ws is ws:
                    self._ws = None
            try:
                ws.close()
            except Exception:  # pragma: no cover
                pass

    def _wait_hello(self, ws: Any) -> Dict[str, Any]:
        deadline = self._clock() + self._connect_timeout
        while not self._stop.is_set():
            remaining = deadline - self._clock()
            if remaining <= 0:
                raise GatewayError('等待 Hello 超时')
            try:
                raw = ws.recv()
            except Exception as exc:
                if _is_timeout(exc):
                    continue
                raise
            if not raw:
                raise GatewayError('网关在 Hello 之前关闭连接')
            try:
                packet = json.loads(raw)
            except ValueError:
                continue
            if isinstance(packet, dict) and packet.get('op') == OP_HELLO:
                return packet
        raise GatewayError('已停止')

    def _read_loop(self, ws: Any) -> str:
        while not self._stop.is_set():
            try:
                raw = ws.recv()
            except Exception as exc:
                if _is_timeout(exc):
                    continue
                if self._stop.is_set():
                    break
                code = getattr(ws, 'close_status_code', None)
                action = self._action_for_close_code(code)
                if action == 'fatal':
                    self._fatal_reason = _fatal_message(code)
                    self.logger.error(self._fatal_reason)
                    self._fatal.set()
                    return 'fatal'
                self.logger.info('网关连接关闭（%s），准备%s', exc, '重新鉴权' if action == 'reidentify' else '恢复会话')
                return action
            if not raw:
                return 'resume'
            try:
                packet = json.loads(raw)
            except ValueError:
                self.logger.debug('忽略非 JSON 网关消息：%r', raw[:200])
                continue
            if not isinstance(packet, dict):
                continue
            action = self.handle_packet(packet)
            if action == 'fatal':
                return 'fatal'
            if action in ('reconnect', 'reidentify'):
                return 'resume' if action == 'reconnect' else 'reidentify'
        return 'resume'

    # ------------------------------------------------------------ 协议处理

    def handle_packet(self, packet: Dict[str, Any]) -> Optional[str]:
        """处理一个网关包；返回 ``reconnect`` / ``reidentify`` / ``fatal`` 或 None。"""
        op = packet.get('op')
        if op == OP_DISPATCH:
            seq = packet.get('s')
            if isinstance(seq, int):
                self._seq = seq
            event_type = str(packet.get('t') or '')
            data = packet.get('d')
            data = data if isinstance(data, dict) else {}
            self._last_event_at = self._clock()
            if event_type == 'READY':
                self._session_id = str(data.get('session_id') or '') or None
                user = data.get('user') or {}
                self.logger.info(
                    'QQ 机器人已连接：%s（session=%s）',
                    user.get('username') or user.get('id') or '未知',
                    self._session_id,
                )
                self._connected.set()
                self._backoff_reset = True
                if self._on_ready is not None:
                    try:
                        self._on_ready(data)
                    except Exception:
                        self.logger.exception('on_ready 回调异常')
                return None
            if event_type == 'RESUMED':
                self.logger.info('QQ 网关会话已恢复（seq=%s）', self._seq)
                self._connected.set()
                self._backoff_reset = True
                return None
            try:
                self._on_event(event_type, data)
            except Exception:
                self.logger.exception('处理事件 %s 时异常', event_type)
            return None

        if op == OP_HEARTBEAT_ACK:
            self._ack_event.set()
            return None
        if op == OP_RECONNECT:
            self.logger.info('网关要求重连（op 7）')
            return 'reconnect'
        if op == OP_INVALID_SESSION:
            self.logger.warning('网关会话失效（op 9），将重新鉴权')
            return 'reidentify'
        if op == OP_HELLO:
            return None
        self.logger.debug('忽略未知 op=%s', op)
        return None

    def _heartbeat_loop(self, ws: Any, interval: float) -> None:
        # 首包 d 为 null，之后用最新 seq
        if self._heartbeat_stop.wait(interval):
            return
        while not self._heartbeat_stop.is_set():
            self._ack_event.clear()
            try:
                self._send({'op': OP_HEARTBEAT, 'd': self._seq})
            except Exception as exc:
                self.logger.debug('心跳发送失败：%s', exc)
                self._close_ws()
                return
            # 心跳间隔内没收到 ACK，视为僵死连接
            if not self._ack_event.wait(interval):
                if self._heartbeat_stop.is_set():
                    return
                self.logger.warning('心跳未收到 ACK，主动断开以触发重连')
                self._close_ws()
                return
            if self._heartbeat_stop.wait(interval):
                return

    # ------------------------------------------------------------ 报文构造

    def _identify_payload(self) -> Dict[str, Any]:
        return {
            'op': OP_IDENTIFY,
            'd': {
                'token': f'QQBot {self._api.get_access_token()}',
                'intents': int(self._intents),
                'shard': [0, 1],
                'properties': {
                    '$os': 'linux',
                    '$browser': 'McQQBot',
                    '$device': 'MCDReforged',
                },
            },
        }

    def _resume_payload(self) -> Dict[str, Any]:
        return {
            'op': OP_RESUME,
            'd': {
                # Identify 要求 QQBot 前缀；Resume 文档示例为裸 token，这里统一带前缀
                'token': f'QQBot {self._api.get_access_token()}',
                'session_id': self._session_id,
                'seq': self._seq,
            },
        }

    def _can_resume(self) -> bool:
        return bool(self._session_id) and self._seq is not None

    def _reset_session(self) -> None:
        self._session_id = None
        self._seq = None

    # -------------------------------------------------------------- 发送/关闭

    def _send(self, payload: Dict[str, Any]) -> None:
        ws = self._ws
        if ws is None:
            raise GatewayError('WebSocket 未连接')
        data = json.dumps(payload, ensure_ascii=False)
        with self._send_lock:
            ws.send(data)

    def _close_ws(self) -> None:
        with self._ws_lock:
            ws = self._ws
        if ws is None:
            return
        try:
            ws.close()
        except Exception:  # pragma: no cover
            pass

    @staticmethod
    def _action_for_close_code(code: Optional[int]) -> str:
        if code in FATAL_CLOSE_CODES:
            return 'fatal'
        if code in REIDENTIFY_CLOSE_CODES:
            return 'reidentify'
        return 'resume'


def _is_timeout(exc: BaseException) -> bool:
    return isinstance(exc, (websocket.WebSocketTimeoutException, TimeoutError))


def _fatal_message(code: Optional[int]) -> str:
    if code in (4013, 4014):
        return f'事件订阅失败（WebSocket 关闭码 {code}）：请检查 qq.intents 与机器人已获权限'
    if code == 4914:
        return '机器人已下架，仅允许在沙箱环境连接'
    if code == 4915:
        return '机器人已被封禁'
    return f'机器人不可用（WebSocket 关闭码 {code}）'
