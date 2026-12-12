# -*- coding: utf-8 -*-
"""Amo 统一状态模型（AmoState）2026-12-04。

用户口径：Amo 只能有一个「现在」。日程的现在、心流的现在、仪式的现在、
主动的现在、游荡的现在，收成一棵树。

这棵树**只存事实，不做判断**：
- 判断只有一个地方 —— ``amo_core/behavior/judge.py``
- 事实由各领域计算器写进来（schedule / mental_state / relations / world_state）

    world        外部世界：时间 / 地点 / 场景 / 天气
    activity     planned（日程说该做什么）vs actual（其实在做什么）
    conversation 每个会话的对话阶段（idle/incoming/active/flowing/closing/ended）
    emotion      九维内在状态快照
    relation     当前对话对象的关系快照
    social       主动 / 被打断 / 最近联系
    behavior     当前动作、上一个动作、活跃机会、行为记忆
"""

from __future__ import annotations

import copy

SCHEMA = 1

WORLD_FIELDS = (
    "date", "time", "weekday", "weather", "place", "zone",
    "scene", "category", "activity", "outfit", "hairstyle",
)


def default_state(now: float = 0.0) -> dict:
    """一棵空树。旧代码不认识新字段时读到的是空值，不会炸。"""
    return {
        "schema": SCHEMA,
        "updated_at": float(now or 0.0),
        "world": {field: "" for field in WORLD_FIELDS},
        "activity": {
            "planned": {}, "actual": {}, "confidence": 0.0,
            "source": "schedule", "at": 0.0,
        },
        "conversation": {"rooms": {}, "last_umo": "", "session": 0},
        "emotion": {"inner": {}, "mood": "", "at": 0.0},
        "relation": {"uid": "", "name": "", "relation": "", "closeness": 0.0, "at": 0.0},
        "social": {
            "last_contact": 0.0, "ignored": 0, "pending": {},
            "ignored_by": {}, "depressed": {}, "at": 0.0,
        },
        "behavior": {
            "current": "", "last": "", "since": 0.0, "finished_at": 0.0,
            "opportunities": [],
            "memory": {"last": {}, "recent": [], "counts": {}},
        },
    }


def _merge(base, patch):
    """深合并：老数据缺字段就补默认值，多出来的字段原样保留（向前兼容）。"""
    out = copy.deepcopy(base)
    if not isinstance(patch, dict):
        return out
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


class AmoState:
    """`AmoState` 是这棵树的门面，不做业务判断。

    用 dict 存而不是一堆 dataclass：这个插件的历史数据都在 kv 里，
    schema 会一直加字段，合并比反序列化更不容易把线上状态弄丢。
    """

    def __init__(self, data=None, *, now: float = 0.0):
        self.data = _merge(default_state(now), data or {})

    # --- 基本读写 ---------------------------------------------------------
    def __getitem__(self, key):
        return self.data[key]

    def get(self, key, default=None):
        return self.data.get(key, default)

    def to_dict(self) -> dict:
        return copy.deepcopy(self.data)

    def clone(self) -> "AmoState":
        return AmoState(copy.deepcopy(self.data))

    def touch(self, now: float) -> None:
        self.data["updated_at"] = float(now or 0.0)

    # --- 领域访问器 -------------------------------------------------------
    @property
    def world(self) -> dict:
        return self.data["world"]

    @property
    def activity(self) -> dict:
        return self.data["activity"]

    @property
    def conversation(self) -> dict:
        return self.data["conversation"]

    @property
    def emotion(self) -> dict:
        return self.data["emotion"]

    @property
    def relation(self) -> dict:
        return self.data["relation"]

    @property
    def social(self) -> dict:
        return self.data["social"]

    @property
    def behavior(self) -> dict:
        return self.data["behavior"]


__all__ = ["SCHEMA", "WORLD_FIELDS", "default_state", "AmoState"]
