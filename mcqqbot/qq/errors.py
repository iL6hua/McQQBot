"""QQ 机器人接口错误与诊断提示。"""

from __future__ import annotations

from typing import Any, Dict, Optional

__all__ = ['QQApiError', 'TOKEN_INVALID_CODES', 'DESCRIPTIONS']

#: 这些错误码表示 access_token 失效，刷新后重试一次即可
TOKEN_INVALID_CODES = frozenset({401, 11241, 11242, 11243, 11251})

#: 主动消息被拒绝（配额、群主未授权、机器人不在群内）
ACTIVE_FORBIDDEN_CODES = frozenset({40034100, 40034105, 40034101, 40054003})

#: 被动回复窗口过期或次数用尽
PASSIVE_EXPIRED_CODES = frozenset({304103, 40034005, 40034024, 304027, 40034128})

#: 内容被审核、长度超限、包含 URL
CONTENT_REJECTED_CODES = frozenset({40034006, 1100101, 1100103, 304025, 40054007, 40054018, 40054010, 50006})

#: 同一 msg_id + msg_seq 重复发送
DUPLICATE_MESSAGE_CODES = frozenset({40054005})

#: 消息已受理但进入人工审核（平台以 201/202 + error body 返回）
AUDIT_PENDING_CODES = frozenset({304023, 304024})

#: 机器人没有连上 gateway
GATEWAY_OFFLINE_CODES = frozenset({304018})

#: 频控
RATE_LIMITED_CODES = frozenset({429, 1100100, 1100308, 20028, 610012, 610013})

DESCRIPTIONS: Dict[int, str] = {
    100001: '获取 access_token 过于频繁',
    100007: 'AppID 无效或机器人状态异常',
    100016: 'AppID / AppSecret 不匹配',
    10004: 'AppID 对应的机器人不存在',
    11241: '请求缺少 access_token',
    11242: 'access_token 校验失败（可重试一次）',
    11243: 'access_token 校验未通过（token 填错或已过期）',
    11251: 'AppID 错误或 token 无法识别',
    11253: '应用未获得该接口权限',
    11265: '机器人已被封禁',
    304018: '机器人未连接到 gateway（检查是否重复启动）',
    304023: '主动消息已提交，等待人工审核',
    304024: '被动回复已提交，等待人工审核',
    304027: '被动回复消息已过期',
    304103: 'msg_id 已过期（被动窗口已关闭）',
    40034005: 'msg_id 已过期（被动窗口已关闭）',
    40034006: '消息内容违规，被平台拦截',
    40034024: 'msg_id 无效或越权',
    40034100: '主动消息发送超过频控限制',
    40034101: '机器人不是群成员，无法发送',
    40034105: '主动消息无权限（群主未开启主动推送）',
    40034128: '被动回复时间或次数超限（同一 msg_id 最多 5 条 / 60 分钟）',
    40054002: '机器人被禁言',
    40054003: '机器人不是群成员，无法发送',
    40054005: '消息被平台去重',
    40054007: '消息长度超限',
    40054010: '群消息不允许发送 URL',
    40054018: '消息过长或异常',
    304025: '消息被安全策略拦截',
    1100100: '安全打击：消息被限频',
    1100101: '内容涉及敏感词',
    1100103: '安全打击：消息被拦截',
    1100308: '触发频道内限频',
    20028: '子频道消息触发限频',
    429: '接口请求过于频繁（HTTP 429）',
    50006: '消息内容为空',
}


class QQApiError(Exception):
    """QQ OpenAPI 返回的业务错误。

    ``code`` 取响应体的 ``err_code`` / ``code``；HTTP 网关错误（401/429 等）
    则退化为 HTTP 状态码。
    """

    def __init__(
        self,
        message: str,
        *,
        code: Optional[int] = None,
        http_status: Optional[int] = None,
        endpoint: str = '',
        response: Optional[Dict[str, Any]] = None,
    ):
        self.message = message
        self.code = code
        self.http_status = http_status
        self.endpoint = endpoint
        self.response = response or {}
        super().__init__(self.__str__())

    def __str__(self) -> str:
        parts = []
        if self.code is not None:
            parts.append(f'code={self.code}')
        if self.http_status is not None:
            parts.append(f'http={self.http_status}')
        prefix = ' '.join(parts)
        location = f' @{self.endpoint}' if self.endpoint else ''
        return f'{self.message}（{prefix}{location}）' if prefix else f'{self.message}{location}'

    # -------------------------------------------------------------- 分类判断

    @property
    def is_token_invalid(self) -> bool:
        return self.code in TOKEN_INVALID_CODES or self.http_status == 401

    @property
    def is_active_forbidden(self) -> bool:
        return self.code in ACTIVE_FORBIDDEN_CODES

    @property
    def is_passive_expired(self) -> bool:
        return self.code in PASSIVE_EXPIRED_CODES

    @property
    def is_content_rejected(self) -> bool:
        return self.code in CONTENT_REJECTED_CODES

    @property
    def is_duplicate(self) -> bool:
        return self.code in DUPLICATE_MESSAGE_CODES

    @property
    def is_audit_pending(self) -> bool:
        return self.code in AUDIT_PENDING_CODES

    @property
    def is_rate_limited(self) -> bool:
        return self.code in RATE_LIMITED_CODES

    @property
    def is_gateway_offline(self) -> bool:
        return self.code in GATEWAY_OFFLINE_CODES

    def hint(self) -> str:
        """给日志用的人话诊断，没有对应提示时返回空串。"""
        if self.code is not None and self.code in DESCRIPTIONS:
            return DESCRIPTIONS[self.code]
        if self.http_status == 401:
            return '鉴权失败，请检查 AppID / AppSecret'
        return ''
