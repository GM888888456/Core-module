# -*- coding: utf-8 -*-
"""⑤ 运行成本优化联调：轻量调度器，不每秒调模型。

    python -m pytest tests/integration/test_cost_lightweight.py -q

验收（蓝图②-09/T31 + ④模型路由纪律）：
- 纯规则轮次 0 模型调用（缺省无模型钩子 → 恒 0）；
- 模拟 1 小时逐秒 tick：0 模型调用（调度器 tick 纯规则）；
- 模型钩子注入后：只在 DECIDING/REFLECTING 档消费，且预算封顶；
- 实时事件路由是规则可决的（route 档，0 模型调用）；
- 预算语义：规则工作不占预算；超预算拒绝消费（剩余工作留下轮）。
"""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from amo_core.autonomy.cycle import (  # noqa: E402
    MODE_AUTONOMOUS, MODE_REFLECTION,
)
from amo_core.autonomy.scheduler import needs_model  # noqa: E402
from amo_core.integration import (  # noqa: E402
    CostMeter, FakeClock, IntegrationHub, ScenarioRunner, budget_discipline,
    daily_script, verify_lightweight,
)


def _hub(**kw):
    kw.setdefault("autonomy_interval", 60.0)
    kw.setdefault("reflection_interval", 300.0)
    return IntegrationHub(clock=kw.pop("clock", None) or FakeClock(), **kw)


class TestRuleOnlyZeroModelCalls(unittest.TestCase):
    def test_daily_scenario_zero_model_calls(self):
        hub = _hub()
        hub.psyche.register_commitment("周末陪墨辞烟看展览", to="u_mo",
                                       due=hub.clock() + 7200,
                                       now=hub.clock())
        res = ScenarioRunner(hub).run(daily_script())
        self.assertTrue(res.ok, res.problems)
        self.assertEqual(res.model_calls_total, 0)
        meter = CostMeter(hub)
        rep = meter.report()
        self.assertEqual(rep["model_calls_total"], 0)
        self.assertFalse(rep["model_hooks"]["model_planner"])
        self.assertFalse(rep["model_hooks"]["model_reflector"])
        ok, _rep = meter.assert_lightweight()   # 缺省上限 0
        self.assertTrue(ok)

    def test_one_hour_of_ticks_no_model(self):
        """不每秒调模型：1 小时逐秒 tick（60 次心跳）→ 0 模型调用。"""
        hub = _hub(autonomy_interval=60.0)
        ok, details = verify_lightweight(hub, simulated_seconds=3600,
                                         tick_seconds=1.0)
        self.assertTrue(ok, details)
        self.assertEqual(details["ticks"], 3600)
        self.assertGreaterEqual(details["autonomous_cycles"], 30)
        self.assertEqual(details["model_calls"], 0)
        self.assertFalse(details["model_hooks_present"])
        # 纯规则 tick 不消费预算
        self.assertEqual(details["budget_after"]["used"],
                         details["budget_before"]["used"])

    def test_realtime_routing_needs_no_model(self):
        hub = _hub()
        items = hub.scheduler.notify_event("USER_MESSAGE", {"text": "hi"})
        self.assertTrue(items)
        self.assertTrue(all(not i.uses_model for i in items))
        # 规则项直接执行；模型项才留给编排器（此处为空）
        self.assertEqual(hub.scheduler.run_rule_items(items), [])
        self.assertEqual(needs_model("route"), "NONE")


class TestModelHooksDiscipline(unittest.TestCase):
    def test_rule_round_zero_calls_hook_round_one(self):
        calls = {"n": 0}

        def planner(goal):
            calls["n"] += 1
            return {"steps": [{"action": "plan_internal"}]}

        hub = _hub(model_planner=planner)
        # 纯规则轮次（无需求 → 无目标）：0 模型调用，钩子不被碰
        c1 = hub.run_cycle(MODE_AUTONOMOUS)
        self.assertEqual(c1.model_calls, 0)
        self.assertEqual(calls["n"], 0)
        # 有目标轮次：规划档调模型并计数
        hub.psyche.register_commitment("陪看展览", to="u_mo",
                                       due=hub.clock() + 600,
                                       now=hub.clock())
        c2 = hub.run_cycle(MODE_AUTONOMOUS)
        self.assertEqual(calls["n"], 1)
        self.assertEqual(c2.model_calls, 1)
        self.assertLessEqual(c2.model_calls, c2.model_budget)

    def test_budget_caps_model_calls_per_cycle(self):
        """预算封顶：limit=1 时第二轮模型档被挡（剩余工作留下轮）。"""
        reflect_calls = {"n": 0}

        def planner(goal):
            return {"steps": [{"action": "plan_internal"}]}

        def reflector(cycle):
            reflect_calls["n"] += 1
            return None

        hub = _hub(budget_limit=1, model_planner=planner,
                   model_reflector=reflector)
        hub.psyche.register_commitment("陪看展览", to="u_mo",
                                       due=hub.clock() + 600,
                                       now=hub.clock())
        cycle = hub.reflect()   # 反思模式：DECIDING(PLAN) + REFLECTING(REFLECT)
        # 预算 1：规划档消费后反思档被挡 → 模型调用恰 1 次
        self.assertEqual(cycle.model_calls, 1)
        self.assertEqual(reflect_calls["n"], 0)   # 模型反思档未消费
        self.assertTrue(cycle.reflection)          # 规则反思兜底仍产出

    def test_budget_semantics(self):
        ok, details = budget_discipline()
        self.assertTrue(ok, details)
        self.assertEqual(details["calls"], ["PLAN", "REFLECT"])
        self.assertEqual(details["used"], 2)


class TestCostReport(unittest.TestCase):
    def test_report_structure_and_mode_breakdown(self):
        hub = _hub()
        hub.psyche.register_commitment("陪看展览", to="u_mo",
                                       due=hub.clock() + 600,
                                       now=hub.clock())
        hub.run_cycle(MODE_AUTONOMOUS)
        hub.run_cycle(MODE_REFLECTION)
        rep = CostMeter(hub).report()
        for key in ("cycles", "model_calls_total", "model_calls_per_cycle",
                    "rule_cycles", "rule_ratio", "by_mode", "model_hooks",
                    "budget", "scheduler_stats"):
            self.assertIn(key, rep)
        self.assertEqual(rep["cycles"], 2)
        self.assertEqual(rep["model_calls_total"], 0)
        self.assertIn(MODE_AUTONOMOUS, rep["by_mode"])
        self.assertIn(MODE_REFLECTION, rep["by_mode"])

    def test_platform_sync_fail_open(self):
        # 数据平台不在（未配置）→ fail-open，不影响任何运行
        hub = _hub()
        self.assertFalse(hub.platform.enabled)
        hub.ingest("user_message", umo="u_mo", text="在吗")
        hub.run_cycle(MODE_AUTONOMOUS)
        self.assertEqual(hub.report()["model_calls_total"], 0)


if __name__ == "__main__":
    unittest.main()