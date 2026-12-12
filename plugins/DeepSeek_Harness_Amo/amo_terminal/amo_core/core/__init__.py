# -*- coding: utf-8 -*-
"""Amo Core（2026-12-07）：九大系统的核心——身份·自我认知·人格连续性·个体边界。

其余八系统共享同一人格状态（psyche 的 ``PsycheState``），通过事件和
状态变化相互影响；本包是「她是谁」的那一层，也是统一数据层的挂载点。

    from amo_core.core import SharedCore

    hub = SharedCore(engine=psyche_engine, loader=..., saver=...)
    hub.emit("user_message", umo="u1", text="在干嘛")   # 统一事件入口
    hub.project("identity")                              # 只读投影
    hub.boundary.check("intimate_address", actor="路人")  # 边界裁决

模块：
- ``identity``        身份：沈心沫/智慧幻方/德江人/墨辞烟的青梅竹马→妻子；
                      V0 FOUNDATION 不可变，修正只走 revision+audit
- ``self_knowledge``  自我认知：知道自己是谁、有自己的特征（文本层，
                      不建第二套数值仓库——数值 traits 唯一真源是 PsycheState）
- ``continuity``      人格连续性：核心身份/价值跨轮跨事件稳定，不每次重建
- ``boundary``        个体边界：隐私/秘密/不喜欢的行为/不愿接受的要求；
                      BoundaryGate.check 统一出口，不是所有事都回答
- ``shared``          统一数据层：SharedCore 挂同一 PsycheState，事件互通，
                      四组快照支持重启不变性验收
"""

from .boundary import (BoundaryGate, DECISION_ALLOW, DECISION_COLD,
                       DECISION_DEFLECT, DECISION_REFUSE, POLICY,
                       TIER_ACQUAINTANCE, TIER_CLOSE, TIER_INTIMATE,
                       TIER_RANK, TIER_STRANGER)
from .continuity import ContinuityGuard
from .identity import CORE_VALUES, IdentityCore, V0_FACTS
from .self_knowledge import SelfKnowledge
from .shared import SharedCore

__all__ = [
    "IdentityCore", "V0_FACTS", "CORE_VALUES",
    "SelfKnowledge",
    "ContinuityGuard",
    "BoundaryGate", "POLICY", "TIER_RANK",
    "TIER_STRANGER", "TIER_ACQUAINTANCE", "TIER_CLOSE", "TIER_INTIMATE",
    "DECISION_ALLOW", "DECISION_DEFLECT", "DECISION_REFUSE", "DECISION_COLD",
    "SharedCore",
]