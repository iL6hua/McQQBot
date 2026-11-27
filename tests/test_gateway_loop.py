"""网关线程与「Hello → Identify → READY → 事件」全流程测试。"""

import json
import logging
import time

import websocket

from mcqqbot.qq.gateway import GatewayClient


class FakeApi:
    def __init__(self):
        self.invalidated = 0
        self.gateway_calls = 0

    def get_access_token(self, force=False):
        return 'TOKEN'

    def invalidate_token(self):
        self.invalidated += 1

    def get_gateway(self):
        self.gateway_calls += 1
        return 'wss://example.test/websocket/'


class FakeWebSocket:
    def __init__(self, incoming):
        self.incoming = list(incoming)
        self.sent = []
        self.closed = False
        self.close_status_code = None
        self.timeout = 1.0

    def settimeout(self, value):
        self.timeout = value

    def recv(self):
        if self.incoming:
            return self.incoming.pop(0)
        time.sleep(0.005)
        raise websocket.WebSocketTimeoutException('timeout')

    def send(self, data):
        self.sent.append(json.loads(data))

    def close(self):
        self.closed = True


def packet(op, **kwargs):
    payload = {'op': op}
    payload.update(kwargs)
    return json.dumps(payload, ensure_ascii=False)


def wait_for(predicate, timeout=2.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_gateway_end_to_end_session():
    ws = FakeWebSocket([
        packet(10, d={'heartbeat_interval': 60000}),
        packet(0, s=1, t='READY', d={'session_id': 'S1', 'user': {'username': '机器人'}}),
        packet(0, s=2, t='GROUP_AT_MESSAGE_CREATE', d={'id': 'M1', 'group_openid': 'G1', 'content': 'hi'}),
    ])
    events = []
    connector_calls = []

    def connector(url, timeout, headers):
        connector_calls.append((url, headers))
        return ws

    gateway = GatewayClient(
        FakeApi(),
        lambda event_type, data: events.append((event_type, data)),
        intents=1 << 25,
        logger=logging.getLogger('test.gateway.loop'),
        connector=connector,
        connect_timeout=2.0,
    )
    gateway.start()
    try:
        assert gateway.wait_connected(2.0) is True
        assert wait_for(lambda: bool(events), 2.0) is True
        assert events[0][0] == 'GROUP_AT_MESSAGE_CREATE'
        assert events[0][1]['id'] == 'M1'
        assert gateway.session_id == 'S1'
        identify = [payload for payload in ws.sent if payload.get('op') == 2]
        assert identify and identify[0]['d']['intents'] == 33554432
        assert connector_calls[0][0] == 'wss://example.test/websocket/'
        assert connector_calls[0][1]['Authorization'] == 'QQBot TOKEN'
    finally:
        gateway.stop()

    assert ws.closed is True
    assert gateway.running is False


def test_gateway_handshake_401_invalidates_token():
    api = FakeApi()
    ws = FakeWebSocket([packet(10, d={'heartbeat_interval': 60000})])
    calls = {'count': 0}

    def connector(url, timeout, headers):
        calls['count'] += 1
        if calls['count'] == 1:
            raise websocket.WebSocketBadStatusException('Unauthorized', 401)
        return ws

    gateway = GatewayClient(
        api,
        lambda event_type, data: None,
        intents=1,
        logger=logging.getLogger('test.gateway.loop'),
        connector=connector,
        connect_timeout=1.0,
    )
    gateway.start()
    try:
        assert wait_for(lambda: api.invalidated >= 1, 2.0) is True
    finally:
        gateway.stop()
