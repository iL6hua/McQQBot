"""从服务器日志里识别可转发的成就、玩家死亡与命名实体死亡事件。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Mapping, Optional

from .entity_names import ENTITY_NAMES
from .minecraft import strip_system_chat_prefix

__all__ = [
    'Advancement',
    'NamedEntityDeath',
    'PlayerDeath',
    'parse_advancement',
    'parse_named_entity_death',
    'parse_player_death',
    'translate_death_message',
    'entity_display_name',
]

_ADVANCEMENT_RE = re.compile(
    r'^(?P<player>[A-Za-z0-9_]{1,16}) '
    r'(?P<action>has made the advancement|has completed the challenge|has reached the goal) '
    r'\[(?P<title>[^\]]+)\]$'
)
_ACTION_NAMES = {
    'has made the advancement': '达成进度',
    'has completed the challenge': '完成挑战',
    'has reached the goal': '达成目标',
}
_NAMED_ENTITY_RE = re.compile(
    r"^Named entity (?P<type>\S+?)\['(?P<name>.*?)'/\d+.*?\] died: (?P<message>.+)$"
)
_PLAYER_DEATH_RE = re.compile(
    r'^(?P<victim>[A-Za-z0-9_]{1,16}) '
    r'(?P<message>'
    r'was .+ by .+'
    r'|was pricked to death'
    r'|was poked to death'
    r'|was frozen to death'
    r'|drowned'
    r'|blew up'
    r'|fell .+'
    r'|hit the ground too hard'
    r'|burned to death'
    r'|went up in flames'
    r'|walked into fire'
    r'|starved to death'
    r'|suffocated in a wall'
    r'|tried to swim in lava'
    r'|froze to death'
    r'|withered away'
    r'|experienced kinetic energy'
    r'|left the confines of this world'
    r'|died(?: from .+)?'
    r')$'
)

#: ``was <verb> by <killer>`` 的中文动词
_VERB_NAMES = {
    'slain': '杀死',
    'killed': '杀死',
    'shot': '射杀',
    'blown up': '炸死',
    'fireballed': '用火球炸死',
    'pummeled': '捶死',
    'impaled': '刺死',
    'stung': '蜇死',
    'bitten': '咬死',
    'squashed': '压死',
    'smashed': '砸死',
    'skewered': '刺穿',
    'speared': '用矛刺死',
    'struck down': '击倒',
    'doomed to fall': '推下',
}
#: 没有 ``by`` 的环境死亡
_ENV_NAMES = {
    'drowned': '淹死了',
    'blew up': '爆炸死了',
    'fell from a high place': '从高处摔死了',
    'fell while climbing': '爬高时摔死了',
    'hit the ground too hard': '摔得太重死了',
    'burned to death': '被烧死了',
    'went up in flames': '被烧死了',
    'walked into fire': '走进火里烧死了',
    'starved to death': '饿死了',
    'suffocated in a wall': '在墙里窒息死了',
    'tried to swim in lava': '试图在岩浆里游泳死了',
    'froze to death': '冻死了',
    'withered away': '凋零死了',
    'experienced kinetic energy': '因动能过大摔死了',
    'left the confines of this world': '掉入虚空死了',
    'was pricked to death': '被刺死了',
    'was poked to death': '被戳死了',
    'was frozen to death': '冻死了',
    'died': '死了',
}
_SPECIAL_KILLERS = {'lightning': '闪电', 'lightning bolt': '闪电', 'magic': '魔法'}
_KILL_RE = re.compile(r'^(?P<victim>.+?) was (?P<verb>.+?) by (?P<killer>.+)$')


@dataclass(frozen=True)
class Advancement:
    player: str
    kind: str
    title: str


@dataclass(frozen=True)
class NamedEntityDeath:
    type: str
    name: str
    entity: str
    message: str

    @property
    def label(self) -> str:
        return f'{self.entity}「{self.name}」' if self.name else self.entity


@dataclass(frozen=True)
class PlayerDeath:
    victim: str
    message: str


def entity_display_name(raw_type: str, overrides: Optional[Mapping[str, str]] = None) -> str:
    """把日志里的实体类名/id 转成中文名；``overrides`` 优先。"""
    normalized = _normalize_entity_key(raw_type)
    if overrides:
        for key, value in overrides.items():
            if _normalize_entity_key(key) == normalized and str(value or '').strip():
                return str(value).strip()
    if normalized in ENTITY_NAMES:
        return ENTITY_NAMES[normalized]
    if normalized.startswith('class_'):
        return '未知生物'
    return normalized or '未知生物'


def _normalize_entity_key(raw_type: str) -> str:
    key = (raw_type or '').strip()
    if key.startswith('net.minecraft.'):
        key = key[len('net.minecraft.'):]
    if '/' in key:
        key = key.rsplit('/', 1)[-1]
    if key.startswith('minecraft:'):
        key = key.split(':', 1)[1]
    if key.endswith('Entity') and len(key) > len('Entity'):
        key = re.sub(r'(?<!^)(?=[A-Z])', '_', key[:-len('Entity')]).lower()
    return key


def parse_advancement(content: str) -> Optional[Advancement]:
    match = _ADVANCEMENT_RE.match(strip_system_chat_prefix((content or '').strip()))
    if match is None:
        return None
    return Advancement(
        player=match.group('player'),
        kind=_ACTION_NAMES[match.group('action')],
        title=match.group('title').strip(),
    )


def parse_named_entity_death(
    content: str,
    entity_names: Optional[Mapping[str, str]] = None,
) -> Optional[NamedEntityDeath]:
    match = _NAMED_ENTITY_RE.match(strip_system_chat_prefix((content or '').strip()))
    if match is None:
        return None
    message = match.group('message').strip()
    if not message:
        return None
    raw_type = match.group('type').strip()
    return NamedEntityDeath(
        type=raw_type,
        name=match.group('name').strip(),
        entity=entity_display_name(raw_type, entity_names),
        message=message,
    )


def parse_player_death(content: str) -> Optional[PlayerDeath]:
    match = _PLAYER_DEATH_RE.match(strip_system_chat_prefix((content or '').strip()))
    if match is None:
        return None
    victim = match.group('victim')
    message = match.group('message').strip()
    return PlayerDeath(victim=victim, message=f'{victim} {message}') if message else None


def translate_death_message(message: str, *, include_victim: bool = True) -> str:
    """把英文死亡消息翻成中文。

    ``include_victim=False`` 时只返回“被 X 杀死/摔死了”这部分，供命名实体
    用“猪「name」 + 动作”的形式拼接。
    """
    text = (message or '').strip()
    if not text:
        return ''

    match = _KILL_RE.match(text)
    if match is not None:
        victim = match.group('victim').strip()
        action = _translate_kill(match.group('verb').strip(), match.group('killer').strip())
        return f'{victim} {action}' if include_victim else action

    victim, separator, rest = text.partition(' ')
    if separator:
        lowered = rest.strip().lower()
        action = _ENV_NAMES.get(lowered)
        if action is None:
            if lowered.startswith('fell '):
                action = '摔死了'
            elif lowered.startswith('died'):
                action = '死了'
        if action:
            return f'{victim} {action}' if include_victim else action

    return text if include_victim else (rest.strip() if separator else text)


def _translate_kill(verb: str, killer: str) -> str:
    verb_key = ' '.join(verb.lower().split())
    killer_display = _SPECIAL_KILLERS.get(killer.lower(), killer)
    if killer_display == '闪电' or (verb_key == 'struck' and killer.lower() in ('lightning', 'lightning bolt')):
        return '被闪电劈死'

    action = _VERB_NAMES.get(verb_key)
    if action is None:
        return f'被 {killer_display} 攻击（{verb}）'

    if ' using ' in killer_display:
        who, _, item = killer_display.partition(' using ')
        return f'被 {who} 用 {item} {action}'
    return f'被 {killer_display} {action}'
