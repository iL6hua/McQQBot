"""玩家 IP 的地域解析。

只对公网 IP 请求第三方接口；本机/局域网直接返回中文标签，避免无意义的
外部请求。解析在后台线程里调用，网络慢或接口故障都不会阻塞 MCDR。
"""

from __future__ import annotations

import ipaddress
import logging
import threading
import time
from typing import Any, Callable, Dict, Mapping, Optional, Tuple
from urllib.parse import quote

import requests

__all__ = ['GeoResolver', 'format_region']

_SUFFIXES = ('特别行政区', '自治区', '自治州', '地区', '省', '市')


class GeoResolver:
    def __init__(
        self,
        api_url: str,
        *,
        timeout: float = 3.0,
        cache_seconds: int = 86400,
        session: Optional[requests.Session] = None,
        clock: Callable[[], float] = time.time,
        logger: Optional[logging.Logger] = None,
    ):
        self.api_url = api_url
        self.timeout = timeout
        self.cache_seconds = cache_seconds
        self._session = session or requests.Session()
        self._clock = clock
        self.logger = logger or logging.getLogger('mcqqbot.geo')
        self._cache: Dict[str, Tuple[str, float]] = {}
        self._lock = threading.Lock()

    def close(self) -> None:
        try:
            self._session.close()
        except Exception:  # pragma: no cover
            pass

    def resolve(self, ip: str) -> str:
        """返回 ``中国广东东莞`` 这类地域；无法解析时返回 ``未知``。"""
        try:
            address = ipaddress.ip_address(str(ip).strip())
        except ValueError:
            return '未知'

        if address.is_loopback:
            return '本机'
        if not address.is_global:
            return '局域网'

        key = str(address)
        now = self._clock()
        with self._lock:
            cached = self._cache.get(key)
            if cached is not None and now < cached[1]:
                return cached[0]

        url = self.api_url.format(ip=quote(key, safe=''))
        try:
            response = self._session.get(
                url,
                timeout=self.timeout,
                headers={'User-Agent': 'McQQBot/0.1 (MCDReforged)'},
            )
            response.raise_for_status()
            data = response.json()
        except Exception as exc:  # 网络/JSON/HTTP 错误都不应影响加入流程
            self.logger.debug('IP 地域查询失败：%s', type(exc).__name__)
            return '未知'

        if not isinstance(data, Mapping):
            return '未知'
        if data.get('status') not in (None, 'success') or data.get('error'):
            return '未知'

        region = format_region(data)
        if region != '未知' and self.cache_seconds > 0:
            with self._lock:
                self._cache[key] = (region, now + self.cache_seconds)
        return region


def format_region(data: Mapping[str, Any]) -> str:
    """把不同接口的字段拼成简洁的中文地域名。

    兼容 ip-api.com（``country`` / ``regionName`` / ``city``）与
    ipapi.co（``country_name`` / ``region`` / ``city``）。
    """
    parts = []
    for key in ('country', 'country_name', 'regionName', 'region', 'city'):
        value = _clean(str(data.get(key) or ''))
        if value and value not in parts:
            parts.append(value)
    return ''.join(parts) or '未知'


def _clean(value: str) -> str:
    text = value.strip()
    if not text:
        return ''
    for suffix in _SUFFIXES:
        if text.endswith(suffix) and len(text) > len(suffix):
            return text[:-len(suffix)]
    return text
