"""插件配置模型。

配置以 JSON 存放在 MCDR 的 ``config/mcqqbot/config.json``。这里用纯
``dataclasses`` 表达，不依赖 MCDR，方便单元测试；插件入口负责读写文件。

设计约定：

* 所有字段都有默认值，缺省文件也能被解析（只是 AppID/Secret 为空时不启动）；
* 未知字段视为配置错误并给出精确路径，避免 ``appId`` 这类拼写错误静默失效；
* 校验分两级：``errors`` 阻止启动，``warnings`` 只写日志。
"""

from __future__ import annotations

import dataclasses
import os
import re
from dataclasses import dataclass, field, fields
from typing import (
    Any,
    Dict,
    List,
    Mapping,
    Optional,
    Sequence,
    Tuple,
    get_args,
    get_origin,
    get_type_hints,
)

from .templates import TemplateError, placeholders, render

__all__ = [
    'DEFAULT_INTENTS',
    'ConfigError',
    'QQConfig',
    'BridgeConfig',
    'CommandsConfig',
    'NotifyConfig',
    'GeoConfig',
    'AppConfig',
    'apply_env_overrides',
]

# GROUP_AT_MESSAGE_CREATE 属于群与 C2C 事件 intent。
DEFAULT_INTENTS = 1 << 25

_ALLOWED_PLACEHOLDERS = frozenset({'server', 'player', 'message', 'time', 'group', 'member'})


class ConfigError(ValueError):
    """配置解析或校验失败，``errors`` 保留全部问题。"""

    def __init__(self, errors: Sequence[str]):
        self.errors = list(errors)
        super().__init__('；'.join(self.errors) or '配置错误')


@dataclass
class QQConfig:
    """QQ 官方机器人接入参数。"""

    #: 开放平台「开发设置」里的 AppID / AppSecret
    appid: str = ''
    secret: str = ''
    #: 允许互通的群 openid 列表；为空时仅记录日志、不转发
    group_openids: List[str] = field(default_factory=list)
    #: 开放接口域名，国内为 https://api.bot.qq.com
    api_base: str = 'https://api.bot.qq.com'
    #: 可选 HTTP 代理，如 http://127.0.0.1:7890
    proxy: str = ''
    #: auto=被动优先、主动兜底；passive=只发被动回复；active=只发主动消息
    reply_mode: str = 'auto'
    #: 被动回复窗口（官方为 60 分钟，留 60 秒余量）
    passive_window_seconds: int = 3540
    #: 同一条 msg_id 下最多回复几条（普通机器人 5 条，群主/管理员身份 50 条）
    passive_max_replies: int = 5
    #: 每个群每天允许的主动消息条数，0 表示完全禁止主动推送
    active_daily_limit: int = 100
    #: 两条消息之间的最小间隔，避免触发频控
    min_interval_seconds: float = 1.0
    #: 待发送队列上限，超出时丢弃最旧的 MC 聊天
    max_queue_size: int = 200
    #: 接口与网关的连接/读取超时
    request_timeout: float = 15.0
    #: 断线重连的最大退避秒数
    reconnect_max_seconds: int = 60
    #: WebSocket intents，默认只订阅群与 C2C 事件
    intents: int = DEFAULT_INTENTS


@dataclass
class BridgeConfig:
    """消息互通的内容与格式。"""

    mc_to_qq: bool = True
    qq_to_mc: bool = True
    #: 是否接收其他 QQ 机器人发送的消息；默认关闭，避免机器人互相转发放大
    accept_bot_messages: bool = False
    #: MC → QQ 的文本模板，可用 {server} {player} {message} {time} {group}
    mc_chat_template: str = '[{server}] <{player}> {message}'
    #: QQ → MC 的前缀，实际显示为 ``[QQ] <成员> 消息``
    qq_prefix: str = '[QQ]'
    #: 服务器名，用于模板与启动通知
    server_name: str = 'Minecraft'
    #: 单条 QQ 消息最大字符数（官方上限更大，这里保守）
    max_qq_length: int = 1200
    #: 单条 MC 聊天最大字符数
    max_mc_length: int = 256
    #: 以这些前缀开头的 MC 聊天不转发（例如玩家指令 / 私聊mod）
    ignore_prefixes: List[str] = field(default_factory=list)
    #: 命中任一正则的 MC 聊天不转发
    block_patterns: List[str] = field(default_factory=list)
    #: 多条 MC 聊天合并成一条 QQ 消息的窗口秒数，0 表示不合并
    merge_window_seconds: float = 0.0
    #: 是否允许转发链接；群消息接口默认禁止 URL（40054010），关闭时替换成 [链接]
    allow_urls: bool = False
    #: 群成员 openid → 显示名，弥补群昵称缺失或与游戏 ID 不一致的问题
    member_aliases: Dict[str, str] = field(default_factory=dict)


