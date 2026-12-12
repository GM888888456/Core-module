# -*- coding: utf-8 -*-
"""动态人格状态系统（2026-12-07）。

    from amo_core.psyche import PsycheEngine, PsycheState

人格 = 持续运行的状态机，不是每轮重建的 prompt。
- ``state``     状态长什么样（mood/drives/judgments/trust/commitments/self）
- ``couplings`` 模块怎么互相影响（记忆→情绪→判断→行动→经历→人格闭环）
- ``engine``    状态机怎么跑（absorb/tick/落盘/八项目标 API）
"""

from .couplings import (COUPLING, drive_pressure, evolve, judgment_to_action,
                        lesson_effect, memory_to_mood, mood_to_judgment,
                        outcome_to_experience, satisfy_drive)
from .engine import PsycheEngine
from .state import PsycheState

__all__ = [
    "PsycheEngine", "PsycheState", "COUPLING",
    "memory_to_mood", "mood_to_judgment", "lesson_effect", "drive_pressure",
    "judgment_to_action", "outcome_to_experience", "evolve", "satisfy_drive",
]