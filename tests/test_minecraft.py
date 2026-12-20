import json

from mcqqbot.minecraft import (
    PlayerChat,
    display_member,
    extract_player_ip,
    parse_player_chat,
    qq_chat_component,
    status_component,
    tellraw,
    text_component,
)


def test_parse_player_chat():
    assert parse_player_chat('<Steve> hello') == PlayerChat('Steve', 'hello')
    assert parse_player_chat('<Steve>hello') == PlayerChat('Steve', 'hello')
    assert parse_player_chat('[12:00:00] <Alex> hi there') is None
    assert parse_player_chat('<Steve>   ') is None
    assert parse_player_chat('Steve: hello') is None
    assert parse_player_chat('') is None


def test_parse_player_chat_minecraft_26_3_system_chat():
    # MC 26.3+ 的系统消息日志前缀；Styled Chat 会用它输出玩家聊天。
    assert parse_player_chat('System chat: <Steve> hello') == PlayerChat('Steve', 'hello')
    assert parse_player_chat('System chat: <Steve>hello') == PlayerChat('Steve', 'hello')
    assert parse_player_chat('System chat: [Not Secure] <Alex> hi') == PlayerChat('Alex', 'hi')
    assert parse_player_chat('[Not Secure] <Alex> hi') == PlayerChat('Alex', 'hi')
    # 只剥离开头的日志前缀，不吞聊天正文里相似的内容。
    assert parse_player_chat('System chat: <Steve> System chat: <Alex> hi') == PlayerChat(
        'Steve', 'System chat: <Alex> hi'
    )
    assert parse_player_chat('System chat: Steve joined the game') is None
    assert parse_player_chat('System chat: <Steve>   ') is None


def test_extract_player_ip():
    assert extract_player_ip('Steve[/127.0.0.1:9864] logged in with entity id 1 at (0, 0, 0)') == '127.0.0.1'
    assert extract_player_ip('Steve[local] logged in with entity id 1') == ''
    assert extract_player_ip('Steve[IP hidden] logged in with entity id 1') == ''
    assert extract_player_ip('Steve[/[2001:db8::1]:9864] logged in with entity id 1') == '2001:db8::1'
    assert extract_player_ip('Steve[/[::1]:9864] logged in with entity id 1') == '::1'
    assert extract_player_ip('no ip here') == ''


def test_display_member():
    assert display_member('ABCDEFGH') == 'CDEFGH'
    assert display_member('ABCDEFGH', {'ABCDEFGH': '小明'}) == '小明'
    assert display_member('ABCDEFGH', {'ABCDEFGH': '   '}) == 'CDEFGH'


def test_tellraw_escapes_quotes_and_newlines():
    component = qq_chat_component('[QQ]', 'Steve', 'say "hi"\nnew line')
    command = tellraw(component)
    assert command.startswith('tellraw @a ')
    payload = json.loads(command[len('tellraw @a '):])
    joined = json.dumps(payload, ensure_ascii=False)
    assert '\\"hi\\"' in joined
    assert '\\n' in joined
    # 注入的 JSON 结构不能突破文本节点
    assert payload['extra'][2]['text'] == 'say "hi"\nnew line'


def test_qq_chat_component_structure():
    component = qq_chat_component('[QQ]', '小明', '你好', hover=['来自 QQ 群'])
    assert component['text'] == ''
    assert component['extra'][0]['text'] == '[QQ] '
    assert component['extra'][0]['color'] == 'dark_aqua'
    assert component['extra'][1]['text'] == '<小明> '
    assert component['extra'][1]['color'] == 'aqua'
    assert component['extra'][2]['text'] == '你好'
    assert component['extra'][0]['hoverEvent']['contents'][0]['text'] == '来自 QQ 群'


def test_text_component_hover_skips_blank_lines():
    component = text_component('x', hover=['', '  ', 'ok'])
    assert component['hoverEvent']['contents'] == [{'text': 'ok'}]


def test_status_component_default_color():
    assert status_component('hello')['color'] == 'gray'


def test_chinese_is_not_ascii_escaped():
    command = tellraw(status_component('服务器已启动'))
    assert '服务器已启动' in command
