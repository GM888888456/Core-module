# -*- coding: utf-8 -*-
"""Amo 统一状态架构（Amo Unified State）2026-12-04。

    World State → AmoState → Opportunity → BehaviorJudge → Action → State

对外只暴露这几样：``AmoState`` / ``Event`` / ``EventBus`` / ``StateEngine`` /
``StateStore``，以及 ``transition`` 里的阶段常量。
"""

from __future__ import annotations

from .engine import StateEngine
from .event import Event, EventBus
from .model import AmoState, default_state
from .store import StateStore
from . import transition

__all__ = ["AmoState", "default_state", "Event", "EventBus", "StateEngine",
           "StateStore", "transition"]
