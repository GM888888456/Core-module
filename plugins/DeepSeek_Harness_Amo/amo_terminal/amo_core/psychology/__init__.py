# -*- coding: utf-8 -*-
"""03 心理 · 统一门面（2026-12-07，蓝图 B1 系统 03）。

    from amo_core.psychology import PsychologyFacade

把分散的心理状态收成一个入口：

- 情绪/压力/安全感/信任/精力 → AMSM（``mental_state.py``，inner 九维唯一真源）
- 心境/动机/关系信任       → psyche（``psyche/``，动态人格状态机）
- 欲望/自尊/好奇心          → 门面派生投影（不是第二套数值仓库，读时现算）

**状态影响反应**：``react()``/``apply()`` 先读当前内部状态（心情/压力/
安全感/信任），再按状态增益调制事件评价——同一外部事件在不同内部状态
下产生不同反应（蓝图 03 验收口径）。详见 ``facade.py``。
"""

from .facade import (DIMENSIONS, PSYCH_EVENTS_KEY, PsychologyFacade,
                     anger_sources, derive_curiosity, derive_desire,
                     derive_self_worth, modulation, predict_emotion,
                     scale_appraisal)

__all__ = [
    "PsychologyFacade", "DIMENSIONS", "PSYCH_EVENTS_KEY",
    "modulation", "scale_appraisal", "anger_sources", "predict_emotion",
    "derive_desire", "derive_self_worth", "derive_curiosity",
]