@dataclass
class CommandsConfig:
    """QQ 群内可用的命令。"""

    prefix: str = '#'
    #: 允许执行管理命令的成员 openid
    admins: List[str] = field(default_factory=list)
    #: 是否允许群主/管理员（平台返回的 member_role）执行管理命令
    allow_group_admins: bool = False
    #: 是否允许管理员通过 QQ 执行 MC 控制台命令（危险，默认关闭）
    allow_mc_command: bool = False
    #: 是否允许管理员通过 QQ 执行 MCDR 命令（危险，默认关闭）
    allow_mcdr_command: bool = False
    #: 服务器命令执行方式：auto（RCON 优先，失败回退 stdin）/ rcon / stdin
    server_executor: str = 'auto'
    #: 未知命令是否回复提示
    reply_unknown: bool = True
    #: 帮助文本，空字符串则使用内置帮助
    help_text: str = ''


@dataclass
class NotifyConfig:
    """服务器事件推送（会消耗主动消息配额，默认关闭）。"""

    server_startup: bool = False
    server_stop: bool = False
    player_join: bool = False
    player_left: bool = False
    #: 玩家达成进度/挑战/目标
    advancements: bool = False
    #: 命名生物（宠物、命名牌生物）死亡
    named_entity_deaths: bool = False
    #: 玩家死亡（PvP / 怪物 / 环境）
    player_deaths: bool = False
    #: 覆盖内置生物中文名；键可用 class_xxx / minecraft:pig / pig
    entity_names: Dict[str, str] = field(default_factory=dict)


@dataclass
class GeoConfig:
    """玩家加入时的 IP 地域解析。"""

    #: 关闭后不解析 IP，也不向第三方接口发请求
    enabled: bool = False
    #: 必须包含 {ip}；默认 ip-api.com，中文返回
    api_url: str = 'http://ip-api.com/json/{ip}?lang=zh-CN&fields=status,message,country,regionName,city'
    timeout: float = 3.0
    #: 成功结果缓存秒数；0 表示不缓存
    cache_seconds: int = 86400


