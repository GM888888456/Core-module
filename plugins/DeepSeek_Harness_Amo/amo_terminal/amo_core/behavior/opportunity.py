# -*- coding: utf-8 -*-
"""机会（Opportunity）2026-12-04。

机会不是动作：``GoodnightOpportunity`` 只说明「现在是个说晚安的时机」，
真正发不发由 BehaviorJudge 决定，发成功了才回写状态。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from . import priority


@dataclass
class Opportunity:
    kind: str
    score: float = 0.6                 # 提供方自己的意愿 0~1
    source: str = ""                   # ritual / proactive / opportunity / wander / reply
    reason: str = ""
    umo: str = ""
    uid: str = ""
    payload: dict = field(default_factory=dict)
    created_at: float = 0.0
    expires_at: float = 0.0
    tier: int = 0
    key: str = ""

    def __post_init__(self):
        self.kind = str(self.kind or "")
        self.source = str(self.source or "")
        self.umo = str(self.umo or "")
        self.uid = str(self.uid or "")
        try:
            self.score = max(0.0, min(1.0, float(self.score)))
        except (TypeError, ValueError):
            self.score = 0.6
        if not self.tier:
            self.tier = priority.tier_of(self.kind)
        if not self.created_at:
            self.created_at = time.time()
        if not self.key:
            self.key = "%s|%s" % (self.kind, self.umo or self.uid or "-")
        if not self.payload:
            self.payload = {}

    def expired(self, now) -> bool:
        if not self.expires_at:
            return False
        try:
            return float(now) >= float(self.expires_at)
        except (TypeError, ValueError):
            return False

    def to_dict(self) -> dict:
        return {
            "kind": self.kind, "tier": self.tier, "score": round(self.score, 3),
            "source": self.source, "reason": self.reason, "umo": self.umo,
            "uid": self.uid, "created_at": round(self.created_at, 3),
            "expires_at": round(self.expires_at, 3) if self.expires_at else 0.0,
            "payload": dict(self.payload or {}),
        }


__all__ = ["Opportunity"]
