"""文本清洗工具。

Minecraft 与 QQ 两端对文本的约束不同，桥接层必须把不可控输入先规整一遍：

* Minecraft 聊天行不能包含换行和控制字符，``§`` 会被客户端当作格式符解析；
* QQ 群消息单条长度有限（保守按 1200 字符处理），且不允许裸控制字符；
* QQ 的 @ 占位符 ``<@!123456>`` 是协议标记，展示前要还原成 ``@昵称``。
"""

from __future__ import annotations

import re
from typing import Mapping

__all__ = [
    'strip_format_codes',
    'strip_mentions',
    'render_mentions',
    'truncate',
    'normalize',
    'shorten_openid',
]

# 除 \t \n \r 之外的所有 C0 控制字符，外加 DEL
_CONTROL_RE = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')
_NEWLINE_RE = re.compile(r'\r\n|\r|\n')
_HSPACE_RE = re.compile(r'[ \t\f\v]+')
_FORMAT_CODE_RE = re.compile(r'\u00a7[0-9a-fk-orA-FK-OR]')
_MENTION_RE = re.compile(r'<@[^>]{1,64}>')
_MENTION_TOKEN_RE = re.compile(r'<@!?([^>]{1,64})>')
# 超过两个连续换行时压缩，避免 QQ 转 MC 时出现大片空白
_MULTI_NEWLINE_RE = re.compile(r'\n{2,}')


def strip_format_codes(text: str) -> str:
    """去掉 Minecraft 的 ``§x`` 格式符。"""
    return _FORMAT_CODE_RE.sub('', text)


def strip_mentions(text: str) -> str:
    """去掉 QQ 消息中的 ``<@openid>`` / ``<@all>`` 占位符。"""
    return _MENTION_RE.sub('', text)


def render_mentions(text: str, names: Mapping[str, str]) -> str:
    """把 QQ 的 @ 占位符还原成可读文本。

    ``names`` 以 ``member_openid``（或 ``all``）为键、显示名为值；找不到时
    退化为 openid 尾部，至少让游戏内知道“这里 @ 了谁”。
    """
    def replace(match: re.Match) -> str:
        key = match.group(1)
        if key == 'all':
            return f"@{names.get('all') or '全体成员'}"
        label = names.get(key)
        if label:
            return f'@{label}'
        return f'@{shorten_openid(key)}'

    return _MENTION_TOKEN_RE.sub(replace, text)


def truncate(text: str, max_length: int, ellipsis: str = '…') -> str:
    """按字符数截断，超长时补省略号，长度不会超过 ``max_length``。"""
    if max_length <= 0:
        return ''
    if len(text) <= max_length:
        return text
    if max_length <= len(ellipsis):
        return ellipsis[:max_length]
    return text[:max_length - len(ellipsis)] + ellipsis


def normalize(
    text: str,
    max_length: int = 1200,
    *,
    allow_newlines: bool = False,
    preserve_blank_lines: bool = False,
    remove_format_codes: bool = True,
) -> str:
    """把任意文本规整成安全、定长的单行（或受控多行）文本。

    :param text: 原始文本。
    :param max_length: 最大字符数，超过后截断并补 ``…``。
    :param allow_newlines: 是否保留换行；为 ``False`` 时换行会变成空格。
    :param preserve_blank_lines: 保留连续换行（用于命令结果的分组空行）。
    :param remove_format_codes: 是否移除 ``§`` 格式符。
    """
    if not text:
        return ''
    text = _CONTROL_RE.sub('', text)
    if allow_newlines:
        text = _NEWLINE_RE.sub('\n', text)
        if not preserve_blank_lines:
            text = _MULTI_NEWLINE_RE.sub('\n', text)
    else:
        text = _NEWLINE_RE.sub(' ', text)
    if remove_format_codes:
        text = strip_format_codes(text)
    text = _HSPACE_RE.sub(' ', text).strip()
    return truncate(text, max_length)


def shorten_openid(openid: str, keep: int = 6) -> str:
    """QQ 群消息不返回昵称，只能展示 openid 的尾部便于区分群成员。"""
    openid = (openid or '').strip()
    if len(openid) <= keep:
        return openid
    return openid[-keep:]
