import json
import logging
import time

from mcqqbot.bridge import Bridge, Outgoing
from mcqqbot.config import AppConfig
from mcqqbot.qq.errors import QQApiError


class FakeClock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class FakeSender:
    def __init__(self, errors=None):
        self.calls = []
        self.errors = list(errors or [])

    def send_group_message(self, group_openid, content, *, msg_id=None, msg_seq=None):
        self.calls.append(
            {'group': group_openid, 'content': content, 'msg_id': msg_id, 'msg_seq': msg_seq}
        )
        if self.errors:
            error = self.errors.pop(0)
            if error is not None:
                raise error
        return {'id': f'm{len(self.calls)}'}


def make_config(**overrides):
    config = AppConfig()
    config.qq.appid = 'appid'
    config.qq.secret = 'secret'
    config.qq.group_openids = ['G1']
    config.qq.active_daily_limit = 10
    config.bridge.server_name = 'MC'
    for dotted, value in overrides.items():
        section, name = dotted.split('__')
        setattr(getattr(config, section), name, value)
    return config


def make_bridge(config=None, sender=None, clock=None, mc=None, commands=None, state=None, status_provider=None, mcdr_sink=None, rcon_sink=None):
    config = config or make_config()
    sender = sender or FakeSender()
    clock = clock or FakeClock()
    mc = mc if mc is not None else []
    commands = commands if commands is not None else []
    bridge = Bridge(
        config,
        sender,
        mc_sink=mc.append,
        command_sink=commands.append,
        mcdr_command_sink=mcdr_sink,
        rcon_sink=rcon_sink,
        logger=logging.getLogger('test.bridge'),
        state=state,
        clock=clock,
        sleep=clock.advance,
        status_provider=status_provider,
    )
    return bridge, sender, mc, commands, clock


def qq_event(
    content='hello',
    message_id='M1',
    group='G1',
    member='MEMBER',
    member_name='小明',
    role='member',
    attachments=None,
    bot=False,
):
    return {
        'id': message_id,
        'content': content,
        'group_openid': group,
        'timestamp': '2026-07-21T10:00:00+08:00',
        'author': {
            'member_openid': member,
            'member_nickname': member_name,
            'member_role': role,
            'bot': bot,
        },
        'attachments': attachments or [],
    }


# ------------------------------------------------------------------ MC → QQ


def test_mc_chat_formats_and_enqueues():
    bridge, _, _, _, _ = make_bridge()
    bridge.on_mc_chat('Steve', 'hello')
    item = bridge._queue.get_nowait()
    assert item.group_openid == 'G1'
    assert item.content == '[MC] <Steve> hello'
    assert item.source == 'chat'


def test_mc_chat_filters():
    config = make_config(bridge__ignore_prefixes=['/'], bridge__block_patterns=['(?i)secret'])
    bridge, _, _, _, _ = make_bridge(config)
    bridge.on_mc_chat('Steve', '/w Alex hi')
    bridge.on_mc_chat('Steve', 'my SECRET plan')
    bridge.on_mc_chat('Steve', '   ')
    assert bridge._queue.empty()


def test_mc_chat_strips_urls():
    bridge, _, _, _, _ = make_bridge()
    bridge.on_mc_chat('Steve', 'see https://example.com/a?b=1 now')
    content = bridge._queue.get_nowait().content
    assert '[链接]' in content
    assert 'https://' not in content


def test_mc_chat_can_keep_urls():
    bridge, _, _, _, _ = make_bridge(make_config(bridge__allow_urls=True))
    bridge.on_mc_chat('Steve', 'see https://example.com/a')
    assert 'https://example.com/a' in bridge._queue.get_nowait().content


def test_template_error_falls_back_to_default():
    bridge, _, _, _, _ = make_bridge(make_config(bridge__mc_chat_template='{missing} {player}'))
    bridge.on_mc_chat('Steve', 'hello')
    assert bridge._queue.get_nowait().content == '[MC] <Steve> hello'


def test_queue_overflow_drops_oldest():
    bridge, _, _, _, _ = make_bridge(make_config(qq__max_queue_size=1))
    bridge.on_mc_chat('Steve', 'first')
    bridge.on_mc_chat('Steve', 'second')
    assert bridge._queue.qsize() == 1
    assert 'second' in bridge._queue.get_nowait().content
    assert bridge.dropped == 1


