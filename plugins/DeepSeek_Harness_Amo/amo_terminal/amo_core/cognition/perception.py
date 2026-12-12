# -*- coding: utf-8 -*-
"""认知系统 · ① 感知输入（2026-12-07，蓝图 B1「01 认知」）。

Amo 的认知从「收到什么」开始，而不是从「模型回答什么」开始。
感知层把四类来源统一归一成同一种记录（PerceptionInput），后面的
注意力/理解/推理/元认知/修正都只认这种记录：

- ``dialogue``     对话（用户消息/她自己的消息/群消息）
- ``environment``  环境事件（场景/天气/时间变化/物理状态）
- ``schedule``     日程（日程变化/提醒/截止时间逼近）
- ``system``       系统通知（平台事件/作业结果/兜底归类）

硬规矩：

1. **来源必须留痕**：每条感知带 ``source``（谁/哪个通道送来的），
   后面判断的 source_refs 从这里长出来——没有来源的感知只能当线索。
2. **不认识的类型不丢**：未知 kind 归入 ``system`` 并打 ``normalized=False``
   标记，供上层决定是否采信（fail-open，不抛异常）。
3. **纯标准库、可注入时钟**：不联网、不调模型，宿主直接跑单测。
"""

from __future__ import annotations

import time
import uuid

KIND_DIALOGUE = "dialogue"
KIND_ENVIRONMENT = "environment"
KIND_SCHEDULE = "schedule"
KIND_SYSTEM = "system"

ALL_KINDS = (KIND_DIALOGUE, KIND_ENVIRONMENT, KIND_SCHEDULE, KIND_SYSTEM)

#: 宿主侧常见别名 → 规范 kind（state/event.py 的事件名也走这里归一）。
_KIND_ALIASES = {
    # 对话
    "user_message": KIND_DIALOGUE, "bot_message": KIND_DIALOGUE,
    "message": KIND_DIALOGUE, "chat": KIND_DIALOGUE, "group_message": KIND_DIALOGUE,
    "conversation_started": KIND_DIALOGUE, "conversation_ended": KIND_DIALOGUE,
    # 环境
    "environment": KIND_ENVIRONMENT, "scene": KIND_ENVIRONMENT,
    "time_changed": KIND_ENVIRONMENT, "weather_changed": KIND_ENVIRONMENT,
    "scene_changed": KIND_ENVIRONMENT, "activity_changed": KIND_ENVIRONMENT,
    "sleep_changed": KIND_ENVIRONMENT, "emotion_changed": KIND_ENVIRONMENT,
    "env": KIND_ENVIRONMENT,
    # 日程
    "schedule": KIND_SCHEDULE, "schedule_changed": KIND_SCHEDULE,
    "reminder": KIND_SCHEDULE, "due": KIND_SCHEDULE, "deadline": KIND_SCHEDULE,
    "commitment": KIND_SCHEDULE,
    # 系统
    "system": KIND_SYSTEM, "notification": KIND_SYSTEM, "notice": KIND_SYSTEM,
    "job_result": KIND_SYSTEM, "event": KIND_SYSTEM, "platform_event": KIND_SYSTEM,
}


def normalize_kind(kind) -> tuple:
    """kind → (规范 kind, 是否已知)。未知类型归 system 并标记 normalized=False。"""
    raw = str(kind or "").strip().lower()
    if raw in ALL_KINDS:
        return raw, True
    mapped = _KIND_ALIASES.get(raw)
    if mapped:
        return mapped, True
    return KIND_SYSTEM, False


def perceive(kind, *, source="", text="", payload=None, at=None, umo="") -> dict:
    """把一路输入归一成感知记录。

    返回 dict：id/kind/source/text/payload/at/umo/normalized。
    ``source`` 留空时退到 kind 本身（至少知道是哪类通道送来的）。
    """
    norm, known = normalize_kind(kind)
    at = float(at) if at else time.time()
    return {
        "id": uuid.uuid4().hex[:12],
        "kind": norm,
        "source": str(source or norm),
        "text": str(text or ""),
        "payload": dict(payload or {}),
        "at": at,
        "umo": str(umo or ""),
        "normalized": known,
    }


__all__ = [
    "KIND_DIALOGUE", "KIND_ENVIRONMENT", "KIND_SCHEDULE", "KIND_SYSTEM",
    "ALL_KINDS", "normalize_kind", "perceive",
]