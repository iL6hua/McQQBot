"""QQ 群消息事件的数据模型。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, Mapping, Optional, Tuple

from ..text import normalize, shorten_openid

__all__ = ['Attachment', 'Mention', 'GroupMessage']


@dataclass(frozen=True)
class Attachment:
    url: str = ''
    content_type: str = ''
    filename: str = ''

    @property
    def label(self) -> str:
        """转成 MC 聊天里的一小段占位文字。"""
        content_type = (self.content_type or '').lower()
        if content_type.startswith('image/'):
            return '[图片]'
        if content_type == 'voice' or content_type.startswith('audio/'):
            return '[语音]'
        if content_type.startswith('video/'):
            return '[视频]'
        if content_type == 'file':
            return f'[文件]{self.filename}' if self.filename else '[文件]'
        return '[附件]'


@dataclass(frozen=True)
class Mention:
    """事件 ``mentions`` 数组中的一项。"""

    openid: str = ''
    name: str = ''
    is_all: bool = False
    is_bot: bool = False
    is_you: bool = False


@dataclass(frozen=True)
class GroupMessage:
    """``GROUP_AT_MESSAGE_CREATE`` / ``GROUP_MESSAGE_CREATE`` 的解析结果。"""

    id: str
    group_openid: str
    member_openid: str
    content: str
    timestamp: datetime
    member_name: str = ''
    member_role: str = ''
    attachments: Tuple[Attachment, ...] = ()
    mentions: Tuple[Mention, ...] = ()
    union_group_openid: str = ''
    is_bot: bool = False

    @property
    def display_name(self) -> str:
        """优先用平台返回的昵称，退化到 openid 尾部。"""
        name = (self.member_name or '').strip()
        return name or shorten_openid(self.member_openid)

    @property
    def is_from_admin(self) -> bool:
        return self.member_role in ('admin', 'owner')

    def mention_names(self, aliases: Optional[Mapping[str, str]] = None) -> Dict[str, str]:
        """构造 ``openid → 显示名`` 映射，供 :func:`render_mentions` 使用。

        优先使用 ``bridge.member_aliases``，其次群昵称 / 用户名；昵称同样要
        过一遍 :func:`normalize`，避免把 ``§`` 或换行带进游戏。
        """
        aliases = aliases or {}
        names: Dict[str, str] = {'all': '全体成员'}
        for mention in self.mentions:
            if mention.is_all:
                label = normalize(mention.name or '全体成员', max_length=32)
                names['all'] = label or '全体成员'
                continue
            if not mention.openid:
                continue
            label = aliases.get(mention.openid) or mention.name
            label = normalize(str(label or ''), max_length=32).lstrip('@').strip()
            if label:
                names[mention.openid] = label
        return names

    @classmethod
    def from_event(cls, data: Mapping[str, Any]) -> Optional['GroupMessage']:
        """从事件 ``d`` 构造；缺少必要字段时返回 ``None``。"""
        if not isinstance(data, Mapping):
            return None
        author = data.get('author') or {}
        if not isinstance(author, Mapping):
            author = {}
        group_openid = str(data.get('group_openid') or '').strip()
        message_id = str(data.get('id') or '').strip()
        if not group_openid or not message_id:
            return None

        member_openid = str(author.get('member_openid') or author.get('id') or '').strip()
        content = data.get('content')
        content = content if isinstance(content, str) else ''
        timestamp = _parse_timestamp(data.get('timestamp'))

        attachments = []
        for item in data.get('attachments') or ():
            if not isinstance(item, Mapping):
                continue
            attachments.append(
                Attachment(
                    url=str(item.get('url') or ''),
                    content_type=str(item.get('content_type') or ''),
                    filename=str(item.get('filename') or ''),
                )
            )

        mentions = []
        for item in data.get('mentions') or ():
            if not isinstance(item, Mapping):
                continue
            scope = str(item.get('scope') or '').strip().lower()
            openid = str(item.get('member_openid') or item.get('id') or '').strip()
            name = str(item.get('member_nickname') or item.get('username') or '').strip()
            if scope == 'all' or openid == 'all':
                mentions.append(Mention(is_all=True, name=name or '全体成员'))
            elif openid:
                mentions.append(
                    Mention(
                        openid=openid,
                        name=name,
                        is_bot=bool(item.get('bot')),
                        is_you=bool(item.get('is_you')),
                    )
                )

        return cls(
            id=message_id,
            group_openid=group_openid,
            member_openid=member_openid,
            content=content,
            timestamp=timestamp,
            member_name=str(author.get('member_nickname') or author.get('username') or '').strip(),
            member_role=str(author.get('member_role') or '').strip(),
            attachments=tuple(attachments),
            mentions=tuple(mentions),
            union_group_openid=str(data.get('union_group_openid') or '').strip(),
            is_bot=bool(author.get('bot')),
        )


def _parse_timestamp(raw: Any) -> datetime:
    """事件里是 RFC3339 字符串；解析失败时退化到当前时间，避免丢弃消息。"""
    if isinstance(raw, str) and raw.strip():
        text = raw.strip()
        if text.endswith('Z'):
            text = text[:-1] + '+00:00'
        try:
            return datetime.fromisoformat(text)
        except ValueError:
            pass
    if isinstance(raw, (int, float)):
        try:
            return datetime.fromtimestamp(raw)
        except (OverflowError, OSError, ValueError):
            pass
    return datetime.now().astimezone()