# ------------------------------------------------------------------ QQ → MC


def test_qq_message_relays_to_mc():
    bridge, _, mc, _, _ = make_bridge()
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', qq_event('#send 你好'))
    assert len(mc) == 1
    assert mc[0].startswith('tellraw @a ')
    payload = json.loads(mc[0][len('tellraw @a '):])
    combined = json.dumps(payload, ensure_ascii=False)
    assert '[QQ] ' in combined
    assert '<小明> ' in combined
    assert '你好' in combined


def test_plain_at_message_no_longer_relays():
    bridge, _, mc, _, _ = make_bridge()
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', qq_event('你好'))
    assert mc == []
    assert '#send' in bridge._queue.get_nowait().content


def test_plain_full_message_relays():
    bridge, _, mc, _, _ = make_bridge()
    bridge.on_qq_event('GROUP_MESSAGE_CREATE', qq_event('你好'))
    assert len(mc) == 1
    assert '你好' in mc[0]


def test_at_message_command_is_executed():
    bridge, _, mc, _, _ = make_bridge()
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', qq_event('@小明 #help'))
    assert mc == []
    assert '#help' in bridge._queue.get_nowait().content


def test_at_message_command_without_space():
    bridge, _, mc, _, _ = make_bridge()
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', qq_event('@小明#help'))
    assert mc == []
    assert '#help' in bridge._queue.get_nowait().content


def test_full_message_at_bot_command():
    bridge, _, mc, _, _ = make_bridge()
    bridge.set_bot_identity('BOT', '机器人')
    event = qq_event('<@!BOT>#help')
    event['mentions'] = [{'member_openid': 'BOT', 'member_nickname': '机器人'}]
    bridge.on_qq_event('GROUP_MESSAGE_CREATE', event)
    assert mc == []
    assert '#help' in bridge._queue.get_nowait().content


def test_full_message_at_other_user_with_known_command_executes():
    bridge, _, mc, _, _ = make_bridge()
    bridge.set_bot_identity('BOT', '机器人')
    event = qq_event('<@!OTHER>#help')
    event['mentions'] = [{'member_openid': 'OTHER', 'member_nickname': '小明'}]
    bridge.on_qq_event('GROUP_MESSAGE_CREATE', event)
    assert mc == []
    assert '#help' in bridge._queue.get_nowait().content


def test_at_message_send_command_is_executed():
    bridge, _, mc, _, _ = make_bridge()
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', qq_event('@小明 #send hi'))
    assert len(mc) == 1
    assert 'hi' in mc[0]


def test_at_message_command_with_mention_info():
    bridge, _, mc, _, _ = make_bridge()
    event = qq_event('<@!BOT> #help')
    event['mentions'] = [{'member_openid': 'BOT', 'member_nickname': '机器人'}]
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', event)
    assert mc == []
    assert '#help' in bridge._queue.get_nowait().content


def test_send_command_without_text_shows_usage():
    bridge, _, mc, _, _ = make_bridge()
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', qq_event('#send'))
    assert mc == []
    assert '#send' in bridge._queue.get_nowait().content


def test_send_command_respects_qq_to_mc_disabled():
    bridge, _, mc, _, _ = make_bridge(make_config(bridge__qq_to_mc=False))
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', qq_event('#send hi'))
    assert mc == []
    assert '已关闭' in bridge._queue.get_nowait().content


def test_qq_alias_overrides_nickname():
    bridge, _, mc, _, _ = make_bridge(make_config(bridge__member_aliases={'MEMBER': '史蒂夫'}))
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', qq_event('#send hi'))
    assert '史蒂夫' in mc[0]


def test_member_name_is_sanitized():
    bridge, _, mc, _, _ = make_bridge()
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', qq_event('#send hi', member_name='§c小明\n'))
    assert '§c' not in mc[0]
    assert '小明' in mc[0]


def test_qq_mention_is_rendered_with_nickname():
    bridge, _, mc, _, _ = make_bridge()
    event = qq_event('#send <@!M2> 你好')
    event['mentions'] = [{'member_openid': 'M2', 'member_nickname': '小明'}]
    bridge.on_qq_event('GROUP_MESSAGE_CREATE', event)
    assert '@小明' in mc[0]
    assert '你好' in mc[0]


