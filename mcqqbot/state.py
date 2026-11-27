"""主动消息配额的本地记账。

QQ 群机器人的主动消息有每日上限，且群主可以随时关闭主动推送。把「今天
已经主动发了几条」持久化到插件数据目录，重启后不会把配额算漏；被动回复
的窗口只在单次运行内有效，不需要持久化。
"""

from __future__ import annotations

import json
import logging
import os
import threading
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Optional

__all__ = ['GroupUsage', 'StateStore']


def _default_today() -> str:
    return datetime.now().strftime('%Y-%m-%d')


@dataclass
class GroupUsage:
    """单个群当天的主动消息使用情况。"""

    active_sent: int = 0
    blocked: bool = False
    block_reason: str = ''


class StateStore:
    """线程安全的每日配额存储，可选持久化到 JSON。"""

    def __init__(
        self,
        path: Optional[Path] = None,
        *,
        today: Callable[[], str] = _default_today,
        logger: Optional[logging.Logger] = None,
    ):
        self._path = Path(path) if path is not None else None
        self._today = today
        self._logger = logger or logging.getLogger('mcqqbot.state')
        self._lock = threading.RLock()
        self._date = self._today()
        self._groups: Dict[str, GroupUsage] = {}
        self._load()

    # ------------------------------------------------------------------ 查询

    def active_sent(self, group_openid: str) -> int:
        with self._lock:
            self._rollover()
            return self._groups.get(group_openid, GroupUsage()).active_sent

    def is_active_blocked(self, group_openid: str) -> bool:
        with self._lock:
            self._rollover()
            return self._groups.get(group_openid, GroupUsage()).blocked

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            self._rollover()
            return {
                'date': self._date,
                'groups': {group: asdict(usage) for group, usage in self._groups.items()},
            }

    # ------------------------------------------------------------------ 变更

    def take_active(self, group_openid: str, limit: int) -> bool:
        """占用一条主动消息配额；``limit <= 0`` 表示禁止主动消息。"""
        if limit <= 0:
            return False
        with self._lock:
            self._rollover()
            usage = self._groups.setdefault(group_openid, GroupUsage())
            if usage.blocked or usage.active_sent >= limit:
                return False
            usage.active_sent += 1
            self._save()
            return True

    def refund_active(self, group_openid: str) -> None:
        """发送失败时退回配额，避免网络抖动吃掉每日额度。"""
        with self._lock:
            usage = self._groups.get(group_openid)
            if usage is not None and usage.active_sent > 0:
                usage.active_sent -= 1
                self._save()

    def block_active(self, group_openid: str, reason: str) -> None:
        """群主未开启主动推送 / 配额耗尽时，当天不再尝试主动消息。"""
        with self._lock:
            self._rollover()
            usage = self._groups.setdefault(group_openid, GroupUsage())
            if usage.blocked:
                return
            usage.blocked = True
            usage.block_reason = reason
            self._save()
            self._logger.warning('群 %s 的主动消息已停用至次日：%s', group_openid, reason)

    # ------------------------------------------------------------------ 持久化

    def _rollover(self) -> None:
        current = self._today()
        if current != self._date:
            self._date = current
            self._groups = {}
            self._save()

    def _load(self) -> None:
        if self._path is None or not self._path.is_file():
            return
        try:
            data = json.loads(self._path.read_text(encoding='utf-8'))
        except (OSError, ValueError) as exc:
            self._logger.warning('读取状态文件失败，将重新统计：%s', exc)
            return
        if not isinstance(data, dict):
            return
        if data.get('date') != self._date:
            return
        groups = data.get('groups')
        if not isinstance(groups, dict):
            return
        for group, usage in groups.items():
            if not isinstance(group, str) or not isinstance(usage, dict):
                continue
            self._groups[group] = GroupUsage(
                active_sent=max(0, _as_int(usage.get('active_sent'))),
                blocked=bool(usage.get('blocked')),
                block_reason=str(usage.get('block_reason') or ''),
            )

    def _save(self) -> None:
        if self._path is None:
            return
        payload = {
            'date': self._date,
            'groups': {group: asdict(usage) for group, usage in self._groups.items()},
        }
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self._path.with_name(self._path.name + '.tmp')
            tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
            os.replace(tmp_path, self._path)
        except OSError as exc:
            self._logger.warning('写入状态文件失败：%s', exc)


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0