@dataclass
class AppConfig:
    qq: QQConfig = field(default_factory=QQConfig)
    bridge: BridgeConfig = field(default_factory=BridgeConfig)
    commands: CommandsConfig = field(default_factory=CommandsConfig)
    notify: NotifyConfig = field(default_factory=NotifyConfig)
    geo: GeoConfig = field(default_factory=GeoConfig)

    # ------------------------------------------------------------------ 构建

    @classmethod
    def from_dict(cls, data: Optional[Mapping[str, Any]]) -> 'AppConfig':
        """从 JSON 反序列化，未知字段与类型错误统一抛 :class:`ConfigError`。"""
        errors: List[str] = []
        config = _build(cls, data or {}, '配置', errors)
        if errors:
            raise ConfigError(errors)
        return config

    def to_dict(self) -> Dict[str, Any]:
        return dataclasses.asdict(self)

    # ------------------------------------------------------------------ 校验

    def validate(self) -> Tuple[List[str], List[str]]:
        """返回 ``(errors, warnings)``；errors 非空时不应启动机器人。"""
        errors: List[str] = []
        warnings: List[str] = []
        qq = self.qq
        bridge = self.bridge
        commands = self.commands

        if not qq.appid.strip():
            errors.append('qq.appid 不能为空：请在 QQ 开放平台获取 AppID')
        if not qq.secret.strip():
            errors.append('qq.secret 不能为空：请在 QQ 开放平台获取 AppSecret')
        if not qq.api_base.startswith(('http://', 'https://')):
            errors.append('qq.api_base 必须以 http:// 或 https:// 开头')
        if qq.reply_mode not in ('auto', 'passive', 'active'):
            errors.append('qq.reply_mode 只能是 auto / passive / active')
        if not 1 <= qq.passive_window_seconds <= 3600:
            errors.append('qq.passive_window_seconds 必须在 1~3600 之间（官方被动窗口为 3600 秒）')
        if not 1 <= qq.passive_max_replies <= 50:
            errors.append('qq.passive_max_replies 必须在 1~50 之间')
        elif qq.passive_max_replies > 5:
            warnings.append(
                'qq.passive_max_replies 超过 5：只有机器人为该群群主/管理员时，平台才允许同一 msg_id 回复 50 条'
            )
        if qq.active_daily_limit < 0:
            errors.append('qq.active_daily_limit 不能为负数')
        if qq.min_interval_seconds < 0:
            errors.append('qq.min_interval_seconds 不能为负数')
        if qq.max_queue_size < 1:
            errors.append('qq.max_queue_size 至少为 1')
        if qq.request_timeout <= 0:
            errors.append('qq.request_timeout 必须大于 0')
        if qq.reconnect_max_seconds < 1:
            errors.append('qq.reconnect_max_seconds 至少为 1')
        if qq.intents <= 0:
            errors.append('qq.intents 必须是正整数位掩码')
        if not qq.group_openids:
            warnings.append('qq.group_openids 为空：不会转发任何群消息，请填入群 openid')
        else:
            for group_id in qq.group_openids:
                if not isinstance(group_id, str) or not group_id.strip():
                    errors.append('qq.group_openids 中存在空值')

        if not bridge.mc_chat_template.strip():
            errors.append('bridge.mc_chat_template 不能为空')
        else:
            unknown = sorted(placeholders(bridge.mc_chat_template) - _ALLOWED_PLACEHOLDERS)
            if unknown:
                errors.append(
                    'bridge.mc_chat_template 含未知占位符：' + ', '.join(f'{{{name}}}' for name in unknown)
                )
            else:
                try:
                    render(bridge.mc_chat_template, _sample_fields())
                except TemplateError as exc:
                    errors.append(f'bridge.mc_chat_template 无法渲染：{exc}')
        if not bridge.qq_prefix.strip():
            errors.append('bridge.qq_prefix 不能为空')
        if not 1 <= bridge.max_qq_length <= 4000:
            errors.append('bridge.max_qq_length 必须在 1~4000 之间')
        if not 1 <= bridge.max_mc_length <= 256:
            errors.append('bridge.max_mc_length 必须在 1~256 之间')
        if not 0 <= bridge.merge_window_seconds <= 30:
            errors.append('bridge.merge_window_seconds 必须在 0~30 之间')
        for pattern in bridge.block_patterns:
            try:
                re.compile(pattern)
            except re.error as exc:
                errors.append(f'bridge.block_patterns 中的正则无效 {pattern!r}：{exc}')

        if not commands.prefix.strip():
            errors.append('commands.prefix 不能为空')
        if len(commands.prefix) > 3:
            warnings.append('commands.prefix 超过 3 个字符，群内输入会比较麻烦')
        for admin in commands.admins:
            if not admin.strip():
                errors.append('commands.admins 中存在空 openid')
        if commands.allow_mc_command and commands.admins and not any(
            group.strip() for group in qq.group_openids
        ):
            warnings.append('已允许 QQ 执行 MC 命令，但没有配置任何群，命令不会生效')
        if commands.server_executor not in ('auto', 'rcon', 'stdin'):
            errors.append('commands.server_executor 只能是 auto / rcon / stdin')
        if commands.allow_mcdr_command and not commands.admins and not commands.allow_group_admins:
            warnings.append('已允许 #mcdr，但没有配置 admins 且未开启 allow_group_admins，命令不会生效')

        geo = self.geo
        if geo.api_url and not geo.api_url.startswith(('http://', 'https://')):
            errors.append('geo.api_url 必须以 http:// 或 https:// 开头')
        if geo.enabled and '{ip}' not in geo.api_url:
            errors.append('geo.api_url 必须包含 {ip} 占位符')
        if geo.timeout <= 0:
            errors.append('geo.timeout 必须大于 0')
        if geo.cache_seconds < 0:
            errors.append('geo.cache_seconds 不能为负数')
        if geo.enabled and not self.notify.player_join:
            warnings.append('geo.enabled 已开启，但 notify.player_join=false，地域信息不会被使用')
        for key, value in self.notify.entity_names.items():
            if not key.strip() or not value.strip():
                errors.append('notify.entity_names 中的键和值都不能为空')

        return errors, warnings


