"""QQ 官方机器人 OpenAPI 客户端。

只实现本项目用到的四个接口：获取 access_token、校验机器人身份、
获取 WebSocket 网关地址、发送群文本消息。协议细节见
https://bot.q.qq.com/wiki/develop/api-v2/ 。
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Dict, Mapping, Optional
from urllib.parse import quote

import requests

from .errors import QQApiError

__all__ = ['DEFAULT_API_BASE', 'QQApi']

DEFAULT_API_BASE = 'https://api.bot.qq.com'
TOKEN_PATH = '/app/getAppAccessToken'
TOKEN_REFRESH_MARGIN = 60.0  # 官方建议过期前 60 秒刷新
MIN_TOKEN_LIFETIME = 120.0


class QQApi:
    """线程安全的同步客户端，供后台发送线程与网关线程共用。"""

    def __init__(
        self,
        appid: str,
        secret: str,
        *,
        api_base: str = DEFAULT_API_BASE,
        timeout: float = 15.0,
        proxy: str = '',
        session: Optional[requests.Session] = None,
        clock: Callable[[], float] = time.time,
        logger: Optional[logging.Logger] = None,
    ):
        self.appid = (appid or '').strip()
        self.secret = (secret or '').strip()
        self.api_base = (api_base or DEFAULT_API_BASE).rstrip('/')
        self.timeout = timeout
        self.proxy = (proxy or '').strip()
        self.logger = logger or logging.getLogger('mcqqbot.qq')
        self._session = session or requests.Session()
        self._clock = clock
        self._token = ''
        self._token_expire_at = 0.0
        self._token_lock = threading.Lock()

    # ------------------------------------------------------------------ 基础

    def close(self) -> None:
        try:
            self._session.close()
        except Exception:  # pragma: no cover - 关闭失败无影响
            pass

    def _url(self, path: str) -> str:
        return self.api_base + (path if path.startswith('/') else '/' + path)

    def _proxies(self) -> Optional[Dict[str, str]]:
        if not self.proxy:
            return None
        return {'http': self.proxy, 'https': self.proxy}

    def _decode(self, response: Any) -> Dict[str, Any]:
        try:
            data = response.json()
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    # ------------------------------------------------------------ access_token

    def invalidate_token(self) -> None:
        with self._token_lock:
            self._token = ''
            self._token_expire_at = 0.0

    def get_access_token(self, force: bool = False) -> str:
        """获取并缓存 access_token；``expires_in`` 兼容字符串与数字。"""
        with self._token_lock:
            now = self._clock()
            if not force and self._token and now < self._token_expire_at:
                return self._token
            payload = {'appId': self.appid, 'clientSecret': self.secret}
            try:
                response = self._session.post(
                    self._url(TOKEN_PATH),
                    json=payload,
                    timeout=self.timeout,
                    proxies=self._proxies(),
                )
            except requests.RequestException as exc:
                raise QQApiError(f'获取 access_token 网络错误：{_brief_error(exc)}', endpoint=TOKEN_PATH) from exc

            data = self._decode(response)
            code = data.get('code')
            token = data.get('access_token')
            if not token or code not in (None, 0, '0'):
                raise QQApiError(
                    str(data.get('message') or '获取 access_token 失败'),
                    code=_as_int(code),
                    http_status=response.status_code,
                    endpoint=TOKEN_PATH,
                    response=data,
                )

            try:
                expires_in = int(data.get('expires_in') or 7200)
            except (TypeError, ValueError):
                expires_in = 7200
            lifetime = max(MIN_TOKEN_LIFETIME, expires_in - TOKEN_REFRESH_MARGIN)
            self._token = str(token)
            self._token_expire_at = now + lifetime
            self.logger.debug('access_token 已刷新，有效期 %s 秒', expires_in)
            return self._token

    # ---------------------------------------------------------------- OpenAPI

    def request(
        self,
        method: str,
        path: str,
        *,
        json_body: Optional[Mapping[str, Any]] = None,
        params: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, Any]:
        """调用 OpenAPI。

        普通接口成功时返回业务数据；失败抛 :class:`QQApiError`。token 失效时
        刷新并重试一次（消息接口可能因此重复，被动回复由 msg_seq 去重兜底）。
        """
        last_error: Optional[QQApiError] = None
        for attempt in (0, 1):
            token = self.get_access_token(force=attempt > 0)
            headers = {
                'Authorization': f'QQBot {token}',
                'Accept': 'application/json',
                'User-Agent': 'McQQBot/0.1 (MCDReforged)',
            }
            if json_body is not None:
                headers['Content-Type'] = 'application/json; charset=utf-8'
            try:
                response = self._session.request(
                    method,
                    self._url(path),
                    json=json_body,
                    params=params,
                    headers=headers,
                    timeout=self.timeout,
                    proxies=self._proxies(),
                )
            except requests.RequestException as exc:
                raise QQApiError(f'请求 {path} 网络错误：{_brief_error(exc)}', endpoint=path) from exc

            data = self._decode(response)
            code = _extract_error_code(data, response.status_code)
            if code is not None:
                error = QQApiError(
                    str(data.get('message') or data.get('msg') or f'HTTP {response.status_code}'),
                    code=code,
                    http_status=response.status_code,
                    endpoint=path,
                    response=data,
                )
                if attempt == 0 and error.is_token_invalid:
                    self.logger.warning('access_token 失效（%s），刷新后重试', error.code)
                    self.invalidate_token()
                    last_error = error
                    continue
                raise error
            return data

        raise last_error or QQApiError('请求失败', endpoint=path)

    def get_me(self) -> Dict[str, Any]:
        """校验凭据并返回机器人自身信息。"""
        return self.request('GET', '/users/@me')

    def get_gateway(self) -> str:
        data = self.request('GET', '/gateway')
        url = str(data.get('url') or '').strip()
        if not url.startswith(('ws://', 'wss://')):
            raise QQApiError('网关地址无效：' + repr(url), endpoint='/gateway', response=data)
        return url

    def send_group_message(
        self,
        group_openid: str,
        content: str,
        *,
        msg_id: Optional[str] = None,
        msg_seq: Optional[int] = None,
    ) -> Dict[str, Any]:
        """向群发送纯文本消息。

        带 ``msg_id`` 为被动回复（60 分钟内、同一 msg_id 最多 5 条，群主/管理员
        身份为 50 条）；不带则为主动消息，受平台频控与群主授权限制。
        """
        if not content:
            raise ValueError('发送内容不能为空')
        body: Dict[str, Any] = {'content': content, 'msg_type': 0}
        if msg_id:
            body['msg_id'] = msg_id
            body['msg_seq'] = int(msg_seq or 1)
        path = f'/v2/groups/{quote(group_openid, safe="")}/messages'
        return self.request('POST', path, json_body=body)


def _as_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _brief_error(exc: BaseException, limit: int = 200) -> str:
    """requests 的异常字符串很长（含 URL、连接对象地址），日志里截断即可。"""
    text = ' '.join(str(exc).split())
    return text if len(text) <= limit else text[:limit] + '…'


def _extract_error_code(data: Mapping[str, Any], http_status: int) -> Optional[int]:
    """普通接口用 ``err_code``，个别接口用 ``code``；成功时 code 为 0。"""
    raw = data.get('err_code')
    if raw is None and 'access_token' not in data:
        raw = data.get('code')
    code = _as_int(raw)
    if code:
        return code
    if http_status >= 400:
        return http_status
    return None
