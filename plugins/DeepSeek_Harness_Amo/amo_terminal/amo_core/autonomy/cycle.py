# -*- coding: utf-8 -*-
"""自主生命循环（系统 09）2026-12-07（蓝图②-09 / T30）。

    环境感知 → 内部更新 → 注意力/需求 → 目标生成 → 计划决策
      → 行动 → 结果观察 → 反思/人格更新 → 下一轮

循环状态机：IDLE→PERCEIVING→UPDATING→DECIDING→ACTING→OBSERVING→
REFLECTING→IDLE。

三模式：
- 实时（realtime）：事件驱动（USER_MESSAGE 等），**优先**——循环进行中
  收到实时触发即让位（interrupted），实时处理完再谈自主；
- 自主（autonomous）：心跳/调度器周期触发；
- 深度反思（reflection）：低频（默认每日 1 次）且空闲才跑。

模型纪律：只有 DECIDING/REFLECTING 等阶段按预算调模型（调度器预算），
感知/更新/观察的默认实现是纯规则——**纯规则轮次 0 次模型调用**。

每一步都是可注入的钩子（perceive/update_internal/attention/goal_generator/
planner/actor/observer/reflector），缺省为安全规则实现；平台落库走
``autonomy.client``（fail-open），记录字段对齐 life_cycles 表。
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from .scheduler import (
    NEED_PLAN,
    NEED_REFLECT,
    ModelBudget,
)

# ---------------------------------------------------------------------------
# 阶段与模式
# ---------------------------------------------------------------------------

PHASE_IDLE = "IDLE"
PHASE_PERCEIVING = "PERCEIVING"
PHASE_UPDATING = "UPDATING"
PHASE_DECIDING = "DECIDING"
PHASE_ACTING = "ACTING"
PHASE_OBSERVING = "OBSERVING"
PHASE_REFLECTING = "REFLECTING"

PHASES = (
    PHASE_IDLE, PHASE_PERCEIVING, PHASE_UPDATING, PHASE_DECIDING,
    PHASE_ACTING, PHASE_OBSERVING, PHASE_REFLECTING,
)

MODE_REALTIME = "realtime"
MODE_AUTONOMOUS = "autonomous"
MODE_REFLECTION = "reflection"
MODES = (MODE_REALTIME, MODE_AUTONOMOUS, MODE_REFLECTION)

STATUS_RUNNING = "running"
STATUS_COMPLETED = "completed"
STATUS_INTERRUPTED = "interrupted"
STATUS_FAILED = "failed"
STATUS_SKIPPED = "skipped"

#: 深度反思最小间隔（秒）：默认每日 1 次。
DEFAULT_REFLECTION_INTERVAL = 86400.0


class CyclePhaseError(ValueError):
    pass


def can_phase(from_phase: str, to_phase: str) -> bool:
    """阶段迁移表（循环语义：单向推进 + 回 IDLE）。

    回 IDLE 有两条合法路径：REFLECTING→IDLE（反思完）与
    OBSERVING→IDLE（实时/自主模式不做反思，观察完直接下一轮）。
    """
    order = {p: i for i, p in enumerate(PHASES)}
    a, b = order.get(from_phase), order.get(to_phase)
    if a is None or b is None:
        return False
    if b == a + 1:
        return True
    if from_phase == PHASE_UPDATING and to_phase == PHASE_OBSERVING:
        return True  # 无目标/无需求：跳过决策与行动，直接观察收尾
    return from_phase in (PHASE_REFLECTING, PHASE_OBSERVING) and to_phase == PHASE_IDLE


# ---------------------------------------------------------------------------
# 循环记录
# ---------------------------------------------------------------------------


@dataclass
class LifeCycle:
    """一次循环的完整记录（对齐 life_cycles 表字段）。"""

    cycle_id: str = ""
    mode: str = MODE_AUTONOMOUS
    trigger_kind: str = ""
    trigger_ref: str = ""
    phase: str = PHASE_IDLE
    perception: dict = field(default_factory=dict)
    goal: dict | None = None
    plan: dict = field(default_factory=dict)
    action: dict = field(default_factory=dict)
    outcome: dict = field(default_factory=dict)
    reflection: dict | None = None
    model_calls: int = 0
    model_budget: int = 0
    status: str = STATUS_RUNNING
    skip_reason: str = ""
    started_at: float = 0.0
    finished_at: float | None = None

    def __post_init__(self):
        if not self.cycle_id:
            self.cycle_id = "cycle_%s" % uuid.uuid4().hex[:12]
        if not self.started_at:
            self.started_at = time.time()
        if self.mode not in MODES:
            raise ValueError(f"unknown cycle mode: {self.mode}")

    def advance(self, phase: str) -> None:
        if not can_phase(self.phase, phase):
            raise CyclePhaseError(f"illegal phase {self.phase} → {phase}")
        self.phase = phase

    def to_dict(self) -> dict:
        return {
            "cycle_id": self.cycle_id, "mode": self.mode,
            "trigger_kind": self.trigger_kind, "trigger_ref": self.trigger_ref,
            "phase": self.phase, "perception_snapshot": dict(self.perception or {}),
            "goal": self.goal, "plan": dict(self.plan or {}),
            "action": dict(self.action or {}), "outcome": dict(self.outcome or {}),
            "reflection": self.reflection,
            "model_calls": self.model_calls, "model_budget": self.model_budget,
            "status": self.status, "skip_reason": self.skip_reason,
            "started_at": self.started_at, "finished_at": self.finished_at,
        }


# ---------------------------------------------------------------------------
# 编排器
# ---------------------------------------------------------------------------


class LifeCycleOrchestrator:
    """三模式共用编排器（POST /v1/autonomy/cycle/run 的插件侧本体）。

    注入钩子（缺省安全实现）：
    - ``perceive()``        → dict 环境感知快照
    - ``update_internal(perception)`` → dict 内部更新结果
    - ``attention(internal)`` → list[dict] 注意力/需求
    - ``goal_generator(needs)`` → dict|None 目标（goal dict 或 Goal）
    - ``planner(goal)``     → dict 计划
    - ``actor(plan)``       → dict 行动结果 {"executed": bool, ...}
    - ``observer(action)``  → dict 结果观察 {"ok": bool, ...}
    - ``reflector(cycle)``  → dict|None 反思产物
    - ``on_cycle(record)``  循环结束回调（平台落库/事件出口）
    - ``interrupt_check()`` → bool 实时触发是否到达（实时优先）
    - ``idle_check()``      → bool 深度反思前置：当前是否空闲
    """

    def __init__(self, *, perceive=None, update_internal=None, attention=None,
                 goal_generator=None, planner=None, actor=None, observer=None,
                 reflector=None, model_planner=None, model_reflector=None,
                 on_cycle=None, interrupt_check=None,
                 idle_check=None, clock=None, budget_limit: int = 3,
                 reflection_interval: float = DEFAULT_REFLECTION_INTERVAL,
                 last_reflection_at: float | None = None):
        self._clock = clock or time.time
        self.perceive = perceive or (lambda: {})
        self.update_internal = update_internal or (lambda p: {"updated": False})
        self.attention = attention or (lambda internal: [])
        self.goal_generator = goal_generator or (lambda needs: None)
        self.planner = planner or (lambda goal: {"steps": []})
        self.actor = actor or (lambda plan: {"executed": False, "note": "no actor"})
        self.observer = observer or (lambda action: {"ok": False})
        self.reflector = reflector
        #: 模型档钩子（可选）：给了才可能产生模型调用并消耗预算。
        #: 缺省 = 纯规则实现 → 纯规则轮次 0 模型调用。
        self.model_planner = model_planner
        self.model_reflector = model_reflector
        self.on_cycle = on_cycle
        self.interrupt_check = interrupt_check or (lambda: False)
        self.idle_check = idle_check or (lambda: True)
        self.budget = ModelBudget(budget_limit)
        self.reflection_interval = float(reflection_interval)
        self.last_reflection_at = float(last_reflection_at or 0.0)
        self.history: list[LifeCycle] = []

    # --- 预算与模型钩子 ---------------------------------------------------------

    def _may_use_model(self, need: str) -> bool:
        """预算内才允许模型档；规则档恒真。"""
        return self.budget.consume(need)

    def _interrupted(self, cycle: LifeCycle) -> bool:
        """实时优先：收到实时触发即让位（既有八层优先级保留）。"""
        try:
            if self.interrupt_check():
                cycle.status = STATUS_INTERRUPTED
                cycle.skip_reason = "realtime_priority"
                return True
        except Exception:
            pass
        return False

    # --- 主入口 -----------------------------------------------------------------

    def run(self, *, mode: str = MODE_AUTONOMOUS, trigger_kind: str = "tick",
            trigger_ref: str = "", needs: list | None = None) -> LifeCycle | None:
        """跑一轮循环。深度反思不满足低频/空闲条件 → 返回 skipped 记录。"""
        mode = str(mode or MODE_AUTONOMOUS)
        if mode not in MODES:
            raise ValueError(f"unknown mode: {mode}")
        self.budget.reset()

        if mode == MODE_REFLECTION:
            gate = self._reflection_gate()
            if gate is not None:
                cycle = LifeCycle(mode=mode, trigger_kind=trigger_kind,
                                  trigger_ref=trigger_ref,
                                  status=STATUS_SKIPPED, skip_reason=gate)
                cycle.finished_at = self._clock()
                self._finish(cycle)
                return cycle

        cycle = LifeCycle(mode=mode, trigger_kind=trigger_kind,
                          trigger_ref=trigger_ref)
        cycle.model_budget = self.budget.limit
        try:
            # ① 感知（规则：快照；需要理解语义时才 UNDERSTAND 档）
            cycle.advance(PHASE_PERCEIVING)
            cycle.perception = self._safe(self.perceive, {})
            if self._interrupted(cycle):
                return self._finish(cycle)

            # ② 内部更新（规则：psyche.tick/AMSM 衰减等纯状态机）
            cycle.advance(PHASE_UPDATING)
            internal = self._safe1(self.update_internal, cycle.perception,
                                   {"updated": False})
            if self._interrupted(cycle):
                return self._finish(cycle)

            # ③ 注意力/需求
            attention_needs = needs
            if attention_needs is None:
                attention_needs = self._safe1(self.attention, internal, []) or []

            # ④ 目标生成（规则可决：有活跃目标直接用；生成新目标才考虑模型）
            goal = None
            if attention_needs:
                goal = self._safe1(self.goal_generator, attention_needs, None)
            if goal is not None:
                cycle.goal = self._goal_dict(goal)
                if self._interrupted(cycle):
                    return self._finish(cycle)

                # ⑤ 计划决策 —— 只有需要规划/推理且预算内才调模型；
                #    规则 planner 缺省实现不产生模型调用。
                cycle.advance(PHASE_DECIDING)
                plan = None
                if self.model_planner is not None and self._may_use_model(NEED_PLAN):
                    cycle.model_calls += 1
                    plan = self._safe1(self.model_planner, goal, None)
                if plan is None:
                    plan = self._safe1(self.planner, goal, None) or {"steps": []}
                cycle.plan = plan
                if self._interrupted(cycle):
                    return self._finish(cycle)

                # ⑥ 行动（权限闸在闭环/裁决层，这里只执行已裁决计划）
                cycle.advance(PHASE_ACTING)
                cycle.action = (self._safe1(self.actor, cycle.plan, None)
                                or {"executed": False})

            # ⑦ 结果观察
            cycle.advance(PHASE_OBSERVING)
            cycle.outcome = (self._safe1(self.observer, cycle.action, None)
                             or {"ok": False})
            if not cycle.goal:
                cycle.status = STATUS_SKIPPED
                cycle.skip_reason = "no_goal_or_no_need"
                if self._interrupted(cycle):
                    return self._finish(cycle)

            # ⑧ 反思/人格更新（仅深度反思模式；实时/自主不做反思）
            if mode == MODE_REFLECTION and (self.reflector is not None
                                            or self.model_reflector is not None):
                cycle.advance(PHASE_REFLECTING)
                reflection = None
                if (self.model_reflector is not None
                        and self._may_use_model(NEED_REFLECT)):
                    cycle.model_calls += 1
                    reflection = self._safe1(self.model_reflector, cycle, None)
                if reflection is None and self.reflector is not None:
                    reflection = self._safe1(self.reflector, cycle, None)
                if reflection:
                    cycle.reflection = reflection
                    self.last_reflection_at = self._clock()
                if self._interrupted(cycle):
                    return self._finish(cycle)

            # ⑨ 回到 IDLE（下一轮）
            cycle.advance(PHASE_IDLE)
            if cycle.status == STATUS_RUNNING:
                cycle.status = STATUS_COMPLETED
        except CyclePhaseError:
            raise
        except Exception as exc:
            cycle.status = STATUS_FAILED
            cycle.skip_reason = "cycle_error:%s" % exc
        cycle.finished_at = self._clock()
        return self._finish(cycle)

    # --- 内部 -----------------------------------------------------------------

    def _reflection_gate(self) -> str | None:
        """深度反思低频闸：间隔未到 or 当前不空闲 → skip 原因。"""
        now = self._clock()
        if now - self.last_reflection_at < self.reflection_interval:
            return "reflection_too_soon"
        try:
            if not self.idle_check():
                return "not_idle"
        except Exception:
            return "idle_check_error"
        return None

    def _safe(self, fn: Callable, default):
        try:
            result = fn()
            return default if result is None else result
        except Exception:
            return default

    def _safe1(self, fn: Callable, arg, default):
        """带一个参数的安全调用（钩子抛异常 → 缺省值，不阻断循环）。"""
        try:
            result = fn(arg)
            return default if result is None else result
        except Exception:
            return default

    def _goal_dict(self, goal) -> dict:
        if isinstance(goal, dict):
            return dict(goal)
        to_dict = getattr(goal, "to_dict", None)
        return to_dict() if callable(to_dict) else {"title": str(goal)}

    def _finish(self, cycle: LifeCycle) -> LifeCycle:
        cycle.model_budget = self.budget.limit
        if cycle.finished_at is None:
            cycle.finished_at = self._clock()
        self.history.append(cycle)
        del self.history[:-64]
        if self.on_cycle is not None:
            try:
                self.on_cycle(cycle.to_dict())
            except Exception:
                pass  # fail-open：落库失败不阻断循环
        return cycle

    def stats(self) -> dict:
        done = [c for c in self.history if c.status == STATUS_COMPLETED]
        return {
            "cycles": len(self.history),
            "completed": len(done),
            "interrupted": sum(1 for c in self.history
                               if c.status == STATUS_INTERRUPTED),
            "skipped": sum(1 for c in self.history if c.status == STATUS_SKIPPED),
            "model_calls_total": sum(c.model_calls for c in self.history),
            "last_reflection_at": self.last_reflection_at,
        }


__all__ = [
    "LifeCycleOrchestrator", "LifeCycle", "CyclePhaseError", "can_phase",
    "PHASES", "MODES", "MODE_REALTIME", "MODE_AUTONOMOUS", "MODE_REFLECTION",
    "PHASE_IDLE", "PHASE_PERCEIVING", "PHASE_UPDATING", "PHASE_DECIDING",
    "PHASE_ACTING", "PHASE_OBSERVING", "PHASE_REFLECTING",
    "STATUS_RUNNING", "STATUS_COMPLETED", "STATUS_INTERRUPTED",
    "STATUS_FAILED", "STATUS_SKIPPED", "DEFAULT_REFLECTION_INTERVAL",
]