def test_qq_mention_all_is_rendered():
    bridge, _, mc, _, _ = make_bridge()
    event = qq_event('#send <@all> 集合')
    event['mentions'] = [{'id': 'all', 'scope': 'all'}]
    bridge.on_qq_event('GROUP_MESSAGE_CREATE', event)
    assert '@全体成员' in mc[0]
    assert '集合' in mc[0]


def test_qq_mention_without_info_falls_back_to_openid_tail():
    bridge, _, mc, _, _ = make_bridge()
    bridge.on_qq_event('GROUP_MESSAGE_CREATE', qq_event('#send <@ABCDEFGH> hi'))
    assert '@CDEFGH' in mc[0]
    assert 'hi' in mc[0]


def test_qq_mention_uses_member_alias():
    bridge, _, mc, _, _ = make_bridge(make_config(bridge__member_aliases={'M2': 'Steve'}))
    event = qq_event('#send <@M2> 你好')
    event['mentions'] = [{'member_openid': 'M2', 'member_nickname': '小明'}]
    bridge.on_qq_event('GROUP_MESSAGE_CREATE', event)
    assert '@Steve' in mc[0]


def test_member_openids_are_recorded():
    bridge, _, _, _, _ = make_bridge()
    bridge.on_qq_event(
        'GROUP_MESSAGE_CREATE',
        qq_event('hi', message_id='M1', member='SENDER', member_name='发送者'),
    )
    assert any(item['openid'] == 'SENDER' and item['name'] == '发送者' for item in bridge.member_list())

    event = qq_event('<@M2> hi', message_id='M2')
    event['mentions'] = [{'member_openid': 'M2', 'member_nickname': '小明'}]
    bridge.on_qq_event('GROUP_MESSAGE_CREATE', event)
    assert any(item['openid'] == 'M2' and item['name'] == '小明' for item in bridge.member_list())


def test_whoami_returns_openid():
    bridge, _, _, _, _ = make_bridge()
    bridge.on_qq_event(
        'GROUP_AT_MESSAGE_CREATE',
        qq_event('#whoami', member='SENDER', member_name='小明'),
    )
    reply = bridge._queue.get_nowait().content
    assert 'SENDER' in reply
    assert '小明' in reply


def test_unknown_group_is_ignored():
    bridge, _, mc, _, _ = make_bridge()
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', qq_event(group='G2'))
    assert mc == []


def test_duplicate_message_is_ignored():
    bridge, _, mc, _, _ = make_bridge()
    event = qq_event('#send hi')
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', event)
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', event)
    assert len(mc) == 1


def test_bot_message_is_ignored():
    bridge, _, mc, _, _ = make_bridge()
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', qq_event('hi', bot=True))
    assert mc == []


def test_group_add_robot_only_logs():
    bridge, _, mc, _, _ = make_bridge()
    bridge.on_qq_event('GROUP_ADD_ROBOT', {'group_openid': 'G9'})
    assert mc == []


def test_bot_message_forwarded_when_enabled():
    bridge, _, mc, _, _ = make_bridge(make_config(bridge__accept_bot_messages=True))
    bridge.on_qq_event('GROUP_MESSAGE_CREATE', qq_event('bot says hi', bot=True))
    assert len(mc) == 1
    assert 'bot says hi' in mc[0]


def test_bot_command_is_not_executed():
    config = make_config(
        bridge__accept_bot_messages=True,
        commands__allow_mc_command=True,
        commands__admins=['MEMBER'],
    )
    bridge, _, mc, commands, _ = make_bridge(config)
    bridge.on_qq_event('GROUP_MESSAGE_CREATE', qq_event('#cmd say hi', bot=True))
    assert commands == []
    assert mc == []
    assert bridge._queue.empty()


def test_attachment_label():
    bridge, _, mc, _, _ = make_bridge()
    event = qq_event('#send', attachments=[{'content_type': 'image/jpeg', 'url': 'https://x'}])
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', event)
    assert '[图片]' in mc[0]


# ------------------------------------------------------------------ 发送策略


