"""QQ 官方机器人 OpenAPI 的最小客户端（纯 ``requests`` 实现）。"""

from __future__ import annotations

from .api import DEFAULT_API_BASE, QQApi
from .errors import QQApiError
from .gateway import GatewayClient
from .models import Attachment, GroupMessage

__all__ = [
    'DEFAULT_API_BASE',
    'QQApi',
    'QQApiError',
    'GatewayClient',
    'Attachment',
    'GroupMessage',
]
