# -*- coding: utf-8 -*-
"""行为闭环（amo_core/behavior/closed_loop.py）单测：蓝图②-05验收。

    python -m pytest tests/test_closed_loop.py -q

覆盖十步闭环：
发现需求→判断值不值得→形成目标→制定计划→检查权限风险→执行→观察结果→
评估成败→形成新经历→更新人格记忆。重点：
- 权限禁止级动作：执行前中止（executor 一次都不被调），目标 ABANDONED；
- 授权级缺失：降级为内部任务（不外发），其余步骤继续；
- 只有完成才写行为记忆（BehaviorMemory 既有规则）；失败不写、写教训；
- 失败 → 人格更新带 lesson（SelfCorrected 事件）；
- 不值得的需求：闭环在 worth_judging 中止，不形成目标；
- 权限闸故障 → fail-closed（宁停不错）。
"""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from amo_core.autonomy import permissions as P  # noqa: E402
from amo_core.behavior import closed_loop as L  # noqa: E402
from amo_core.behavior import goals as G  # noqa: E402

T0 = 1_700_000_000.0


class RecordingExecutor:
    def __init__(self, ok=True):
        self.ok = ok
        self.calls = []

    def __call__(self, step):
        self.calls.append(step)
        return {"action": step.get("action"), "executed": self.ok,
                "note": "stub"}


class RecordingMemory:
    def __init__(self):
        self.notes = []

    def note(self, kind, *, ok=True, meta=None, **kw):
        self.notes.append({"kind": kind, "ok": ok, "meta": meta})


class RecordingPersona:
    def __init__(self):
        self.calls = []

    def __call__(self, kind, ok, *, umo="", topic="", note="", lesson=""):
        self.calls.append({"kind": kind, "ok": ok, "topic": topic,
                           "lesson": lesson})


def make_loop(executor=None, *, gate=None, ok=True):
    persona = RecordingPersona()
    memory = RecordingMemory()
    events = []
    loop = L.BehaviorClosedLoop(
        goal_driver=G.GoalDriver(clock=lambda: T0),
        gate=gate if gate is not None else P.ActionPermissionGate(clock=lambda: T0),
        executor=executor or RecordingExecutor(ok=ok),
        behavior_memory=memory,
        persona_updater=persona,
        on_event=lambda kind, payload: events.append((kind, payload)),
        clock=lambda: T0,
    )
    return loop, persona, memory, events


NEED = {"title": "给花浇水", "kind": "chores", "source": "PROBLEM_FOUND",
        "priority": 4, "deadline": T0 + 7200, "success_criteria": "花不蔫",
        "umo": "aiocqhttp:FriendMessage:42"}


class HappyPathTest(unittest.TestCase):
    def test_all_ten_steps_run(self):
        loop, persona, memory, events = make_loop()
        result = loop.run(dict(NEED))
        self.assertEqual([s.step for s in result.trace], list(L.LOOP_STEPS))
        self.assertTrue(result.completed)
        self.assertEqual(result.goal.status, "ACHIEVED")
        # 完成 → 写行为记忆（只有完成才写规则）
        self.assertEqual(len(memory.notes), 1)
        self.assertTrue(memory.notes[0]["ok"])
        # 人格更新（成功=经历强化，无教训）
        self.assertEqual(len(persona.calls), 1)
        self.assertTrue(persona.calls[0]["ok"])
        self.assertEqual(persona.calls[0]["lesson"], "")
        # 事件出口
        kinds = [k for k, _ in events]
        self.assertIn("GOAL_FORMED", kinds)
        self.assertIn("PLAN_MADE", kinds)
        self.assertIn("OUTCOME_OBSERVED", kinds)
        self.assertIn("LOOP_COMPLETED", kinds)


class FailurePathTest(unittest.TestCase):
    def test_failure_writes_lesson_not_behavior_memory(self):
        loop, persona, memory, events = make_loop(ok=False)
        result = loop.run(dict(NEED))
        self.assertFalse(result.completed)
        self.assertEqual(result.goal.status, "FAILED")
        self.assertTrue(result.goal.failure_reason)
        # 失败不写行为记忆
        self.assertEqual(memory.notes, [])
        # 失败 → 教训入人格（SelfCorrected）
        self.assertEqual(len(persona.calls), 1)
        self.assertFalse(persona.calls[0]["ok"])
        self.assertIn("失败原因", persona.calls[0]["lesson"])
        kinds = [k for k, _ in events]
        self.assertIn("SELF_CORRECTED", kinds)