def test_passive_send_uses_msg_id_and_increments_seq():
    bridge, sender, _, _, _ = make_bridge()
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', qq_event())
    assert bridge._send_content('G1', 'reply one') is True
    assert bridge._send_content('G1', 'reply two') is True
    assert sender.calls[0]['msg_id'] == 'M1'
    assert sender.calls[0]['msg_seq'] == 1
    assert sender.calls[1]['msg_seq'] == 2


def test_passive_limit_falls_back_to_active():
    bridge, sender, _, _, _ = make_bridge(make_config(qq__passive_max_replies=1))
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', qq_event())
    assert bridge._send_content('G1', 'first') is True
    assert bridge._send_content('G1', 'second') is True
    assert sender.calls[0]['msg_id'] == 'M1'
    assert sender.calls[1]['msg_id'] is None
    assert bridge._state.active_sent('G1') == 1


def test_active_disabled_drops_when_no_window():
    bridge, sender, _, _, _ = make_bridge(make_config(qq__active_daily_limit=0))
    assert bridge._send_content('G1', 'hello') is False
    assert sender.calls == []


def test_passive_expired_falls_back_to_active():
    sender = FakeSender(errors=[QQApiError('expired', code=304103), None])
    bridge, sender, _, _, _ = make_bridge(sender=sender)
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', qq_event())
    assert bridge._send_content('G1', 'hello') is True
    assert len(sender.calls) == 2
    assert sender.calls[0]['msg_id'] == 'M1'
    assert sender.calls[1]['msg_id'] is None


def test_content_rejected_is_not_retried():
    sender = FakeSender(errors=[QQApiError('bad content', code=40034006)])
    bridge, sender, _, _, _ = make_bridge(sender=sender)
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', qq_event())
    assert bridge._send_content('G1', 'hello') is False
    assert len(sender.calls) == 1


def test_rate_limit_is_retried_with_same_seq():
    sender = FakeSender(errors=[QQApiError('slow down', code=1100100), None])
    bridge, sender, _, _, _ = make_bridge(sender=sender)
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', qq_event())
    assert bridge._send_content('G1', 'hello') is True
    assert len(sender.calls) == 2
    assert sender.calls[0]['msg_seq'] == 1
    assert sender.calls[1]['msg_seq'] == 1


def test_active_forbidden_blocks_group_for_today():
    errors = [QQApiError('no permission', code=40034105), None]
    bridge, sender, _, _, _ = make_bridge(sender=FakeSender(errors=errors))
    assert bridge._send_content('G1', 'hello') is False
    assert bridge._state.is_active_blocked('G1') is True
    assert bridge._send_content('G1', 'again') is False
    assert len(sender.calls) == 1


def test_audit_pending_passive_counts_as_sent():
    sender = FakeSender(errors=[QQApiError('audit', code=304024)])
    bridge, sender, _, _, _ = make_bridge(sender=sender)
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', qq_event())
    assert bridge._send_content('G1', 'hello') is True
    assert len(sender.calls) == 1


def test_audit_pending_active_counts_as_sent():
    sender = FakeSender(errors=[QQApiError('audit', code=304023)])
    bridge, sender, _, _, _ = make_bridge(sender=sender)
    assert bridge._send_content('G1', 'hello') is True
    assert bridge._state.active_sent('G1') == 1


def test_passive_only_mode_without_window_drops():
    bridge, sender, _, _, _ = make_bridge(make_config(qq__reply_mode='passive'))
    assert bridge._send_content('G1', 'hello') is False
    assert sender.calls == []


def test_active_mode_ignores_window():
    bridge, sender, _, _, _ = make_bridge(make_config(qq__reply_mode='active'))
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', qq_event())
    assert bridge._send_content('G1', 'hello') is True
    assert sender.calls[0]['msg_id'] is None


def test_worker_sends_queued_chat():
    bridge, sender, _, _, _ = make_bridge()
    bridge.start()
    try:
        bridge.on_mc_chat('Steve', 'hello')
        deadline = time.time() + 2.0
        while time.time() < deadline and not sender.calls:
            time.sleep(0.01)
    finally:
        bridge.stop()
    assert sender.calls and 'hello' in sender.calls[0]['content']


# ------------------------------------------------------------------ 命令


def test_help_command_replies_to_qq():
    bridge, _, mc, _, _ = make_bridge()
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', qq_event('#help'))
    item = bridge._queue.get_nowait()
    assert item.source == 'command'
    assert '#help' in item.content
    assert mc == []


