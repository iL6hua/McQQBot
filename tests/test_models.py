from mcqqbot.qq.models import GroupMessage


def event_data(content='<@!M2> 你好', mentions=None):
    return {
        'id': 'M1',
        'group_openid': 'G1',
        'content': content,
        'timestamp': '2026-07-21T10:00:00+08:00',
        'author': {'member_openid': 'M1', 'member_nickname': '发送者', 'member_role': 'member'},
        'mentions': mentions or [],
    }


def test_parse_mentions_and_names():
    message = GroupMessage.from_event(event_data(mentions=[
        {'member_openid': 'M2', 'member_nickname': '小明', 'scope': 'single'},
        {'id': 'all', 'scope': 'all', 'username': '全体成员'},
        {'member_openid': 'M3', 'username': 'Alex'},
    ]))
    assert message is not None
    assert [mention.openid for mention in message.mentions if not mention.is_all] == ['M2', 'M3']
    names = message.mention_names()
    assert names['M2'] == '小明'
    assert names['M3'] == 'Alex'
    assert names['all'] == '全体成员'


def test_mention_alias_has_priority():
    message = GroupMessage.from_event(event_data(mentions=[
        {'member_openid': 'M2', 'member_nickname': '小明'},
    ]))
    assert message.mention_names({'M2': 'Steve'})['M2'] == 'Steve'


def test_mention_name_is_sanitized():
    message = GroupMessage.from_event(event_data(mentions=[
        {'member_openid': 'M2', 'member_nickname': '§c小明\n'},
    ]))
    assert message.mention_names()['M2'] == '小明'


def test_timestamp_is_parsed():
    message = GroupMessage.from_event(event_data())
    assert message is not None
    assert message.timestamp.year == 2026
    assert message.timestamp.month == 7
