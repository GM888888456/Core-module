# -*- coding: utf-8 -*-
"""认知系统（2026-12-07，蓝图 B1「01 认知」落地）。

    from amo_core.cognition import CognitionEngine

Amo 不只是调模型答问—— cognition 包是她自己的认知过程：

- ``perception``    ① 感知输入：对话/环境事件/日程/系统通知归一
- ``attention``     ② 注意力分配：硬信号打分，focus/background/ignore
- ``understanding`` ③ 信息理解：人物/意图/事件/因果（规则层，不调模型）
- ``reasoning``     ④ 推理：分析/比较/预测/判断草稿
- ``metacognition`` ⑤ 元认知：每个判断带来源/可信度/不确定性；
                     没证据=UNKNOWN（说「记不清」），推测永不自动升事实；
                     出口检查委托 fact_guard（经历闸+一般判断断言检测）
- ``correction``    ⑥ 认知修正：新证据 → CONFIRMED / REVISED（留痕）
- ``engine``        总装：process 管线 + JudgmentFormed/CognitionCorrected
                    事件 + psyche/fact_guard 接线 + JSON 落盘
"""

from . import (abstraction, association, attention, bias_model, correction,
               creativity, decision, learning, metacognition, perception,
               reasoning, uncertainty, understanding, working_memory)
from .engine import (EVENT_BIAS_FLAGGED, EVENT_COGNITION_CORRECTED,
                     EVENT_JUDGMENT_FORMED, CognitionEngine, MindEngine)

__all__ = [
    "CognitionEngine", "MindEngine",
    "perception", "attention", "understanding", "reasoning",
    "metacognition", "correction",
    # Mind Engine 十二子能力 + 偏差模型（2026-12-07 扩展）
    "working_memory", "association", "abstraction", "learning",
    "creativity", "decision", "uncertainty", "bias_model",
    "EVENT_JUDGMENT_FORMED", "EVENT_COGNITION_CORRECTED", "EVENT_BIAS_FLAGGED",
]