def test_status_command_uses_provider():
    bridge, _, _, _, _ = make_bridge(status_provider=lambda: '一切正常')
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', qq_event('#status'))
    assert bridge._queue.get_nowait().content == '一切正常'


def test_unknown_command_reply():
    bridge, _, _, _, _ = make_bridge()
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', qq_event('#nope'))
    assert '未知命令' in bridge._queue.get_nowait().content


def test_mc_command_requires_admin():
    config = make_config(commands__allow_mc_command=True)
    bridge, _, _, commands, _ = make_bridge(config)
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', qq_event('#cmd say hi'))
    assert commands == []
    assert '权限' in bridge._queue.get_nowait().content

    config.commands.admins = ['MEMBER']
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', qq_event('#cmd say hi', message_id='M2'))
    assert commands == ['say hi']


def test_mc_command_can_be_disabled():
    config = make_config(commands__allow_mc_command=False, commands__admins=['MEMBER'])
    bridge, _, _, commands, _ = make_bridge(config)
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', qq_event('#cmd say hi'))
    assert commands == []
    assert '未开启' in bridge._queue.get_nowait().content


def test_mc_command_accepts_leading_slash():
    config = make_config(commands__allow_mc_command=True, commands__admins=['MEMBER'])
    bridge, _, _, commands, _ = make_bridge(config)
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', qq_event('#cmd /time set day', message_id='M1'))
    assert commands == ['time set day']
    bridge.on_server_output('Set the time to day')
    bridge._flush_command_capture()
    content = bridge._queue.get_nowait().content
    assert content == 'Set the time to day'


def test_mc_command_output_is_replied():
    config = make_config(commands__allow_mc_command=True, commands__admins=['MEMBER'])
    bridge, _, _, _, _ = make_bridge(config)
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', qq_event('#cmd list', message_id='M1'))
    bridge.on_server_output('There are 0 of a max of 20 players online:')
    bridge._flush_command_capture()
    content = bridge._queue.get_nowait().content
    assert content == 'There are 0 of a max of 20 players online:'


def test_mc_command_batch_output_uses_blank_line():
    config = make_config(commands__allow_mc_command=True, commands__admins=['MEMBER'])
    bridge, _, _, _, _ = make_bridge(config)
    bridge.on_qq_event(
        'GROUP_AT_MESSAGE_CREATE',
        qq_event('#cmd /time set day / /time set night / /tick rate 20', message_id='M1'),
    )
    bridge.on_server_output('Set the time to 1000')
    bridge.on_server_output('Set the time to 13000')
    bridge.on_server_output('Set the target tick rate to 20.0 per second')
    bridge._flush_command_capture()
    content = bridge._queue.get_nowait().content
    assert content == (
        'Set the time to 1000\n\n'
        'Set the time to 13000\n\n'
        'Set the target tick rate to 20.0 per second'
    )


def test_mc_command_two_results_use_one_blank_line():
    config = make_config(commands__allow_mc_command=True, commands__admins=['MEMBER'])
    bridge, _, _, _, _ = make_bridge(config)
    bridge.on_qq_event(
        'GROUP_AT_MESSAGE_CREATE',
        qq_event('#cmd time set day / time set night', message_id='M1'),
    )
    bridge.on_server_output('Set the time to 1000')
    bridge.on_server_output('Set the time to 13000')
    bridge._flush_command_capture()
    content = bridge._queue.get_nowait().content
    assert content == 'Set the time to 1000\n\nSet the time to 13000'


def test_mc_command_without_output_replies_fallback():
    config = make_config(commands__allow_mc_command=True, commands__admins=['MEMBER'])
    bridge, _, _, _, _ = make_bridge(config)
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', qq_event('#cmd say hi', message_id='M1'))
    bridge._flush_command_capture()
    content = bridge._queue.get_nowait().content
    assert '未收到服务器返回内容' in content


def test_mc_command_batch_executes_all():
    config = make_config(commands__allow_mc_command=True, commands__admins=['MEMBER'])
    bridge, _, _, commands, _ = make_bridge(config)
    bridge.on_qq_event(
        'GROUP_AT_MESSAGE_CREATE',
        qq_event('#cmd say hi / time set day / weather clear', message_id='M1'),
    )
    assert commands == ['say hi', 'time set day', 'weather clear']
    bridge.on_server_output('Batch output')
    bridge._flush_command_capture()
    content = bridge._queue.get_nowait().content
    assert content == 'Batch output'


