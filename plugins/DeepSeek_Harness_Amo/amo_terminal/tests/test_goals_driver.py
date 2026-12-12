# -*- coding: utf-8 -*-
"""目标驱动系统（amo_core/behavior/goals.py）单测：蓝图⑤验收。

    python -m pytest tests/test_goals_driver.py -q

覆盖：
- 八来源各产生一个 goal（USER_TASK/PROMISE/PROBLEM_FOUND/INTEREST/DERIVED/
  RELATION/REVIEW/ACCIDENT）；
- 九属性齐备（来源/期限/优先级/成本/成功条件/依赖/授权/状态/失败原因+复盘）；
- 状态机：FORMED→PLANNED→ACTING→ACHIEVED|FAILED→REVIEWED；
- 允许 取消(CANCELLED)/延期(DEFERRED)/修改(modify)/放弃(ABANDONED)；
- 失败/放弃/取消必须写 failure_reason；
- motivation intention→goal 升级；DROP 只产生原因不产生行动；
- goal→opportunity：非活跃不产生机会、层级映射、延期未到不产生机会；
- worth_forming 值不值得判断（去重/注意力预算/低价值）。
"""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from amo_core.behavior import goals as G  # noqa: E402
from amo_core.behavior import priority  # noqa: E402

T0 = 1_700_000_000.0


class EightSourcesTest(unittest.TestCase):
    def test_every_source_produces_a_goal(self):
        for source in G.GOAL_SOURCES:
            goal = G.Goal(title="目标-%s" % source, source=source)
            self.assertEqual(goal.source, source)
            self.assertEqual(goal.status, "FORMED")
            self.assertTrue(goal.is_open())

    def test_unknown_source_rejected(self):
        with self.assertRaises(G.GoalError):
            G.Goal(title="x", source="MOOD")

    def test_nine_attributes_present(self):
        goal = G.Goal(
            title="学做红烧肉", source="INTEREST", horizon="MID",
            priority=4, deadline=T0 + 3600, cost_estimate="2h",
            success_criteria="做出可吃的红烧肉",
            dependencies=["买肉"], authorization="NONE",
        )
        d = goal.to_dict()
        for key in ("source", "deadline", "priority", "cost_estimate",
                    "success_criteria", "dependencies", "authorization",
                    "status", "failure_reason", "review"):
            self.assertIn(key, d)
        self.assertEqual(d["priority"], 4)
        self.assertEqual(d["status"], "FORMED")


class StateMachineTest(unittest.TestCase):
    def test_happy_path(self):
        goal = G.Goal(title="t")
        goal.transition("PLANNED")
        goal.transition("ACTING")
        goal.transition("ACHIEVED")
        goal.transition("REVIEWED")
        self.assertEqual(goal.status, "REVIEWED")
        self.assertFalse(goal.can("FORMED"))  # 终态不可逆

    def test_failure_requires_reason(self):
        goal = G.Goal(title="t")
        goal.transition("PLANNED")
        goal.transition("ACTING")
        with self.assertRaises(G.GoalError):
            goal.transition("FAILED")  # 无原因 → 拒绝
        goal.transition("FAILED", failure_reason="店关门了")
        self.assertEqual(goal.status, "FAILED")
        self.assertEqual(goal.failure_reason, "店关门了")

    def test_cancel_defer_modify_abandon_allowed(self):
        g1 = G.Goal(title="t1")
        g1.transition("CANCELLED", failure_reason="用户不需要了")
        self.assertEqual(g1.status, "CANCELLED")

        g2 = G.Goal(title="t2")
        g2.transition("DEFERRED", deferred_until=T0 + 60)
        self.assertEqual(g2.status, "DEFERRED")
        g2.transition("PLANNED")  # 恢复
        self.assertEqual(g2.status, "PLANNED")
        self.assertIsNone(g2.deferred_until)

        g3 = G.Goal(title="t3")
        g3.modify(priority=5, deadline=T0 + 10)
        self.assertEqual(g3.priority, 5)
        with self.assertRaises(G.GoalError):
            g3.modify(status="ACTING")  # 状态不走 modify

        g4 = G.Goal(title="t4")
        g4.transition("ABANDONED", failure_reason="成本太高")
        self.assertEqual(g4.status, "ABANDONED")

    def test_illegal_transition_rejected(self):
        goal = G.Goal(title="t")
        with self.assertRaises(G.GoalError):
            goal.transition("ACHIEVED")  # FORMED 不能直接达成

    def test_reviewed_is_terminal(self):
        goal = G.Goal(title="t")
        goal.transition("PLANNED")
        goal.transition("ACTING")
        goal.transition("FAILED", failure_reason="x")
        goal.transition("REVIEWED")
        for target in G.GOAL_STATUSES:
            self.assertFalse(goal.can(target))


class MotivationPromotionTest(unittest.TestCase):
    def test_intention_upgrades_to_goal(self):
        driver = G.GoalDriver(clock=lambda: T0)
        goal = driver.promote_motivation(
            {"label": "周末去爬山", "decision": "GO", "priority": 4})
        self.assertIsNotNone(goal)
        self.assertEqual(goal.title, "周末去爬山")
        self.assertEqual(goal.status, "FORMED")
        self.assertTrue(goal.is_open())

    def test_drop_only_produces_reason_not_action(self):
        driver = G.GoalDriver(clock=lambda: T0)
        goal = driver.promote_motivation(
            {"label": "买彩票", "decision": "DROP",
             "evaluation": {"plan_change_reason": "资金不足"}})
        self.assertIsNotNone(goal)
        self.assertEqual(goal.status, "ABANDONED")
        self.assertEqual(goal.failure_reason, "资金不足")
        # DROP 不产生行动机会
        self.assertEqual(driver.opportunities(now=T0), [])

    def test_label_required(self):
        driver = G.GoalDriver(clock=lambda: T0)
        self.assertIsNone(driver.promote_motivation({"label": ""}))