# ---------------------------------------------------------------------- 内部实现


def _sample_fields() -> Dict[str, str]:
    return {
        'server': 'Survival',
        'player': 'Steve',
        'message': 'hello',
        'time': '12:00:00',
        'group': '123456',
        'member': 'ABCDEF',
    }


def _build(cls: Any, data: Any, path: str, errors: List[str]) -> Any:
    if data is None:
        return cls()
    if not isinstance(data, Mapping):
        errors.append(f'{path} 必须是对象，实际为 {type(data).__name__}')
        return cls()

    hints = get_type_hints(cls)
    known = {f.name for f in fields(cls)}
    for key in data:
        if key not in known:
            errors.append(f'未知配置项：{path}.{key}')

    defaults = cls()
    kwargs: Dict[str, Any] = {}
    for item in fields(cls):
        hint = hints[item.name]
        default = getattr(defaults, item.name)
        if item.name not in data:
            kwargs[item.name] = default
            continue
        raw = data[item.name]
        if raw is None:
            kwargs[item.name] = default
            continue
        try:
            if dataclasses.is_dataclass(hint):
                kwargs[item.name] = _build(hint, raw, f'{path}.{item.name}', errors)
            else:
                kwargs[item.name] = _convert(raw, hint, f'{path}.{item.name}')
        except (TypeError, ValueError) as exc:
            errors.append(str(exc))
            kwargs[item.name] = default
    return cls(**kwargs)


def _convert(raw: Any, hint: Any, path: str) -> Any:
    origin = get_origin(hint)
    if hint is bool:
        if isinstance(raw, bool):
            return raw
        raise TypeError(f'{path} 必须是布尔值 true/false')
    if hint is int:
        if isinstance(raw, bool) or not isinstance(raw, int):
            raise TypeError(f'{path} 必须是整数')
        return raw
    if hint is float:
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            raise TypeError(f'{path} 必须是数字')
        return float(raw)
    if hint is str:
        if not isinstance(raw, str):
            raise TypeError(f'{path} 必须是字符串')
        return raw
    if origin in (list, List):
        if not isinstance(raw, list):
            raise TypeError(f'{path} 必须是数组')
        (item_hint,) = get_args(hint) or (str,)
        return [_convert(item, item_hint, f'{path}[{index}]') for index, item in enumerate(raw)]
    if origin in (dict, Dict):
        if not isinstance(raw, dict):
            raise TypeError(f'{path} 必须是对象')
        key_hint, value_hint = get_args(hint) or (str, str)
        result = {}
        for key, value in raw.items():
            if key_hint is str and not isinstance(key, str):
                raise TypeError(f'{path} 的键必须是字符串')
            result[key] = _convert(value, value_hint, f'{path}.{key}')
        return result
    if isinstance(raw, hint):
        return raw
    raise TypeError(f'{path} 类型不支持：{hint!r}')


def apply_env_overrides(config: AppConfig, environ: Optional[Mapping[str, str]] = None) -> List[str]:
    """用环境变量覆盖敏感配置，返回生效项说明（不含具体密钥）。

    支持 ``MCQQBOT_APPID``、``MCQQBOT_SECRET``、``MCQQBOT_GROUPS``（逗号分隔）、
    ``MCQQBOT_API_BASE``。这样密钥可以只放在启动脚本里，不进入配置文件。
    """
    env = os.environ if environ is None else environ
    applied: List[str] = []
    appid = env.get('MCQQBOT_APPID')
    if appid:
        config.qq.appid = appid
        applied.append('MCQQBOT_APPID')
    secret = env.get('MCQQBOT_SECRET')
    if secret:
        config.qq.secret = secret
        applied.append('MCQQBOT_SECRET')
    groups = env.get('MCQQBOT_GROUPS')
    if groups:
        config.qq.group_openids = [part.strip() for part in groups.split(',') if part.strip()]
        applied.append('MCQQBOT_GROUPS')
    api_base = env.get('MCQQBOT_API_BASE')
    if api_base:
        config.qq.api_base = api_base.strip()
        applied.append('MCQQBOT_API_BASE')
    return applied