def test_mc_command_hybrid_mcdr_and_server():
    config = make_config(commands__allow_mc_command=True, commands__admins=['MEMBER'])
    config.commands.allow_mcdr_command = True
    mcdr_calls = []

    def mcdr_sink(command, deliver):
        mcdr_calls.append(command)
        deliver('MCDR output')

    bridge, _, _, commands, _ = make_bridge(config, mcdr_sink=mcdr_sink)
    bridge.on_qq_event(
        'GROUP_AT_MESSAGE_CREATE',
        qq_event('#cmd !!pb / time set day', message_id='M1'),
    )
    assert mcdr_calls == ['!!pb']
    assert commands == ['time set day']
    bridge.on_server_output('Server output')
    bridge._flush_command_capture()
    content = bridge._queue.get_nowait().content
    assert content == 'MCDR output\n\nServer output'


def test_mcdr_only_groups_exactly_and_ignores_server_logs():
    config = make_config(commands__allow_mc_command=True, commands__admins=['MEMBER'])
    config.commands.allow_mcdr_command = True

    def mcdr_sink(command, deliver):
        if command == '!!pb list':
            deliver('PB output')
        else:
            deliver('MCDR line one\nMCDR line two')

    bridge, _, _, _, _ = make_bridge(config, mcdr_sink=mcdr_sink)
    bridge.on_qq_event(
        'GROUP_AT_MESSAGE_CREATE',
        qq_event('#cmd !!pb list / !!MCDR status', message_id='M1'),
    )
    bridge.on_server_output('No player was found')
    bridge._flush_command_capture()
    content = bridge._queue.get_nowait().content
    assert content == 'PB output\n\nMCDR line one\nMCDR line two'


def test_no_player_diagnostic_from_tellraw_is_filtered():
    config = make_config(commands__allow_mc_command=True, commands__admins=['MEMBER'])
    bridge, _, _, _, _ = make_bridge(config)
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', qq_event('#cmd list', message_id='M1'))
    bridge.on_server_output('No player was found')
    bridge.on_server_output('There are 0 of a max of 20 players online:')
    bridge._flush_command_capture()
    content = bridge._queue.get_nowait().content
    assert content == 'There are 0 of a max of 20 players online:'


def test_cmd_uses_rcon_for_server_commands():
    config = make_config(
        commands__allow_mc_command=True,
        commands__admins=['MEMBER'],
        commands__server_executor='rcon',
    )
    rcon_calls = []

    def rcon_sink(command):
        rcon_calls.append(command)
        return True, 'Set the time to 1000'

    bridge, _, _, commands, _ = make_bridge(config, rcon_sink=rcon_sink)
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', qq_event('#cmd time set day', message_id='M1'))
    assert rcon_calls == ['time set day']
    assert commands == []
    bridge.on_server_output('No player was found')
    bridge._flush_command_capture()
    assert bridge._queue.get_nowait().content == 'Set the time to 1000'


def test_cmd_auto_falls_back_to_stdin_when_rcon_unavailable():
    config = make_config(
        commands__allow_mc_command=True,
        commands__admins=['MEMBER'],
        commands__server_executor='auto',
    )
    bridge, _, _, commands, _ = make_bridge(config, rcon_sink=lambda command: (False, ''))
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', qq_event('#cmd list', message_id='M1'))
    assert commands == ['list']
    bridge.on_server_output('There are 0 of a max of 20 players online:')
    bridge._flush_command_capture()
    assert bridge._queue.get_nowait().content == 'There are 0 of a max of 20 players online:'


def test_cmd_rcon_strict_failure_does_not_fallback():
    config = make_config(
        commands__allow_mc_command=True,
        commands__admins=['MEMBER'],
        commands__server_executor='rcon',
    )
    bridge, _, _, commands, _ = make_bridge(config, rcon_sink=lambda command: (False, ''))
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', qq_event('#cmd list', message_id='M1'))
    assert commands == []
    bridge._flush_command_capture()
    content = bridge._queue.get_nowait().content
    assert 'RCON 不可用' in content