class OpportunityTest(unittest.TestCase):
    def test_open_goal_produces_opportunity(self):
        goal = G.Goal(title="t", source="USER_TASK", priority=4)
        opp = G.goal_to_opportunity(goal, now=T0)
        self.assertIsNotNone(opp)
        self.assertEqual(opp.kind, "goal")
        self.assertEqual(opp.tier, priority.TIER_CURRENT)  # USER_TASK→4
        self.assertEqual(opp.payload["goal_id"], goal.id)

    def test_promise_goal_uses_care_tier(self):
        goal = G.Goal(title="p", source="PROMISE")
        opp = G.goal_to_opportunity(goal, now=T0)
        self.assertEqual(opp.tier, priority.TIER_CARE)  # 承诺=关系层 3

    def test_immediate_horizon_bumps_tier(self):
        goal = G.Goal(title="x", source="INTEREST", horizon="IMMEDIATE")
        opp = G.goal_to_opportunity(goal, now=T0)
        # 即时目标上浮一层：主动层 5 → 4（不低于关系层 3）
        self.assertEqual(opp.tier, priority.TIER_PROACTIVE - 1)
        self.assertGreaterEqual(opp.tier, priority.TIER_CARE)

    def test_closed_goal_produces_nothing(self):
        goal = G.Goal(title="t")
        goal.transition("PLANNED")
        goal.transition("ACTING")
        goal.transition("ACHIEVED")
        self.assertIsNone(G.goal_to_opportunity(goal, now=T0))

    def test_deferred_not_yet_due_produces_nothing(self):
        goal = G.Goal(title="t")
        goal.transition("DEFERRED", deferred_until=T0 + 3600)
        self.assertIsNone(G.goal_to_opportunity(goal, now=T0))
        # 延期过了就产生
        self.assertIsNotNone(G.goal_to_opportunity(goal, now=T0 + 7200))

    def test_driver_opportunities_sorted_by_priority(self):
        driver = G.GoalDriver(clock=lambda: T0)
        driver.upsert(G.Goal(title="low", priority=1))
        driver.upsert(G.Goal(title="high", priority=5))
        opps = driver.opportunities(now=T0)
        self.assertEqual(len(opps), 2)
        self.assertEqual(opps[0].payload["goal_title"], "high")


class WorthFormingTest(unittest.TestCase):
    def test_duplicate_need_not_worth(self):
        driver = G.GoalDriver(clock=lambda: T0)
        need = {"title": "修水管", "source": "PROBLEM_FOUND"}
        self.assertTrue(driver.worth_forming(need)[0])
        driver.upsert(G.Goal(title="修水管", source="PROBLEM_FOUND"))
        worth, reason = driver.worth_forming(need)
        self.assertFalse(worth)
        self.assertIn("去重", reason)

    def test_attention_budget_caps_open_goals(self):
        driver = G.GoalDriver(clock=lambda: T0)
        for i in range(6):
            driver.upsert(G.Goal(title="g%d" % i, priority=4))
        worth, _ = driver.worth_forming(
            {"title": "新需求", "priority": 3, "deadline": T0 + 100},
            active_limit=6)
        self.assertFalse(worth)  # 已达上限且优先级不更高
        worth, _ = driver.worth_forming(
            {"title": "新需求", "priority": 5, "deadline": T0 + 100},
            active_limit=6)
        self.assertTrue(worth)

    def test_low_value_without_deadline_not_worth(self):
        driver = G.GoalDriver(clock=lambda: T0)
        worth, reason = driver.worth_forming(
            {"title": "随便想想", "priority": 1, "deadline": None,
             "success_criteria": ""})
        self.assertFalse(worth)

    def test_deadline_makes_it_worth(self):
        driver = G.GoalDriver(clock=lambda: T0)
        worth, _ = driver.worth_forming(
            {"title": "交报告", "priority": 2, "deadline": T0 + 3600})
        self.assertTrue(worth)


class DriverSyncTest(unittest.TestCase):
    def test_on_sync_called_fail_open(self):
        seen = []

        def _sync(op, payload):
            seen.append((op, payload.get("status")))

        driver = G.GoalDriver(clock=lambda: T0, on_sync=_sync)
        goal = driver.upsert(G.Goal(title="t"))
        driver.cancel(goal.id, "不需要了")
        self.assertEqual(seen[0], ("upsert", "FORMED"))
        self.assertEqual(seen[1], ("transition", "CANCELLED"))

    def test_sync_exception_does_not_block(self):
        def _boom(op, payload):
            raise RuntimeError("platform down")

        driver = G.GoalDriver(clock=lambda: T0, on_sync=_boom)
        goal = driver.upsert(G.Goal(title="t"))  # 不抛
        driver.cancel(goal.id, "x")
        self.assertEqual(goal.status, "CANCELLED")

    def test_record_outcome_failure_requires_reason(self):
        driver = G.GoalDriver(clock=lambda: T0)
        goal = driver.upsert(G.Goal(title="t"))
        goal.transition("PLANNED")
        goal.transition("ACTING")
        with self.assertRaises(G.GoalError):
            driver.record_outcome(goal.id, False)
        goal2 = driver.record_outcome(goal.id, False, failure_reason="没做成")
        self.assertEqual(goal2.status, "FAILED")


if __name__ == "__main__":
    unittest.main()