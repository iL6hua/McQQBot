import logging

import pytest

from mcqqbot.qq.gateway import GatewayClient


class FakeApi:
    def __init__(self):
        self.token = 'TOKEN'
        self.invalidated = 0

    def get_access_token(self, force=False):
        return self.token

    def invalidate_token(self):
        self.invalidated += 1


def make_gateway(events=None, ready=None):
    events = events if events is not None else []
    gateway = GatewayClient(
        FakeApi(),
        lambda event_type, data: events.append((event_type, data)),
        intents=1 << 25,
        logger=logging.getLogger('test.gateway'),
        on_ready=ready,
    )
    return gateway, events


def test_identify_payload():
    gateway, _ = make_gateway()
    payload = gateway._identify_payload()
    assert payload['op'] == 2
    assert payload['d']['token'] == 'QQBot TOKEN'
    assert payload['d']['intents'] == 33554432
    assert payload['d']['shard'] == [0, 1]
    assert 'properties' in payload['d']


def test_resume_payload_after_ready():
    gateway, _ = make_gateway()
    gateway.handle_packet({'op': 0, 's': 7, 't': 'READY', 'd': {'session_id': 'S1', 'user': {'username': 'bot'}}})
    payload = gateway._resume_payload()
    assert payload['op'] == 6
    assert payload['d']['session_id'] == 'S1'
    assert payload['d']['seq'] == 7
    assert payload['d']['token'].startswith('QQBot ')


def test_ready_packet_sets_state():
    ready = []
    gateway, events = make_gateway(ready=ready.append)
    result = gateway.handle_packet(
        {'op': 0, 's': 1, 't': 'READY', 'd': {'session_id': 'S1', 'user': {'username': '测试机器人'}}}
    )
    assert result is None
    assert gateway.connected is True
    assert gateway.session_id == 'S1'
    assert gateway.seq == 1
    assert ready and ready[0]['session_id'] == 'S1'
    assert events == []


def test_dispatch_event_calls_callback():
    gateway, events = make_gateway()
    gateway.handle_packet(
        {'op': 0, 's': 2, 't': 'GROUP_AT_MESSAGE_CREATE', 'd': {'id': 'M1', 'group_openid': 'G1'}}
    )
    assert events == [('GROUP_AT_MESSAGE_CREATE', {'id': 'M1', 'group_openid': 'G1'})]
    assert gateway.seq == 2


def test_dispatch_callback_exception_is_isolated():
    def boom(event_type, data):
        raise ValueError('callback failed')

    gateway = GatewayClient(FakeApi(), boom, intents=1, logger=logging.getLogger('test.gateway'))
    assert gateway.handle_packet({'op': 0, 's': 3, 't': 'X', 'd': {}}) is None


def test_heartbeat_ack_sets_event():
    gateway, _ = make_gateway()
    gateway.handle_packet({'op': 11})
    assert gateway._ack_event.is_set()


@pytest.mark.parametrize('op,expected', [(7, 'reconnect'), (9, 'reidentify')])
def test_control_opcodes(op, expected):
    gateway, _ = make_gateway()
    assert gateway.handle_packet({'op': op}) == expected


def test_unknown_opcode_ignored():
    gateway, _ = make_gateway()
    assert gateway.handle_packet({'op': 99}) is None


def test_close_code_mapping():
    assert GatewayClient._action_for_close_code(4915) == 'fatal'
    assert GatewayClient._action_for_close_code(4914) == 'fatal'
    assert GatewayClient._action_for_close_code(4014) == 'fatal'
    assert GatewayClient._action_for_close_code(4013) == 'fatal'
    assert GatewayClient._action_for_close_code(4006) == 'reidentify'
    assert GatewayClient._action_for_close_code(4009) == 'resume'
    assert GatewayClient._action_for_close_code(None) == 'resume'


def test_wait_connected_timeout():
    gateway, _ = make_gateway()
    assert gateway.wait_connected(0.01) is False


def test_stop_without_start_is_safe():
    gateway, _ = make_gateway()
    gateway.stop()
    assert gateway.running is False