def test_cmd_rcon_does_not_consume_mcdr_prefix():
    config = make_config(
        commands__allow_mc_command=True,
        commands__admins=['MEMBER'],
        commands__server_executor='rcon',
    )
    rcon_calls = []
    mcdr_calls = []

    def rcon_sink(command):
        rcon_calls.append(command)
        return True, 'rcon output'

    def mcdr_sink(command, deliver):
        mcdr_calls.append(command)
        deliver('MCDR output')

    bridge, _, _, _, _ = make_bridge(config, mcdr_sink=mcdr_sink, rcon_sink=rcon_sink)
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', qq_event('#cmd !!pb list / list', message_id='M1'))
    assert mcdr_calls == ['!!pb list']
    assert rcon_calls == ['list']
    bridge._flush_command_capture()
    content = bridge._queue.get_nowait().content
    assert content == 'MCDR output\n\nrcon output'


def test_run_console_commands_direct_output_preserves_newlines():
    bridge, _, _, _, _ = make_bridge()
    outputs = []
    bridge.run_console_commands('time set day / list', outputs.append, direct=True)
    bridge.on_server_output('Set the time to 1000')
    bridge.on_server_output('There are 0 of a max of 20 players online:')
    bridge._flush_command_capture()
    assert outputs == ['Set the time to 1000\n\nThere are 0 of a max of 20 players online:']


def test_command_output_preserves_newlines_when_delivered():
    bridge, sender, _, _, _ = make_bridge()
    bridge._deliver(Outgoing('G1', 'line one\nline two', 1000.0, source='command'))
    assert sender.calls[0]['content'] == 'line one\nline two'


def test_mc_command_batch_keeps_urls_together():
    config = make_config(commands__allow_mc_command=True, commands__admins=['MEMBER'])
    bridge, _, _, commands, _ = make_bridge(config)
    bridge.on_qq_event(
        'GROUP_AT_MESSAGE_CREATE',
        qq_event('#cmd say https://example.com/a / say done', message_id='M1'),
    )
    assert commands == ['say https://example.com/a', 'say done']


def test_mc_command_batch_limit():
    config = make_config(commands__allow_mc_command=True, commands__admins=['MEMBER'])
    bridge, _, _, commands, _ = make_bridge(config)
    argument = ' / '.join(['say x'] * 21)
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', qq_event('#cmd ' + argument, message_id='M1'))
    assert commands == []
    assert '最多执行 20 条' in bridge._queue.get_nowait().content


def test_mc_command_batch_accepts_twenty():
    config = make_config(commands__allow_mc_command=True, commands__admins=['MEMBER'])
    bridge, _, _, commands, _ = make_bridge(config)
    argument = ' / '.join(['say x'] * 20)
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', qq_event('#cmd ' + argument, message_id='M1'))
    assert len(commands) == 20


def test_mc_command_batch_rejects_whole_batch_on_invalid_item():
    config = make_config(
        commands__allow_mc_command=True,
        commands__admins=['MEMBER'],
        bridge__max_mc_length=300,
    )
    bridge, _, _, commands, _ = make_bridge(config)
    bridge.on_qq_event(
        'GROUP_AT_MESSAGE_CREATE',
        qq_event('#cmd ' + 'x' * 300 + ' / say hi', message_id='M1'),
    )
    assert commands == []
    assert '第 1 条' in bridge._queue.get_nowait().content


def test_mc_command_batch_strips_leading_slashes():
    config = make_config(commands__allow_mc_command=True, commands__admins=['MEMBER'])
    bridge, _, _, commands, _ = make_bridge(config)
    bridge.on_qq_event(
        'GROUP_AT_MESSAGE_CREATE',
        qq_event('#cmd /time set day / /weather clear', message_id='M1'),
    )
    assert commands == ['time set day', 'weather clear']


def test_mcdr_command_executes_and_replies():
    calls = []

    def sink(command, deliver):
        calls.append(command)
        deliver('MCDR 状态正常')

    config = make_config(commands__allow_mcdr_command=True, commands__admins=['MEMBER'])
    bridge, _, _, _, _ = make_bridge(config, mcdr_sink=sink)
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', qq_event('#mcdr MCDR status', message_id='M1'))
    assert calls == ['!!MCDR status']
    assert bridge._queue.get_nowait().content == 'MCDR 状态正常'


