# -*- coding: utf-8 -*-
"""自主生命循环（amo_core/autonomy/）单测：蓝图②-09验收。

    python -m pytest tests/test_autonomy_cycle.py -q

覆盖：
- 循环状态机 IDLE→PERCEIVING→UPDATING→DECIDING→ACTING→OBSERVING→
  REFLECTING→IDLE（非法迁移拒绝）；
- 三模式：实时/自主/深度反思；实时优先（interrupt → interrupted）；
- 深度反思低频闸（间隔未到/不空闲 → skipped）；
- 轻量调度器：时间/事件/状态三源；**纯规则轮次 0 模型调用**；
- 模型调用预算：超预算不再消费（剩余工作留下轮）；
- 模型档钩子给了才计数（规则 planner 不计数）；
- 反思管线：失败聚合教训、REVIEW 目标调整、人格输入恒为提案
  （evidence 不足 → insufficient）、单次事件不直接改人格。
"""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from amo_core.autonomy import cycle as C  # noqa: E402
from amo_core.autonomy import reflection as R  # noqa: E402
from amo_core.autonomy import scheduler as S  # noqa: E402
from amo_core.behavior import goals as G  # noqa: E402

T0 = 1_700_000_000.0


class Clock:
    def __init__(self, start=T0):
        self.now = start

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class PhaseMachineTest(unittest.TestCase):
    def test_phase_order(self):
        self.assertTrue(C.can_phase(C.PHASE_IDLE, C.PHASE_PERCEIVING))
        self.assertTrue(C.can_phase(C.PHASE_OBSERVING, C.PHASE_REFLECTING))
        self.assertTrue(C.can_phase(C.PHASE_REFLECTING, C.PHASE_IDLE))
        # 实时/自主模式跳过反思：观察完直接回 IDLE
        self.assertTrue(C.can_phase(C.PHASE_OBSERVING, C.PHASE_IDLE))
        self.assertFalse(C.can_phase(C.PHASE_IDLE, C.PHASE_ACTING))
        self.assertFalse(C.can_phase(C.PHASE_PERCEIVING, C.PHASE_IDLE))

    def test_cycle_advances_through_all_phases(self):
        clock = Clock()
        orch = C.LifeCycleOrchestrator(
            clock=clock,
            perceive=lambda: {"scene": "home"},
            attention=lambda internal: [{"title": "浇花", "priority": 4}],
            goal_generator=lambda needs: G.Goal(title="浇花", priority=4),
            planner=lambda goal: {"steps": ["water"]},
            actor=lambda plan: {"executed": True},
            observer=lambda action: {"ok": True},
        )
        record = orch.run(mode=C.MODE_AUTONOMOUS, trigger_kind="tick")
        self.assertIsNotNone(record)
        self.assertEqual(record.status, C.STATUS_COMPLETED)
        self.assertEqual(record.phase, C.PHASE_IDLE)
        self.assertEqual(record.model_calls, 0)  # 纯规则轮次
        self.assertEqual(record.perception, {"scene": "home"})
        self.assertEqual(record.plan, {"steps": ["water"]})

    def test_illegal_phase_raises(self):
        lc = C.LifeCycle()
        with self.assertRaises(C.CyclePhaseError):
            lc.advance(C.PHASE_ACTING)


class ThreeModesTest(unittest.TestCase):
    def test_realtime_interrupt_yields_autonomous_cycle(self):
        clock = Clock()
        flag = {"raised": False}

        def _interrupt():
            if flag["raised"]:
                flag["raised"] = False
                return True
            return False

        # 感知之后实时触发到达
        def _perceive():
            flag["raised"] = True
            return {"scene": "chat"}

        orch = C.LifeCycleOrchestrator(clock=clock, perceive=_perceive,
                                       interrupt_check=_interrupt)
        record = orch.run(mode=C.MODE_AUTONOMOUS)
        self.assertEqual(record.status, C.STATUS_INTERRUPTED)
        self.assertEqual(record.skip_reason, "realtime_priority")
        # 让位后循环停在让位点，不继续 ACTING
        self.assertNotEqual(record.phase, C.PHASE_ACTING)

    def test_modes_constant(self):
        self.assertEqual(C.MODES, ("realtime", "autonomous", "reflection"))

    def test_reflection_low_frequency_gate(self):
        clock = Clock()
        orch = C.LifeCycleOrchestrator(
            clock=clock, reflection_interval=86400.0,
            last_reflection_at=T0 - 3600,  # 1 小时前反思过
            reflector=lambda cycle: {"lessons": []})
        record = orch.run(mode=C.MODE_REFLECTION)
        self.assertEqual(record.status, C.STATUS_SKIPPED)
        self.assertEqual(record.skip_reason, "reflection_too_soon")

    def test_reflection_runs_when_idle_and_due(self):
        clock = Clock()
        ran = []
        orch = C.LifeCycleOrchestrator(
            clock=clock, reflection_interval=86400.0,
            last_reflection_at=T0 - 90000,
            idle_check=lambda: True,
            attention=lambda internal: [{"title": "整理记忆", "priority": 3}],
            goal_generator=lambda needs: G.Goal(title="整理记忆"),
            reflector=lambda cycle: ran.append(cycle.mode) or {"lessons": ["x"]})
        record = orch.run(mode=C.MODE_REFLECTION)
        self.assertEqual(record.status, C.STATUS_COMPLETED)
        self.assertEqual(ran, ["reflection"])
        self.assertIsNotNone(record.reflection)

    def test_reflection_not_idle_skips(self):
        clock = Clock()
        orch = C.LifeCycleOrchestrator(
            clock=clock, reflection_interval=1.0,
            last_reflection_at=0, idle_check=lambda: False)
        record = orch.run(mode=C.MODE_REFLECTION)
        self.assertEqual(record.status, C.STATUS_SKIPPED)
        self.assertEqual(record.skip_reason, "not_idle")