class PermissionGateTest(unittest.TestCase):
    def test_forbidden_action_stops_before_execution(self):
        # 把计划里的动作改成禁止级：do:problem_found 是未知动作→needs_auth，
        # 所以直接给计划注入禁止动作的闸场景：用自定义 gate 对 do:* 返回 deny。
        class DenyAllGate:
            def check(self, action, **kw):
                return P.GateDecision(P.DECISION_DENY, action,
                                      "test_deny", "forbidden")

        executor = RecordingExecutor()
        loop, persona, memory, events = make_loop(executor, gate=DenyAllGate())
        result = loop.run(dict(NEED))
        self.assertEqual(result.stopped_at, "check_permission")
        self.assertIn("forbidden", result.stopped_reason)
        self.assertEqual(executor.calls, [])  # 执行器一次都没被调
        self.assertEqual(result.goal.status, "ABANDONED")
        self.assertIn("权限禁止", result.goal.failure_reason)
        self.assertEqual(memory.notes, [])
        self.assertEqual(persona.calls, [])
        kinds = [k for k, _ in events]
        self.assertIn("LOOP_PERMISSION_DENIED", kinds)

    def test_missing_authorization_downgrades_step(self):
        # fund_transaction 属授权级：未授权 → 该步降级内部任务，不外发
        gate = P.ActionPermissionGate(clock=lambda: T0)

        class GrantAwareExecutor(RecordingExecutor):
            pass

        executor = RecordingExecutor()
        loop, _, _, _ = make_loop(executor, gate=gate)
        # 手工构造带授权级动作的计划：通过 need 无法注入，直接测闭环内部
        # —— 用 driver 预置目标 + 自定义计划钩子验证降级路径
        need = dict(NEED)
        need["authorization"] = "NONE"
        # 直接构造计划含 fund_transaction 的场景：monkeypatch _make_plan
        original = loop._make_plan

        def _plan_with_funding(goal):
            steps = original(goal)
            steps.insert(1, {"action": "fund_transaction", "goal_id": goal.id})
            return steps

        loop._make_plan = _plan_with_funding
        result = loop.run(need)
        # fund_transaction 步被降级（未执行），其余步照常执行
        downgraded = [e for e in result.executed
                      if e.get("note") == "downgraded:internal_task"]
        self.assertEqual(len(downgraded), 1)
        self.assertEqual(downgraded[0]["action"], "fund_transaction")
        executed_actions = [c["action"] for c in executor.calls]
        self.assertNotIn("fund_transaction", executed_actions)
        self.assertIn("prepare", executed_actions)
        self.assertTrue(result.completed)
        self.assertEqual(result.goal.status, "ACHIEVED")

    def test_gate_error_fails_closed(self):
        class BrokenGate:
            def check(self, action, **kw):
                raise RuntimeError("gate down")

        executor = RecordingExecutor()
        loop, _, _, _ = make_loop(executor, gate=BrokenGate())
        result = loop.run(dict(NEED))
        # 权限闸故障 → 按 deny 处理（宁停不错），不执行
        self.assertEqual(result.stopped_at, "check_permission")
        self.assertEqual(executor.calls, [])


class WorthJudgeTest(unittest.TestCase):
    def test_not_worth_stops_at_step_two(self):
        loop, persona, memory, events = make_loop()
        need = {"title": "随便想想", "kind": "whim", "priority": 1,
                "deadline": None, "success_criteria": ""}
        result = loop.run(need)
        self.assertEqual(result.stopped_at, "worth_judging")
        self.assertIsNone(result.goal)
        self.assertEqual([s.step for s in result.trace],
                         ["discover_need", "worth_judging"])
        kinds = [k for k, _ in events]
        self.assertIn("LOOP_NOT_WORTH", kinds)

    def test_duplicate_need_rejected(self):
        loop, _, _, _ = make_loop()
        # 已有同等活跃目标（同 title+source）→ 去重
        loop.driver.upsert(G.Goal(title=NEED["title"], source=NEED["source"]))
        result = loop.run(dict(NEED))
        self.assertEqual(result.stopped_at, "worth_judging")


class ModelHookTest(unittest.TestCase):
    def test_model_hook_can_veto(self):
        loop, _, _, _ = make_loop()
        loop.model_hook = lambda need: False  # 模型复核否决
        result = loop.run(dict(NEED))
        self.assertEqual(result.stopped_at, "worth_judging")

    def test_model_hook_exception_fail_open(self):
        loop, _, _, _ = make_loop()

        def _boom(need):
            raise RuntimeError("model down")

        loop.model_hook = _boom
        result = loop.run(dict(NEED))
        self.assertTrue(result.completed)  # 模型挂了不否决规则结论


if __name__ == "__main__":
    unittest.main()