"""Minecraft 侧的消息解析与 tellraw 构造。

这里刻意只依赖标准库：插件运行时把它生成的分量交给 MCDR 执行
``tellraw``，因此逻辑可以脱离 MCDR 单独测试。
"""

from __future__ import annotations

import ipaddress
import json
import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, Optional

from .text import normalize, shorten_openid

__all__ = [
    'PlayerChat',
    'parse_player_chat',
    'strip_system_chat_prefix',
    'extract_player_ip',
    'text_component',
    'status_component',
    'qq_chat_component',
    'tellraw',
    'display_member',
]

# 原版 / Spigot / Paper 的玩家聊天行都是 ``<name> message``；
# 名字里不可能出现尖括号与空白，长度也有限。
#
# Minecraft 26.3+ 的系统消息日志会带 ``System chat: `` 前缀；部分聊天格式
# 模组（例如 Styled Chat）会用系统消息输出玩家聊天，于是玩家聊天也会带上前缀。
# 未签名的原版聊天在 1.19+ 可能还会带 ``[Not Secure] ``。
SYSTEM_CHAT_PREFIX = 'System chat: '
_NOT_SECURE_PREFIX = '[Not Secure] '
_PLAYER_CHAT_RE = re.compile(
    r'^(?:System chat: )?(?:\[Not Secure\] )?<(?P<player>[^<>\s]{1,32})>\s?(?P<message>.*)$'
)


@dataclass(frozen=True)
class PlayerChat:
    player: str
    message: str


def strip_system_chat_prefix(line: str) -> str:
    """去掉 Minecraft 26.3+ 系统消息日志的 ``System chat: `` 前缀。"""
    text = line or ''
    if text.startswith(SYSTEM_CHAT_PREFIX):
        return text[len(SYSTEM_CHAT_PREFIX):]
    return text


def parse_player_chat(line: str) -> Optional[PlayerChat]:
    """从服务器日志行中解析玩家聊天，非聊天行返回 ``None``。

    同时兼容原版 ``<name> message``、未签名聊天的 ``[Not Secure]`` 前缀，
    以及 Minecraft 26.3+ / 聊天格式模组输出的 ``System chat: `` 形式。
    """
    if not line:
        return None
    match = _PLAYER_CHAT_RE.match(line)
    if match is None:
        return None
    message = match.group('message')
    if not message.strip():
        return None
    return PlayerChat(player=match.group('player'), message=message)


def display_member(member_openid: str, aliases: Optional[Dict[str, str]] = None) -> str:
    """QQ 群事件不返回昵称，优先用配置别名，否则展示 openid 尾部。"""
    aliases = aliases or {}
    if member_openid in aliases:
        alias = str(aliases[member_openid]).strip()
        if alias:
            return alias
    return shorten_openid(member_openid)


def extract_player_ip(text: str) -> str:
    """从原版登录行里提取玩家 IP；解析不到时返回空串。

    支持的格式：

    * ``Steve[/127.0.0.1:9864] logged in with entity id ...``
    * ``Steve[/[2001:db8::1]:9864] logged in with entity id ...``
    * ``Steve[local]`` / ``Steve[IP hidden]`` → 空串
    """
    if not text:
        return ''
    marker = '] logged in with entity id'
    marker_index = text.lower().find(marker)
    if marker_index < 0:
        return ''
    prefix = text[:marker_index]

    slash_index = prefix.rfind('[/')
    if slash_index >= 0:
        address = prefix[slash_index + 2:]
    else:
        bracket_index = prefix.rfind('[')
        if bracket_index < 0:
            return ''
        address = prefix[bracket_index + 1:]
    address = address.strip()
    if not address or address.lower() in ('local', 'ip hidden'):
        return ''

    if address.startswith('['):
        end = address.find(']')
        if end < 0:
            return ''
        host = address[1:end]
    elif address.count(':') == 1:
        host = address.rsplit(':', 1)[0]
    else:
        host = address

    try:
        return str(ipaddress.ip_address(host.strip()))
    except ValueError:
        return ''


def text_component(
    text: str,
    *,
    color: Optional[str] = None,
    bold: bool = False,
    italic: bool = False,
    hover: Optional[Iterable[str]] = None,
) -> Dict[str, Any]:
    """构造一个 tellraw 文本分量。"""
    component: Dict[str, Any] = {'text': text}
    if color:
        component['color'] = color
    if bold:
        component['bold'] = True
    if italic:
        component['italic'] = True
    if hover:
        lines = [str(line) for line in hover if str(line).strip()]
        if lines:
            component['hoverEvent'] = {
                'action': 'show_text',
                'contents': [{'text': line} for line in lines],
            }
    return component


def status_component(text: str, color: str = 'gray') -> Dict[str, Any]:
    """系统提示（上下线、插件状态等）使用的灰色文本。"""
    return text_component(text, color=color)


def qq_chat_component(
    prefix: str,
    member: str,
    message: str,
    *,
    hover: Optional[Iterable[str]] = None,
    member_color: str = 'aqua',
    message_color: str = 'white',
    prefix_color: str = 'dark_aqua',
) -> Dict[str, Any]:
    """``[QQ] <成员> 消息`` 形式的聊天分量，名字与正文分色。"""
    return {
        'text': '',
        'extra': [
            text_component(f'{prefix} ', color=prefix_color, hover=hover),
            text_component(f'<{member}> ', color=member_color),
            text_component(message, color=message_color),
        ],
    }


def tellraw(component: Dict[str, Any], targets: str = '@a') -> str:
    """把分量包装成可直接交给服务器执行的 ``tellraw`` 命令。

    ``ensure_ascii=False`` 保证中文原样输出；``json.dumps`` 负责转义引号与
    反斜杠，因此玩家消息无法突破字符串边界注入额外 JSON。
    """
    payload = json.dumps(component, ensure_ascii=False, separators=(',', ':'))
    return f'tellraw {targets} {payload}'


def normalize_message(text: str, max_length: int = 256) -> str:
    """MC 聊天行的清洗：单行、定长、去格式符。"""
    return normalize(text, max_length=max_length, allow_newlines=False)
