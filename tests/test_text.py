

from mcqqbot.text import (
    normalize,
    render_mentions,
    shorten_openid,
    strip_format_codes,
    strip_mentions,
    truncate,
)


def test_strip_format_codes():
    assert strip_format_codes('§aGreen§r text') == 'Green text'
    assert strip_format_codes('no codes') == 'no codes'


def test_strip_mentions_variants():
    assert strip_mentions('<@!123456> hello') == ' hello'
    assert strip_mentions('<@123456> hi') == ' hi'
    assert strip_mentions('<@all> all') == ' all'
    assert strip_mentions('a <@!1> b <@2> c') == 'a  b  c'


def test_render_mentions_with_nickname():
    assert render_mentions('<@!M2> 你好', {'M2': '小明'}) == '@小明 你好'
    assert render_mentions('<@M2> 你好', {'M2': '小明'}) == '@小明 你好'


def test_render_mentions_all_and_unknown():
    assert render_mentions('<@all> 集合', {}) == '@全体成员 集合'
    assert render_mentions('<@ABCDEFGH> hi', {}) == '@CDEFGH hi'


def test_render_mentions_leaves_plain_at_text():
    assert render_mentions('@Steve 你好', {}) == '@Steve 你好'


def test_truncate_edges():
    assert truncate('abc', 5) == 'abc'
    assert truncate('abcdef', 4) == 'abc…'
    assert truncate('abcdef', 1) == '…'
    assert truncate('abcdef', 0) == ''


def test_normalize_removes_control_and_newlines():
    assert normalize('a\x00b\nc\r\nd') == 'ab c d'
    assert normalize('a\n\n\nb', allow_newlines=True) == 'a\nb'
    assert normalize('  a   b  ') == 'a b'


def test_normalize_strips_colors_and_limits():
    result = normalize('§ctest§r ' + 'x' * 50, max_length=10)
    assert result.startswith('test')
    assert len(result) <= 10
    assert '§' not in result


def test_shorten_openid():
    assert shorten_openid('ABCDEF123456') == '123456'
    assert shorten_openid('ABC') == 'ABC'
    assert shorten_openid('') == ''
