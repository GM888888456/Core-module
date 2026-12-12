# -*- coding: utf-8 -*-
"""机会池（OpportunityBus）2026-12-04。

同一刻可能同时有：回答他 / 晚安 / 主动聊天 / 安慰 / 游荡 / 拍照 / 吃饭 / 休息。
它们全部进池子，统一排序，只有一个能赢。
"""

from __future__ import annotations

import time

from .opportunity import Opportunity


class OpportunityBus:
    def __init__(self, *, clock=None, ttl: float = 900.0, max_items: int = 32):
        self._clock = clock or time.time
        self.ttl = max(30.0, float(ttl or 900.0))
        self.max_items = max(4, int(max_items or 32))
        self.items: list[Opportunity] = []
        self.history: list[dict] = []

    def raise_(self, opp: Opportunity) -> Opportunity:
        if not isinstance(opp, Opportunity):
            return opp
        now = float(self._clock())
        # 同一个 key 只留一条：新的覆盖旧的（分数高/时间新）
        kept = []
        for item in self.items:
            if item.key == opp.key:
                if item.score < opp.score:
                    continue
                return item
            kept.append(item)
        kept.append(opp)
        kept = [item for item in kept if not item.expired(now)]
        if len(kept) > self.max_items:
            kept.sort(key=lambda item: (item.tier, -item.score))
            kept = kept[:self.max_items]
        self.items = kept
        return opp

    def extend(self, items) -> None:
        for item in items or ():
            self.raise_(item)

    def active(self, now=None) -> list[Opportunity]:
        now = float(now if now is not None else self._clock())
        self.items = [item for item in self.items if not item.expired(now)]
        # 默认 TTL：进池太久的不要（机会有时效）
        self.items = [item for item in self.items
                      if not item.created_at or now - item.created_at <= self.ttl]
        return list(self.items)

    def clear(self) -> None:
        self.items = []

    def note_decision(self, decision) -> None:
        try:
            payload = decision.to_dict() if hasattr(decision, "to_dict") else dict(decision)
        except Exception:
            return
        self.history.append(payload)
        if len(self.history) > 40:
            del self.history[:-40]

    def snapshot(self, limit: int = 8) -> list[dict]:
        return [item.to_dict() for item in self.active()[:max(1, int(limit or 8))]]


__all__ = ["OpportunityBus"]