class ModelBudgetTest(unittest.TestCase):
    def test_pure_rule_round_zero_model_calls(self):
        orch = C.LifeCycleOrchestrator(
            clock=Clock(), budget_limit=3,
            attention=lambda internal: [{"title": "t", "priority": 3}],
            goal_generator=lambda needs: G.Goal(title="t"),
            planner=lambda goal: {"steps": []},
            actor=lambda plan: {"executed": True},
            observer=lambda action: {"ok": True})
        record = orch.run(mode=C.MODE_AUTONOMOUS)
        self.assertEqual(record.model_calls, 0)
        self.assertEqual(orch.budget.used, 0)

    def test_model_planner_consumes_budget_and_counts(self):
        orch = C.LifeCycleOrchestrator(
            clock=Clock(), budget_limit=2,
            attention=lambda internal: [{"title": "t", "priority": 3}],
            goal_generator=lambda needs: G.Goal(title="t"),
            model_planner=lambda goal: {"steps": ["model-plan"]},
            actor=lambda plan: {"executed": True},
            observer=lambda action: {"ok": True})
        record = orch.run(mode=C.MODE_AUTONOMOUS)
        self.assertEqual(record.model_calls, 1)
        self.assertEqual(record.plan, {"steps": ["model-plan"]})

    def test_budget_exhausted_defers_model_work(self):
        budget = S.ModelBudget(limit=1)
        self.assertTrue(budget.consume(S.NEED_PLAN))
        self.assertFalse(budget.consume(S.NEED_REFLECT))  # 超预算 → 不消费
        self.assertEqual(budget.used, 1)
        self.assertEqual(budget.calls, [S.NEED_PLAN])
        # 规则工作不占预算
        self.assertTrue(budget.consume(S.NEED_NONE))
        self.assertEqual(budget.used, 1)

    def test_model_reflector_counts_in_reflection_mode(self):
        orch = C.LifeCycleOrchestrator(
            clock=Clock(), budget_limit=3, reflection_interval=0,
            last_reflection_at=0,
            attention=lambda internal: [{"title": "t", "priority": 3}],
            goal_generator=lambda needs: G.Goal(title="t"),
            model_reflector=lambda cycle: {"lessons": ["m"]})
        record = orch.run(mode=C.MODE_REFLECTION)
        self.assertEqual(record.status, C.STATUS_COMPLETED)
        self.assertEqual(record.model_calls, 1)


