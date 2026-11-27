"""消息模板渲染。

模板里的占位符由配置决定，例如 ``[{server}] <{player}> {message}``。
玩家或群成员输入里可能出现 ``{`` ``}``，因此这里不做二次格式化，
只替换已知占位符；未知占位符会抛出 :class:`TemplateError`，由调用方
记录一次告警并回退到默认模板，而不是把异常抛给游戏线程。
"""

from __future__ import annotations

import string
from typing import Any, Dict, FrozenSet

__all__ = ['TemplateError', 'render', 'placeholders']


class TemplateError(ValueError):
    """模板语法错误或缺少占位符值。"""


def placeholders(template: str) -> FrozenSet[str]:
    """返回模板中出现的占位符名集合，用于配置加载时校验。"""
    names = set()
    try:
        parsed = string.Formatter().parse(template)
        for _, field_name, _, _ in parsed:
            if field_name:
                names.add(field_name.split('.')[0].split('[')[0])
    except ValueError:
        return frozenset()
    return frozenset(names)


def render(template: str, fields: Dict[str, Any]) -> str:
    """用 ``fields`` 渲染模板。

    只做一次替换：字段值里出现的 ``{}`` 不会被再次解析。
    """
    try:
        return template.format_map(_StrictDict(fields))
    except KeyError as exc:
        raise TemplateError(f'模板缺少占位符 {{{exc.args[0]}}}：{template!r}') from exc
    except (IndexError, ValueError) as exc:
        raise TemplateError(f'模板语法错误：{template!r}（{exc}）') from exc


class _StrictDict(dict):
    def __missing__(self, key: str) -> Any:
        raise KeyError(key)
