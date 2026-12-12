# -*- coding: utf-8 -*-
"""② 多场景连续运行联调：实时/自主/深度反思三模式交织跑通。

    python -m pytest tests/integration/test_three_modes_continuous.py -q

验收（蓝图②-09/T30/T31）：
- 三模式在同一时间线上连续运行（不是一次性演示）；
- 实时优先：实时触发到达 → 自主循环让位（interrupted）；
- 反思低频：间隔未到 → skipped（不是每轮都反思）；
- 安静时段：无外部输入也稳定运行（0 模型调用、状态连续演化）；
- 状态跨周期连续：经历 append-only、身份不变、无失败循环。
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
    MODE_AUTONOMOUS, MODE_REALTIME, MODE_REFLECTION, STATUS_COMPLETED,
    STATUS_INTERRUPTED, STATUS_SKIPPED,
)
from amo_core.integration import (  # noqa: E402
    AnomalyDetector, ConsistencyEvaluator, FakeClock, IntegrationHub,
    ScenarioRunner, ScenarioStep, daily_script, quiet_script,
)


def _hub(**kw):
    kw.setdefault("autonomy_interval", 60.0)
    kw.setdefault("reflection_interval", 300.0)
    return IntegrationHub(clock=kw.pop("clock", None) or FakeClock(), **kw)


class TestDailyContinuousRun(unittest.TestCase):
    """一天脚本：早间实时 → 白天自主心跳 → 晚间反思，连续跑完。"""

    def setUp(self):
        self.hub = _hub()
        # 预置承诺 → 自主/实时循环有真实目标可跑（目标驱动）
        self.hub.psyche.register_commitment(
            "周末陪墨辞烟看展览", to="u_mo",
            due=self.hub.clock() + 7200, now=self.hub.clock())
        self.detector = AnomalyDetector()
        self.evaluator = ConsistencyEvaluator(self.hub)
        self.runner = ScenarioRunner(self.hub, detector=self.detector,
                                     evaluator=self.evaluator)

    def test_daily_script_runs_continuous(self):
        res = self.runner.run(daily_script())
        self.assertTrue(res.ok, res.problems)
        # 三模式都有循环记录
        self.assertGreaterEqual(res.mode_counts.get(MODE_REALTIME, 0), 3)
        self.assertGreaterEqual(res.mode_counts.get(MODE_AUTONOMOUS, 0), 1)
        self.assertGreaterEqual(res.mode_counts.get(MODE_REFLECTION, 0), 2)
        # 自主循环真跑出过完成态（目标→计划→行动→观察）
        completed_auto = [c for c in res.cycles
                          if c["mode"] == MODE_AUTONOMOUS
                          and c["status"] == STATUS_COMPLETED]
        self.assertTrue(completed_auto)
        # 无失败循环；纯规则 0 模型调用
        self.assertEqual(res.status_counts.get("failed", 0), 0)
        self.assertEqual(res.model_calls_total, 0)
        # 无异常；一致性达标
        self.assertEqual(res.anomalies, [])
        self.assertTrue(res.consistency["ok"], res.consistency)
        # 反思产物真实产生
        self.assertTrue(self.hub.reflections)

    def test_state_continuous_across_cycles(self):
        res = self.runner.run(daily_script())
        first, last = res.state_first, res.state_last
        # 经历 append-only（只增不减）
        self.assertGreaterEqual(last["episodes"], first["episodes"])
        # 身份不变
        self.assertEqual(last["identity"], first["identity"])
        # 核心价值不变
        self.assertEqual(last["core_values"], first["core_values"])

    def test_two_hour_interleaved_run(self):
        """两小时交织：每 15 分钟一条实时消息 + 自主心跳 + 每小时反思。"""
        hub = _hub(autonomy_interval=120.0, reflection_interval=3600.0)
        script = []
        for i in range(8):
            script.append(ScenarioStep(
                MODE_REALTIME, at=i * 900.0, kind="USER_MESSAGE",
                payload={"umo": "u_mo", "text": "在干嘛呢%d" % i},
                label="msg%d" % i))
            script.append(ScenarioStep(
                MODE_AUTONOMOUS, at=i * 900.0 + 60.0, ticks=30,
                label="ticks%d" % i))
        script.append(ScenarioStep(MODE_REFLECTION, at=3600.0,
                                   label="refl_hour1"))
        script.append(ScenarioStep(MODE_REFLECTION, at=7200.0,
                                   label="refl_hour2"))
        res = ScenarioRunner(hub).run(script)
        self.assertTrue(res.ok, res.problems)
        self.assertEqual(res.status_counts.get("failed", 0), 0)
        # 反思低频：两小时最多 2 次（不是每个心跳都反思）
        self.assertLessEqual(res.mode_counts.get(MODE_REFLECTION, 0), 2)
        self.assertEqual(res.model_calls_total, 0)
        # 实时消息都真跑了
        self.assertGreaterEqual(res.mode_counts.get(MODE_REALTIME, 0), 8)


class TestRealtimePriority(unittest.TestCase):
    """实时优先：实时触发到达 → 自主循环让位。"""

    def test_autonomous_cycle_yields_to_realtime(self):
        hub = _hub()
        hub.interrupt_flag["raised"] = True
        cycle = hub.run_cycle(MODE_AUTONOMOUS)
        self.assertIsNotNone(cycle)
        self.assertEqual(cycle.status, STATUS_INTERRUPTED)
        self.assertEqual(cycle.skip_reason, "realtime_priority")
        # 让位标记被消费
        self.assertFalse(hub.interrupt_flag["raised"])

    def test_realtime_cycle_does_not_yield_to_itself(self):
        hub = _hub()
        hub.interrupt_flag["raised"] = True   # 已有实时触发在排队
        cycle = hub.realtime("USER_MESSAGE", umo="u_mo", text="在吗")
        # 实时循环自身不让位（它就是最高优先级）
        self.assertNotEqual(cycle.status, STATUS_INTERRUPTED)
        # 处理完恢复自主（标记清空）
        self.assertFalse(hub.interrupt_flag["raised"])

    def test_realtime_message_feeds_all_systems(self):
        hub = _hub()
        cycle = hub.realtime("USER_MESSAGE", umo="u_mo", text="周末有空吗")
        self.assertIsNotNone(cycle)
        # 消息进了统一事件日志（core/psyche/认知/总线都 reacted）
        kinds = [e.get("kind") for e in hub.events]
        self.assertIn("user_message", kinds)
        #  psyche 吸收了消息（经历/信任有变化）
        self.assertTrue(hub.core.state().episodes
                        or hub.core.state().trust)


class TestReflectionGate(unittest.TestCase):
    """深度反思低频闸：间隔未到 → skipped；到点 → 真跑。"""

    def test_reflection_low_frequency(self):
        hub = _hub(reflection_interval=300.0)
        c1 = hub.reflect()
        self.assertEqual(c1.status, STATUS_COMPLETED)
        self.assertTrue(hub.reflections)          # 产物真实产生
        c2 = hub.reflect()                        # 1 秒后再请求
        self.assertEqual(c2.status, STATUS_SKIPPED)
        self.assertEqual(c2.skip_reason, "reflection_too_soon")
        # 等过间隔 → 又能跑
        hub.clock.advance(301)
        c3 = hub.reflect()
        self.assertEqual(c3.status, STATUS_COMPLETED)
        self.assertGreaterEqual(len(hub.reflections), 2)

    def test_reflection_artifacts_are_auditable(self):
        hub = _hub()
        hub.reflect()
        refl = hub.reflections[-1]
        for key in ("reflection_id", "replayed_episodes", "lessons",
                    "goal_adjustments", "persona_inputs", "created_at"):
            self.assertIn(key, refl)


class TestQuietPeriod(unittest.TestCase):
    """安静时段：无外部输入也稳定连续运行。"""

    def test_quiet_script_stable(self):
        hub = _hub()
        det = AnomalyDetector()
        res = ScenarioRunner(hub, detector=det).run(quiet_script())
        self.assertTrue(res.ok, res.problems)
        self.assertEqual(res.model_calls_total, 0)
        self.assertEqual(res.status_counts.get("failed", 0), 0)
        # 安静 ≠ 自言自语：心跳是调度触发的自主模式，不产生空转异常
        self.assertEqual(res.anomalies, [])
        # 自主循环真跑了（心跳到期触发）
        self.assertGreaterEqual(len(res.cycles), 1)

    def test_state_evolves_slowly_without_input(self):
        hub = _hub()
        drives0 = dict(hub.core.state().drives)
        hub.clock.advance(3600)          # 一小时无输入
        hub.tick()
        hub.psyche.tick()
        drives1 = dict(hub.core.state().drives)
        # 动机随时间积压（未满足的代价）——状态在缓慢演化，不是冻结
        self.assertGreater(sum(drives1.values()), sum(drives0.values()))
        # 但身份纹丝不动
        self.assertEqual(hub.core.identity.status, "FOUNDATION")


if __name__ == "__main__":
    unittest.main()