class SchedulerTest(unittest.TestCase):
    def test_time_trigger_due_and_rearm(self):
        clock = Clock()
        sched = S.LightweightScheduler(clock=clock)
        sched.schedule_at("lunch", T0 + 60, intent="check_due")
        self.assertEqual(sched.tick(T0 + 30), [])          # 未到点
        due = sched.tick(T0 + 60)                           # 到点
        self.assertEqual([i.key for i in due], ["lunch"])
        self.assertEqual(sched.tick(T0 + 61), [])           # 一次性，不重复

    def test_periodic_rearms(self):
        clock = Clock()
        sched = S.LightweightScheduler(clock=clock)
        sched.schedule_every("beat", 100.0, intent="tick")
        self.assertEqual(len(sched.tick(T0 + 100)), 1)
        self.assertEqual(len(sched.tick(T0 + 150)), 0)
        self.assertEqual(len(sched.tick(T0 + 200)), 1)      # 周期重排

    def test_event_trigger_and_state_diff(self):
        clock = Clock()
        sched = S.LightweightScheduler(clock=clock)
        seen = []
        sched.on_event("USER_MESSAGE", lambda payload: seen.append(payload),
                       intent="route")
        state = {"mood": "calm"}
        sched.watch_state(lambda: dict(state))
        # 状态未变 → 无 state 工作项
        self.assertEqual([i for i in sched.tick(T0) if i.trigger == "state"], [])
        state["mood"] = "happy"
        due = sched.tick(T0 + 1)
        state_items = [i for i in due if i.trigger == "state"]
        self.assertEqual(len(state_items), 1)
        self.assertIn("mood", state_items[0].payload["changed"])
        # 事件项：intent=route → 规则（0 模型调用）
        items = sched.notify_event("USER_MESSAGE", {"text": "hi"})
        self.assertEqual(items[0].need, S.NEED_NONE)
        sched.run_rule_items(items)
        self.assertEqual(seen, [{"text": "hi"}])

    def test_needs_model_mapping(self):
        self.assertEqual(S.needs_model("check_due"), S.NEED_NONE)
        self.assertEqual(S.needs_model("cooldown"), S.NEED_NONE)
        self.assertEqual(S.needs_model("permission_check"), S.NEED_NONE)
        self.assertEqual(S.needs_model("plan"), S.NEED_PLAN)
        self.assertEqual(S.needs_model("reflect"), S.NEED_REFLECT)
        self.assertEqual(S.needs_model("decide"), S.NEED_REASON)
        self.assertEqual(S.needs_model("understand"), S.NEED_UNDERSTAND)
        # 未知意图保守按 REASON
        self.assertEqual(S.needs_model("never_seen_before"), S.NEED_REASON)

    def test_rule_items_run_model_items_returned(self):
        clock = Clock()
        sched = S.LightweightScheduler(clock=clock)
        sched.on_event("EMOTION_CHANGED", lambda p: None, intent="understand")
        items = sched.notify_event("EMOTION_CHANGED")
        model_items = sched.run_rule_items(items)
        self.assertEqual(len(model_items), 1)  # understand 需要模型 → 交编排器


class ReflectionPipelineTest(unittest.TestCase):
    def _driver_with_failed_goal(self):
        driver = G.GoalDriver(clock=lambda: T0)
        goal = driver.upsert(G.Goal(title="学吉他", source="INTEREST"))
        goal.transition("PLANNED")
        goal.transition("ACTING")
        goal.transition("FAILED", failure_reason="没时间")
        return driver

    def test_failure_aggregation_lesson(self):
        clock = Clock()
        pipe = R.ReflectionPipeline(clock=clock)
        episodes = [
            {"kind": "proactive", "ok": False, "note": "没发出去"},
            {"kind": "proactive", "ok": False, "note": "又被冷却"},
            {"kind": "photo", "ok": True},
        ]
        result = pipe.run(episodes=episodes, force=True)
        self.assertIsNotNone(result)
        lessons = result["lessons"]
        self.assertTrue(any("proactive" in l["lesson"] for l in lessons))
        self.assertEqual(result["model_used"], False)

    def test_goal_adjustments_from_failed_goals(self):
        clock = Clock()
        pipe = R.ReflectionPipeline(clock=clock,
                                    goal_driver=self._driver_with_failed_goal())
        result = pipe.run(episodes=[], force=True)
        adjustments = result["goal_adjustments"]
        self.assertEqual(len(adjustments), 1)
        self.assertEqual(adjustments[0]["suggested_source"], "REVIEW")
        self.assertEqual(adjustments[0]["reason"], "没时间")

    def test_persona_inputs_are_proposals_only(self):
        clock = Clock()
        pipe = R.ReflectionPipeline(clock=clock)
        episodes = [{"kind": "k", "ok": False}] * 2  # 证据不足
        result = pipe.run(episodes=episodes, force=True)
        inputs = result["persona_inputs"]
        self.assertTrue(inputs)
        for item in inputs:
            self.assertEqual(item["apply"], "proposal_only")
            if item["evidence_count"] < R.MIN_PERSONA_EVIDENCE:
                self.assertFalse(item["sufficient"])

    def test_low_frequency_gate(self):
        clock = Clock()
        pipe = R.ReflectionPipeline(clock=clock, min_interval=86400.0)
        # 首次（last_run_at=0，now=T0）允许
        self.assertIsNotNone(pipe.run(episodes=[], force=False))
        pipe2 = R.ReflectionPipeline(clock=clock, min_interval=86400.0)
        pipe2.last_run_at = T0 - 100
        self.assertIsNone(pipe2.run(episodes=[], force=False))  # 间隔未到
        self.assertIsNotNone(pipe2.run(episodes=[], force=True))  # force 越过


class OrchestratorHistoryTest(unittest.TestCase):
    def test_on_cycle_receives_record_fail_open(self):
        records = []

        def _boom(record):
            records.append(record)
            raise RuntimeError("platform down")

        orch = C.LifeCycleOrchestrator(clock=Clock(), on_cycle=_boom)
        record = orch.run(mode=C.MODE_AUTONOMOUS)  # 不抛
        self.assertEqual(record.status, C.STATUS_SKIPPED)  # 无需求 → skip
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["mode"], "autonomous")


if __name__ == "__main__":
    unittest.main()