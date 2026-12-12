# -*- coding: utf-8 -*-
"""行为闭环（系统 05）2026-12-07（蓝图②-05）。

    发现需求 → 判断值不值得 → 形成目标 → 制定计划 → 检查权限风险
      → 执行 → 观察结果 → 评估成败 → 形成新经历 → 更新人格记忆

规则来源：
- 「行为机会→裁决→执行→**只有完成才写记忆**」：BehaviorMemory.note 的
  既有规则保留（ok=False 不写 last，冷却从做成开始算）；
- 「自主性≠无限权限」：执行前每一步动作过 ActionPermissionGate
  （autonomy.permissions），禁止级直接中止，授权级缺失→降级内部任务；
- 情绪不能绕过权限：本闭环不接受任何情绪信号进权限判断
  （情绪只影响上游裁决打分，那是 BehaviorJudge 的事）；
- 失败 → 教训 → 人格更新（psyche.note_outcome + SelfCorrected 语义），
  成功 → 经历（只有完成才写行为记忆）。

所有外部依赖（权限闸/执行器/经历写入/人格更新/事件出口）都可注入，
默认实现是规则化 no-op，保证纯内存可测、fail-open 不阻断生活模拟。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

from .goals import GOAL_SOURCES, Goal, GoalDriver, GoalError


@dataclass
class LoopStep:
    """闭环一步的记录（可解释：每步做了什么、为什么）。"""

    step: str
    ok: bool = True
    detail: str = ""
    at: float = 0.0

    def to_dict(self) -> dict:
        return {"step": self.step, "ok": self.ok, "detail": self.detail,
                "at": round(self.at, 3)}


@dataclass
class LoopResult:
    """一次闭环的完整结果（ten steps trace + 产物）。"""

    need: dict = field(default_factory=dict)
    goal: Goal | None = None
    plan: list = field(default_factory=list)
    executed: list = field(default_factory=list)
    outcome: dict = field(default_factory=dict)
    trace: list = field(default_factory=list)
    stopped_at: str = ""          # 在哪一步中止（权限/不值得/...）
    stopped_reason: str = ""

    @property
    def completed(self) -> bool:
        """闭环走完且行动成功（失败/全降级不算 completed）。"""
        return not self.stopped_at and self.outcome.get("ok") is True

    def to_dict(self) -> dict:
        return {
            "need": dict(self.need or {}),
            "goal": self.goal.to_dict() if self.goal else None,
            "plan": list(self.plan or []),
            "executed": list(self.executed or []),
            "outcome": dict(self.outcome or {}),
            "trace": [s.to_dict() for s in self.trace or []],
            "stopped_at": self.stopped_at,
            "stopped_reason": self.stopped_reason,
        }


#: 闭环十步的固定顺序（审计/测试按此对齐）。
LOOP_STEPS = (
    "discover_need", "worth_judging", "form_goal", "make_plan",
    "check_permission", "execute", "observe_result", "evaluate",
    "form_experience", "update_persona",
)


class BehaviorClosedLoop:
    """行为闭环编排器。

    注入点（全部可选，缺省为安全 no-op）：
    - ``gate``：权限闸，需有 ``check(action, **kw) -> decision``；
    - ``executor``：``Callable[[step dict], dict]`` 真正做事的地方；
    - ``behavior_memory``：需有 ``note(kind, ok=..., ...)``（只有完成才写）；
    - ``persona_updater``：``Callable[[kind, ok, lesson, ...], Any]``
      （psyche.note_outcome 适配）；
    - ``experience_writer``：经历落盘（episodic_client 适配，可选）；
    - ``on_event``：``Callable[[kind, payload], None]`` 事件出口
      （state EventBus 适配，可选）；
    - ``model_hook``：``Callable[[need], bool]`` 需要模型时的事后复核
      （默认不调模型——规则可决的不调）。
    """

    def __init__(self, *, goal_driver: GoalDriver | None = None,
                 gate=None, executor=None, behavior_memory=None,
                 persona_updater=None, experience_writer=None,
                 on_event=None, model_hook=None, clock=None):
        self.driver = goal_driver or GoalDriver(clock=clock)
        self.gate = gate
        self.executor = executor or self._default_executor
        self.behavior_memory = behavior_memory
        self.persona_updater = persona_updater
        self.experience_writer = experience_writer
        self.on_event = on_event
        self.model_hook = model_hook
        self._clock = clock or time.time

    # --- 默认执行器：只登记，不越权 ------------------------------------------

    @staticmethod
    def _default_executor(step: dict) -> dict:
        return {"action": step.get("action"), "executed": False,
                "note": "no executor injected"}

    def _emit(self, kind: str, payload: dict) -> None:
        if self.on_event is None:
            return
        try:
            self.on_event(kind, dict(payload or {}))
        except Exception:
            pass  # 事件出口坏了不阻断闭环

    def _step(self, result: LoopResult, name: str, ok: bool = True,
              detail: str = "") -> LoopStep:
        item = LoopStep(step=name, ok=ok, detail=detail, at=self._clock())
        result.trace.append(item)
        return item

    # --- 主流程 ---------------------------------------------------------------

    def run(self, need: dict) -> LoopResult:
        """跑完十步；任何一步否决都留痕中止（不静默）。"""
        need = dict(need or {})
        result = LoopResult(need=need)
        now = self._clock()

        # ① 发现需求
        need.setdefault("kind", "unspecified_need")
        need.setdefault("source", "PROBLEM_FOUND")
        self._step(result, "discover_need", True,
                   "需求：%s（%s）" % (need.get("kind"), need.get("source")))

        # ② 判断值不值得（规则先行；模型钩子只复核不阻塞）
        worth, reason = self.driver.worth_forming(
            need, energy=need.get("energy"))
        if self.model_hook is not None:
            try:
                worth = bool(self.model_hook(need)) and worth
            except Exception:
                pass  # fail-open：模型复核失败不否决规则结论
        self._step(result, "worth_judging", worth, reason)
        if not worth:
            result.stopped_at = "worth_judging"
            result.stopped_reason = reason
            self._emit("LOOP_NOT_WORTH", {"need": need, "reason": reason})
            return result

        # ③ 形成目标
        source = str(need.get("source") or "PROBLEM_FOUND").upper()
        if source not in GOAL_SOURCES:
            source = "PROBLEM_FOUND"
        try:
            goal = Goal(
                title=str(need.get("title") or need.get("kind") or "未命名目标"),
                source=source,
                horizon=str(need.get("horizon") or "SHORT").upper(),
                priority=int(need.get("priority") or 3),
                deadline=need.get("deadline"),
                cost_estimate=str(need.get("cost_estimate") or ""),
                success_criteria=str(need.get("success_criteria") or ""),
                dependencies=list(need.get("dependencies") or []),
                authorization=str(need.get("authorization") or "NONE").upper(),
            )
        except GoalError as exc:
            self._step(result, "form_goal", False, str(exc))
            result.stopped_at = "form_goal"
            result.stopped_reason = str(exc)
            return result
        self.driver.upsert(goal)
        self._step(result, "form_goal", True,
                   "目标 %s（%s）" % (goal.id, goal.title))
        result.goal = goal
        self._emit("GOAL_FORMED", {"goal": goal.to_dict(), "need": need})

        # ④ 制定计划（规则骨架；步骤由需求/目标属性推导）
        plan = self._make_plan(goal)
        result.plan = plan
        self._step(result, "make_plan", True, "%d 步" % len(plan))
        self._emit("PLAN_MADE", {"goal_id": goal.id, "steps": plan})

        # ⑤ 检查权限风险（自主性≠无限权限：执行前最后一闸）
        blocked = None
        downgraded = []
        if self.gate is not None:
            for step in plan:
                decision = self._gate_check(step.get("action", ""))
                if decision is None:
                    continue  # 无闸注入 → 不拦（测试注入才生效）
                level = str(getattr(decision, "decision", decision))
                if level == "deny":
                    blocked = step
                    break
                if level == "needs_auth":
                    fallback = getattr(decision, "fallback", "internal_task")
                    step["downgraded_to"] = fallback
                    downgraded.append(step)
        if blocked is not None:
            goal.transition("ABANDONED",
                            failure_reason="权限禁止：%s" % blocked.get("action"))
            self._step(result, "check_permission", False,
                       "禁止级动作 %s，闭环中止" % blocked.get("action"))
            result.stopped_at = "check_permission"
            result.stopped_reason = "forbidden_action:%s" % blocked.get("action")
            self._emit("LOOP_PERMISSION_DENIED",
                       {"goal_id": goal.id, "action": blocked.get("action")})
            return result
        self._step(result, "check_permission", True,
                   "计划 %d 步，降级 %d 步" % (len(plan), len(downgraded)))

        # ⑥ 执行（降级步按内部任务处理：登记不外发）
        goal.transition("PLANNED")  # 计划已制定（全降级时保持 PLANNED 等授权）
        real_steps = [s for s in plan
                      if s.get("downgraded_to") != "internal_task"]
        if plan and not real_steps:
            # 全部降级：不进入 ACTING，目标保持 PLANNED 等授权
            self._step(result, "execute", True,
                       "0 个真实动作（%d 步全部降级内部任务）" % len(plan))
            result.outcome = {"ok": None, "executed": 0,
                              "downgraded": len(plan), "failed_action": ""}
            self._step(result, "observe_result", True, "未执行：等待授权")
            self._step(result, "evaluate", True, "保持 PLANNED（等授权）")
            self._step(result, "form_experience", True, "无执行不写记忆")
            self._step(result, "update_persona", True, "无结果不更新人格")
            self._emit("LOOP_DOWNGRADED",
                       {"goal_id": goal.id, "steps": plan})
            return result

        goal.transition("ACTING")
        executed = []
        failed_step = None
        for step in real_steps:
            try:
                outcome = self.executor(dict(step))
            except Exception as exc:
                outcome = {"action": step.get("action"), "executed": False,
                           "error": str(exc)}
            executed.append(outcome)
            if not outcome.get("executed"):
                failed_step = step
                break
        result.executed = executed
        self._step(result, "execute", failed_step is None,
                   "%d/%d 步" % (sum(1 for e in executed if e.get("executed")),
                                 len(real_steps)))

        # ⑦ 观察结果（先于降级留痕计算：降级步不算执行失败）
        ok = failed_step is None and bool(executed) and all(
            e.get("executed") for e in executed)
        # 降级步留痕（不外发，登记为内部任务语义）
        for step in plan:
            if step.get("downgraded_to") == "internal_task":
                result.executed.append({"action": step.get("action"),
                                        "executed": False,
                                        "note": "downgraded:internal_task"})
        result.outcome = {"ok": bool(ok), "executed": len(executed),
                          "failed_action": (failed_step or {}).get("action", "")}
        self._step(result, "observe_result", ok,
                   "成功" if ok else "失败于 %s" % result.outcome["failed_action"])
        self._emit("OUTCOME_OBSERVED", dict(result.outcome, goal_id=goal.id))

        # ⑧ 评估成败
        if ok:
            goal.transition("ACHIEVED")
        else:
            goal.transition(
                "FAILED",
                failure_reason=result.outcome["failed_action"]
                or "执行未成功")
        self._step(result, "evaluate", ok,
                   "ACHIEVED" if ok else "FAILED")

        # ⑨ 形成新经历 —— 只有完成才写行为记忆（既有规则保留）
        if ok and self.behavior_memory is not None:
            try:
                self.behavior_memory.note(
                    goal.source.lower(), ok=True,
                    meta={"goal_id": goal.id})
            except Exception:
                pass
        if self.experience_writer is not None:
            try:
                self.experience_writer({
                    "kind": "goal_loop", "ok": bool(ok),
                    "goal_id": goal.id, "title": goal.title,
                    "source": goal.source, "outcome": result.outcome,
                })
            except Exception:
                pass
        self._step(result, "form_experience", True,
                   "完成写记忆" if ok else "失败不写行为记忆（留教训）")

        # ⑩ 更新人格记忆（成功=经历强化；失败=教训+自我修正）
        lesson = "" if ok else "失败原因：%s" % result.outcome["failed_action"]
        if self.persona_updater is not None:
            try:
                self.persona_updater(
                    "goal_loop", bool(ok),
                    umo=str(need.get("umo") or ""),
                    topic=goal.title,
                    note=goal.title,
                    lesson=lesson,
                )
            except Exception:
                pass
        if not ok:
            self._emit("SELF_CORRECTED",
                       {"goal_id": goal.id, "lesson": lesson})
        self._step(result, "update_persona", True,
                   "经历强化" if ok else "教训入库（SelfCorrected）")
        self._emit("LOOP_COMPLETED", {"goal": goal.to_dict(),
                                      "outcome": result.outcome})
        return result

    # --- 内部 -----------------------------------------------------------------

    def _make_plan(self, goal: Goal) -> list:
        """规则化计划骨架：准备 → 动作 → 核对成功条件。

        需要真正规划（复杂分解）时才由上层调模型（调度器 PLAN 档），
        这里只保证「有计划可检查权限」。
        """
        plan = [{"action": "prepare", "goal_id": goal.id,
                 "detail": "准备：%s" % goal.title}]
        plan.append({"action": "do:%s" % goal.source.lower(),
                     "goal_id": goal.id, "detail": goal.title})
        if str(goal.authorization or "NONE").upper() in ("PENDING", "NONE"):
            # 未授权的高风险动作在 check_permission 里被拦/降级
            pass
        if goal.success_criteria:
            plan.append({"action": "verify", "goal_id": goal.id,
                         "detail": "核对：%s" % goal.success_criteria})
        return plan

    def _gate_check(self, action: str):
        if self.gate is None:
            return None
        try:
            return self.gate.check(action)
        except Exception:
            # 权限闸故障 → 按最严处理（deny），绝不放开
            return _FailClosedDecision(action)


class _FailClosedDecision:
    """权限闸异常时的兜底：一律 deny（宁停不错）。"""

    decision = "deny"
    reason = "permission_gate_error_fail_closed"
    fallback = ""

    def __init__(self, action: str):
        self.action = action


__all__ = ["BehaviorClosedLoop", "LoopResult", "LoopStep", "LOOP_STEPS"]