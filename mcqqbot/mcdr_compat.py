"""MCDR 处理器兼容层。

Minecraft 26.3+ 在服务端日志里给系统消息加上 ``System chat: `` 前缀。
Styled Chat 等模组会通过系统消息输出格式化后的玩家聊天，而 MCDR 2.16.3 的
``vanilla_handler`` 只识别 ``<name> message``，不会触发 ``on_user_info``；
注册这个处理器后，MCDR 就能按原本的方式派发玩家聊天并执行 ``!!`` 命令。
"""

from __future__ import annotations

import re
from typing import List

from mcdreforged.handler.impl.vanilla_handler import VanillaHandler

__all__ = ['SystemChatVanillaHandler']


class SystemChatVanillaHandler(VanillaHandler):
    """兼容 MC 26.3+ ``System chat: <player> message`` 的原版处理器。"""

    @classmethod
    def get_player_message_parsing_formatter(cls) -> List[re.Pattern]:
        return [
            re.compile(r'(?:System chat: )?(?:\[Not Secure\] )?<(?P<name>[^>]+)> (?P<message>.*)')
        ]
