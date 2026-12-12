# -*- coding: utf-8 -*-
"""自主生命循环包（系统 09）2026-12-07。

    环境感知 → 内部更新 → 注意力/需求 → 目标生成 → 计划决策
      → 行动 → 结果观察 → 反思/人格更新 → 下一轮

组成：
- ``permissions``  ActionPermissionGate 三级矩阵（自主性≠无限权限）；
- ``scheduler``    轻量调度器（时间/事件/状态；只有需要理解/推理/规划/
                   反思时才调模型，纯规则轮次 0 模型调用）；
- ``cycle``        生命循环编排器（IDLE→…→REFLECTING→IDLE，三模式：
                   实时/自主/深度反思，实时优先）；
- ``reflection``   深度反思管线（重放→教训→目标调整→人格输入提案）；
- ``client``       数据平台薄客户端（goals/commitments/tasks/cycles/
                   reflections，fail-open）；
- ``wiring``       attach(plugin) / autonomous_tick(plugin) 接线入口。

目标层（goals 表/状态机/机会生成）在 ``amo_core.behavior.goals``，
行为十步闭环在 ``amo_core.behavior.closed_loop``——本包消费它们。
"""

from __future__ import annotations

from .cycle import (
    MODES,
    MODE_AUTONOMOUS,
    MODE_REALTIME,
    MODE_REFLECTION,
    PHASES,
    LifeCycle,
    LifeCycleOrchestrator,
)
from .permissions import (
    ActionPermissionGate,
    AUTONOMOUS_ACTIONS,
    AUTHORIZED_ACTIONS,
    FORBIDDEN_ACTIONS,
    GateDecision,
)
from .reflection import ReflectionPipeline
from .scheduler import (
    LightweightScheduler,
    ModelBudget,
    needs_model,
)
from .wiring import ATTR, attach, autonomous_tick, reflection_tick

__all__ = [
    "attach", "autonomous_tick", "reflection_tick", "ATTR",
    "ActionPermissionGate", "GateDecision",
    "AUTONOMOUS_ACTIONS", "AUTHORIZED_ACTIONS", "FORBIDDEN_ACTIONS",
    "LightweightScheduler", "ModelBudget", "needs_model",
    "LifeCycleOrchestrator", "LifeCycle", "PHASES", "MODES",
    "MODE_REALTIME", "MODE_AUTONOMOUS", "MODE_REFLECTION",
    "ReflectionPipeline",
]