# -*- coding: utf-8 -*-
"""行为层（Behavior）2026-12-04。

    Opportunity（机会）→ OpportunityBus（机会池）→ BehaviorJudge（单点裁决）
        → Action（动作）→ State（回写状态）

旧模块（ritual / proactive / wander / scene opportunity）保留自己的计算器，
但不再拥有「直接执行」的权力：它们只产生机会。
"""

from __future__ import annotations

from .bus import OpportunityBus
from .judge import Decision, Scored, judge
from .memory import BehaviorMemory
from .opportunity import Opportunity

__all__ = ["Opportunity", "OpportunityBus", "BehaviorMemory", "Decision", "Scored", "judge"]
