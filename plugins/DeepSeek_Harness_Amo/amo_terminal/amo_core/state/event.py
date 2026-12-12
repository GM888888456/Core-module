# -*- coding: utf-8 -*-
"""统一事件（Event Bus）2026-12-04。

旧结构是「时间到 → ScheduleEngine → 直接干事情」。
新结构是「时间到 → 产生 TIME_ENTERED_NIGHT 事件 → 状态变化 → 机会 → 裁决」。

事件只描述**发生了什么**，不描述**要做什么**：
    USER_SAID_GOODNIGHT  是事件
    SEND_GOODBYE         不是事件，是裁决之后才可能发生的动作
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable, Iterable, Mapping

# --- 对话 -------------------------------------------------------------
USER_MESSAGE = "USER_MESSAGE"
BOT_MESSAGE = "BOT_MESSAGE"
CONVERSATION_STARTED = "CONVERSATION_STARTED"
CONVERSATION_ACTIVE = "CONVERSATION_ACTIVE"
CONVERSATION_FLOWING = "CONVERSATION_FLOWING"
CONVERSATION_CLOSING = "CONVERSATION_CLOSING"
CONVERSATION_ENDED = "CONVERSATION_ENDED"

# --- 世界 / 日程 ------------------------------------------------------
TIME_CHANGED = "TIME_CHANGED"
SCHEDULE_CHANGED = "SCHEDULE_CHANGED"
SCENE_CHANGED = "SCENE_CHANGED"
ACTIVITY_CHANGED = "ACTIVITY_CHANGED"
WEATHER_CHANGED = "WEATHER_CHANGED"

# --- 内心 / 关系 ------------------------------------------------------
EMOTION_CHANGED = "EMOTION_CHANGED"
RELATION_CHANGED = "RELATION_CHANGED"
SLEEP_CHANGED = "SLEEP_CHANGED"

# --- 机会与行为 -------------------------------------------------------
PROACTIVE_REQUESTED = "PROACTIVE_REQUESTED"
RITUAL_WINDOW_ENTERED = "RITUAL_WINDOW_ENTERED"
WANDER_OPPORTUNITY = "WANDER_OPPORTUNITY"
PHOTO_OPPORTUNITY = "PHOTO_OPPORTUNITY"
SOCIAL_OPPORTUNITY = "SOCIAL_OPPORTUNITY"
OPPORTUNITY_RAISED = "OPPORTUNITY_RAISED"
OPPORTUNITY_DECIDED = "OPPORTUNITY_DECIDED"
ACTION_STARTED = "ACTION_STARTED"
ACTION_COMPLETED = "ACTION_COMPLETED"
ACTION_CANCELLED = "ACTION_CANCELLED"
ACTION_FAILED = "ACTION_FAILED"

ALL_KINDS = (
    USER_MESSAGE, BOT_MESSAGE,
    CONVERSATION_STARTED, CONVERSATION_ACTIVE, CONVERSATION_FLOWING,
    CONVERSATION_CLOSING, CONVERSATION_ENDED,
    TIME_CHANGED, SCHEDULE_CHANGED, SCENE_CHANGED, ACTIVITY_CHANGED, WEATHER_CHANGED,
    EMOTION_CHANGED, RELATION_CHANGED, SLEEP_CHANGED,
    PROACTIVE_REQUESTED, RITUAL_WINDOW_ENTERED, WANDER_OPPORTUNITY,
    PHOTO_OPPORTUNITY, SOCIAL_OPPORTUNITY, OPPORTUNITY_RAISED, OPPORTUNITY_DECIDED,
    ACTION_STARTED, ACTION_COMPLETED, ACTION_CANCELLED, ACTION_FAILED,
)


@dataclass(frozen=True)
class Event:
    kind: str
    at: float = 0.0
    source: str = ""
    payload: Mapping = field(default_factory=dict)

    def __post_init__(self):
        if not self.at:
            object.__setattr__(self, "at", time.time())

    def get(self, key, default=None):
        try:
            return self.payload.get(key, default)
        except Exception:
            return default


Handler = Callable[[Event, object], "Iterable[Event] | None"]


class EventBus:
    """同步事件总线：emit 立即把派生事件也跑完（有上限，防打转）。

    处理器签名 ``handler(event, state) -> 可选的派生事件列表``。
    任何处理器抛异常都只记录，不影响其它处理器——线上一条坏规则
    不该让整条消息处理链断掉。
    """

    def __init__(self, *, clock=None, max_depth: int = 64, on_error=None):
        self._handlers: dict[str, list[Handler]] = {}
        self._clock = clock or time.time
        self._max_depth = max(1, int(max_depth or 64))
        self.on_error = on_error
        self.recent: list[Event] = []

    def subscribe(self, kind: str, handler: Handler) -> None:
        self._handlers.setdefault(str(kind or "*"), []).append(handler)

    def unsubscribe(self, kind: str, handler: Handler) -> None:
        bucket = self._handlers.get(str(kind or "*")) or []
        if handler in bucket:
            bucket.remove(handler)

    def _run(self, event: Event, state) -> list[Event]:
        produced: list[Event] = []
        for kind in (event.kind, "*"):
            for handler in list(self._handlers.get(kind) or ()):
                try:
                    result = handler(event, state)
                except Exception as exc:  # 一条坏规则不拖垮整条链
                    if self.on_error:
                        try:
                            self.on_error(event, exc)
                        except Exception:
                            pass
                    continue
                if not result:
                    continue
                if isinstance(result, Event):
                    produced.append(result)
                else:
                    produced.extend(item for item in result if isinstance(item, Event))
        return produced

    def emit(self, event: Event, state) -> list[Event]:
        """跑完 event 及其派生事件，返回实际处理过的事件（按顺序）。"""
        queue = [event]
        seen: list[Event] = []
        depth = 0
        while queue and depth < self._max_depth * max(1, len(queue)):
            current = queue.pop(0)
            seen.append(current)
            self.recent.append(current)
            if len(self.recent) > 200:
                del self.recent[:100]
            queue.extend(self._run(current, state))
            depth += 1
        return seen

    def snapshot(self, limit: int = 12) -> list[dict]:
        return [
            {"kind": e.kind, "at": round(float(e.at or 0.0), 3), "source": e.source}
            for e in self.recent[-max(1, int(limit or 12)):]
        ]


__all__ = ["Event", "EventBus", "ALL_KINDS"] + list(ALL_KINDS)
