# -*- coding: utf-8 -*-
"""给面板 / 日志 / 提示词的只读快照（不含原始长文本）。"""

from __future__ import annotations

import time

from . import transition
from .domains import activity as activity_domain
from .domains import conversation as conversation_domain


def snapshot(state, *, umo="", now=None, bus=None) -> dict:
    now = float(now or time.time())
    conv = state.conversation
    target = str(umo or conv.get("last_umo") or "")
    info = conversation_domain.live(conv, target, now) if target else {
        "status": transition.IDLE, "age": 1e9, "live": False, "umo": "",
    }
    busy = conversation_domain.busy(conv, now)
    return {
        "updated_at": round(float(state.get("updated_at") or 0.0), 3),
        "world": dict(state.world),
        "activity": {
            "expected": (state.activity.get("expected") or {}).get("label", ""),
            "expected_confidence": round(float(
                (state.activity.get("expected") or {}).get("confidence") or 0.0), 3),
            "planned": (state.activity.get("planned") or {}).get("activity", ""),
            "actual": activity_domain.actual_label(state.activity),
            "divergence": state.activity.get("divergence") or {},
            "source": state.activity.get("source") or "",
            "confidence": round(float(state.activity.get("confidence") or 0.0), 3),
        },
        "conversation": {
            "umo": target,
            "status": info.get("status"),
            "label": transition.label(info.get("status") or ""),
            "age": int(max(0, min(1e9, float(info.get("age") or 0)))) if info.get("age", 1e9) < 1e8 else -1,
            "busy": bool(busy.get("live")),
            "busy_umo": busy.get("umo") or "",
            "turns": int((conversation_domain.room(conv, target).get("user_turns") or 0)) if target else 0,
        },
        "emotion": {
            "mood": state.emotion.get("mood") or "",
            "inner": dict(state.emotion.get("inner") or {}),
        },
        "relation": dict(state.relation),
        "social": {
            "pending": len((state.social.get("pending") or {})),
            "last_contact": round(float(state.social.get("last_contact") or 0.0), 3),
        },
        "behavior": {
            "current": state.behavior.get("current") or "",
            "last": state.behavior.get("last") or "",
            "since": round(float(state.behavior.get("since") or 0.0), 3),
            "opportunities": list(state.behavior.get("opportunities") or [])[:8],
        },
        "events": bus.snapshot(8) if bus is not None else [],
    }


def prompt_line(state, umo="", now=None) -> str:
    """提示词里最多加一句「对话进行中」；没在聊就不占 token。"""
    conv = state.conversation
    target = str(umo or conv.get("last_umo") or "")
    if not target:
        return ""
    line = conversation_domain.line(conv, target, float(now or time.time()))
    return ("对话：%s。" % line) if line else ""


__all__ = ["snapshot", "prompt_line"]
