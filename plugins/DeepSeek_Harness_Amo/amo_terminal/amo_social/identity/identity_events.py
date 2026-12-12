# -*- coding: utf-8 -*-
"""身份变化事件（进程内总线）。

为什么要有它：

- 身份一变，插件里至少三处缓存要失效：``_taunt_names_cache``、别名表缓存、
  受话解析缓存。以前各改各的，漏一处就会出现「改名了还按旧名字认人」。
- 事件是同步的，回调里只做清缓存，不做 IO；订阅方自己保证不抛异常。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Callable, Optional

logger = logging.getLogger("amo_social")

EVENT_IDENTITY_CHANGED = "identity_changed"


@dataclass(frozen=True)
class IdentityChanged:
    account_id: str
    old_nickname: str
    new_nickname: str
    source: str = ""
    identity_version: int = 1
    event_id: Optional[int] = None
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "account_id": self.account_id,
            "old_nickname": self.old_nickname,
            "new_nickname": self.new_nickname,
            "source": self.source,
            "identity_version": self.identity_version,
            "event_id": self.event_id,
            "reason": self.reason,
        }


class IdentityEventBus:
    """最小的同步订阅总线；不引入 asyncio，测试里也能直接用。"""

    def __init__(self):
        self._subs: dict[str, list[Callable]] = {}

    def subscribe(self, callback: Callable, kind: str = EVENT_IDENTITY_CHANGED) -> Callable:
        if callable(callback):
            self._subs.setdefault(str(kind), []).append(callback)
        return callback

    def unsubscribe(self, callback: Callable, kind: str = EVENT_IDENTITY_CHANGED) -> None:
        items = self._subs.get(str(kind)) or []
        self._subs[str(kind)] = [item for item in items if item is not callback]

    def emit(self, event, kind: str = EVENT_IDENTITY_CHANGED) -> int:
        handled = 0
        for callback in list(self._subs.get(str(kind)) or []):
            try:
                callback(event)
                handled += 1
            except Exception as exc:
                logger.warning("[social] 身份事件回调失败: %s", exc)
        return handled

    def clear(self) -> None:
        self._subs.clear()