def test_mcdr_command_can_be_disabled():
    config = make_config(commands__allow_mcdr_command=False, commands__admins=['MEMBER'])
    bridge, _, _, _, _ = make_bridge(config, mcdr_sink=lambda command, deliver: deliver('ok'))
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', qq_event('#mcdr MCDR status', message_id='M1'))
    assert '未开启' in bridge._queue.get_nowait().content


def test_mcdr_command_requires_admin():
    config = make_config(commands__allow_mcdr_command=True)
    bridge, _, _, _, _ = make_bridge(config, mcdr_sink=lambda command, deliver: deliver('ok'))
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', qq_event('#mcdr MCDR status', message_id='M1'))
    assert '没有执行' in bridge._queue.get_nowait().content


def test_group_admin_role_can_manage_when_enabled():
    config = make_config(commands__allow_group_admins=True, commands__allow_mc_command=True)
    bridge, _, _, commands, _ = make_bridge(config)
    bridge.on_qq_event('GROUP_AT_MESSAGE_CREATE', qq_event('#cmd say hi', role='owner'))
    assert commands == ['say hi']


# ------------------------------------------------------------------ 通知/状态


def test_notify_enqueues_for_all_groups():
    config = make_config(qq__group_openids=['G1', 'G2'])
    bridge, _, _, _, _ = make_bridge(config)
    bridge.notify('server started')
    groups = {bridge._queue.get_nowait().group_openid, bridge._queue.get_nowait().group_openid}
    assert groups == {'G1', 'G2'}


def test_notifications_use_server_name():
    config = make_config()
    config.bridge.server_name = 'Fabric 1.21.11'
    config.notify.server_startup = True
    config.notify.server_stop = True
    config.notify.player_join = True
    config.notify.player_left = True
    bridge, _, _, _, _ = make_bridge(config)

    bridge.notify_server_started()
    bridge.notify_server_stopped()
    bridge.notify_player_joined('Steve')
    bridge.notify_player_left('Alex')

    contents = [bridge._queue.get_nowait().content for _ in range(4)]
    assert contents[0] == '[Fabric 1.21.11] 服务器已启动'
    assert contents[1] == '[Fabric 1.21.11] 服务器已停止'
    assert contents[2] == '[Fabric 1.21.11] Steve 加入了游戏'
    assert contents[3] == '[Fabric 1.21.11] Alex 离开了游戏'


def test_player_join_notification_includes_region():
    config = make_config()
    config.bridge.server_name = 'Minecraft'
    config.notify.player_join = True
    bridge, _, _, _, _ = make_bridge(config)
    bridge.notify_player_joined('Steve', '中国广东东莞')
    assert bridge._queue.get_nowait().content == '[Minecraft] Steve 加入了游戏，来自：中国广东东莞'


def test_advancement_notification():
    config = make_config()
    config.notify.advancements = True
    bridge, _, _, _, _ = make_bridge(config)
    bridge.notify_advancement('Alex', '达成进度', 'Stone Age')
    assert bridge._queue.get_nowait().content == '[MC] Alex 达成进度：Stone Age'


def test_named_entity_death_notification():
    config = make_config()
    config.notify.named_entity_deaths = True
    bridge, _, _, _, _ = make_bridge(config)
    bridge.notify_named_entity_death('Bessie', '猪', '被 Steve 杀死')
    assert bridge._queue.get_nowait().content == '[MC] 猪「Bessie」 被 Steve 杀死'


def test_player_death_notification():
    config = make_config()
    config.notify.player_deaths = True
    bridge, _, _, _, _ = make_bridge(config)
    bridge.notify_player_death('Steve 被 Alex 用矛刺死')
    assert bridge._queue.get_nowait().content == '[MC] Steve 被 Alex 用矛刺死'


def test_snapshot_fields():
    bridge, _, _, _, _ = make_bridge()
    snapshot = bridge.snapshot()
    assert snapshot['running'] is False
    assert snapshot['queue'] == 0
    assert 'active' in snapshot


def test_stop_is_idempotent():
    bridge, _, _, _, _ = make_bridge()
    bridge.stop()
    bridge.stop()
