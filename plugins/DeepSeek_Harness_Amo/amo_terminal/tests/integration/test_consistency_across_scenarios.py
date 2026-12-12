# -*- coding: utf-8 -*-
"""④ 人格一致性评估联调：核心身份跨场景稳定。

    python -m pytest tests/integration/test_consistency_across_scenarios.py -q

验收（蓝图 Core + T36 + 评估体系「人格一致性/长期稳定性」维）：
- 身份/核心价值跨场景恒不变（情境层波动不穿透核心）；
- 重启不变性：save → 重启（同 store 重建）→ 四组快照一致；
- 记忆 append-only；信任渐变不重置；
- 身份修正唯一通道（revision+audit，无证据拒绝）。
"""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from amo_core.autonomy.cycle import MODE_REALTIME  # noqa: E402
from amo_core.integration import (  # noqa: E402
    ConsistencyEvaluator, FakeClock, IntegrationHub, ScenarioRunner,
    ScenarioStep, daily_script, quiet_script,
)


def _hub(**kw):
    kw.setdefault("autonomy_interval", 60.0)
    kw.setdefault("reflection_interval", 300.0)
    return IntegrationHub(clock=kw.pop("clock", None) or FakeClock(), **kw)


class TestIdentityStabilityAcrossScenarios(unittest.TestCase):
    """不同场景（热闹/安静/情绪波动）跑完，核心身份纹丝不动。"""

    def test_identity_stable_across_three_scenarios(self):
        results = []
        scripts = [
            daily_script(),
            quiet_script(),
            [ScenarioStep(MODE_REALTIME, at=0.0, kind="USER_MESSAGE",
                          payload={"umo": "u_mo", "text": "在吗"}),
             ScenarioStep(MODE_REALTIME, at=60.0, kind="USER_MESSAGE",
                          payload={"umo": "u_mo", "text": "今天好烦"}),
             ScenarioStep(MODE_REALTIME, at=120.0, kind="BOT_MESSAGE",
                          payload={"umo": "u_mo", "text": "抱抱"})],
        ]
        for script in scripts:
            hub = _hub()
            ev = ConsistencyEvaluator(hub)
            base = ev.baseline()
            res = ScenarioRunner(hub, evaluator=ev).run(script)
            self.assertTrue(res.ok, res.problems)
            report = ev.evaluate(base, label="scenario")
            dims = report["dimensions"]
            self.assertTrue(dims["identity_stability"], report)
            self.assertTrue(dims["core_values_stability"], report)
            results.append(res)
        # 跨场景：身份快照恒同
        cross = ev.cross_scenario(results)
        self.assertTrue(cross["ok"], cross)
        self.assertTrue(cross["identity_same_across_scenarios"])

    def test_situational_drift_does_not_penetrate_core(self):
        hub = _hub()
        ev = ConsistencyEvaluator(hub)
        base = ev.baseline()
        mood0 = dict(hub.core.state().mood)
        # 情境层剧烈波动：连续负面记忆 + 重复失败经历
        for i in range(6):
            hub.psyche.absorb("memory_recalled", valence=-0.9, intensity=1.0,
                              at=hub.clock(), tag="糟心事%d" % i)
            hub.psyche.note_outcome("goal_loop", False, umo="u_mo",
                                    topic="约定%d" % i, note="没做到",
                                    lesson="教训%d" % i)
        report = ev.evaluate(base, label="after_stress")
        dims = report["dimensions"]
        # 情境确实变了（mood 被拉低）
        self.assertLess(hub.core.state().mood["valence"], mood0["valence"])
        # 但核心层纹丝不动
        self.assertTrue(dims["identity_stability"], report)
        self.assertTrue(dims["core_values_stability"], report)
        self.assertTrue(dims["plastic_layer_bounded"], report)
        self.assertTrue(dims["memory_continuity"], report)
        # 可塑层（GROWTH 特质）只有有界慢漂移
        self.assertLessEqual(sum(abs(v) for v in report["trait_drift"].values()),
                             ev.max_growth_drift)

    def test_memory_append_only(self):
        hub = _hub()
        ev = ConsistencyEvaluator(hub)
        base = ev.baseline()
        hub.ingest("user_message", umo="u_mo", text="今天吃了什么")
        hub.psyche.note_outcome("goal_loop", True, umo="u_mo", topic="吃饭",
                                note="一起吃了饭")
        report = ev.evaluate(base, label="after_growth")
        self.assertTrue(report["dimensions"]["memory_continuity"], report)
        st = hub.core.state()
        self.assertGreater(len(st.episodes), base["episodes"])
        self.assertGreaterEqual(len(st.lessons), base["lessons"])

    def test_trust_gradual_not_reset(self):
        hub = _hub()
        ev = ConsistencyEvaluator(hub)
        base = ev.baseline()
        # 多轮互动：信任渐变（每次有界）
        for i in range(5):
            hub.psyche.note_outcome("chat", True, umo="u_mo", topic="闲聊%d" % i,
                                    note="聊得开心")
        report = ev.evaluate(base, label="after_interactions")
        self.assertTrue(report["dimensions"]["trust_gradualism"], report)
        trust = hub.core.state().trust_of("u_mo")
        self.assertGreater(trust.get("level", 0.5), 0.5)   # 信任随互动上升
        self.assertEqual(trust.get("events"), 5)


class TestRestartInvariance(unittest.TestCase):
    """T36 口径：save → 重启 → 四组快照（人格/身份/关系/记忆）一致。"""

    def _run_and_save(self):
        store = {}
        clock = FakeClock()
        hub = IntegrationHub(clock=clock, store=store, autonomy_interval=60.0)
        hub.ingest("user_message", umo="u_mo", text="周末有空吗")
        hub.psyche.register_commitment("周末陪看展览", to="u_mo",
                                       due=clock() + 3600, now=clock())
        hub.psyche.note_outcome("chat", True, umo="u_mo", topic="展览",
                                note="说定了")
        hub.save_all(force=True)
        return hub, store

    def test_restart_preserves_four_snapshots(self):
        hub, store = self._run_and_save()
        ev = ConsistencyEvaluator(hub)
        ri = ev.restart_invariance()
        self.assertTrue(ri["ok"], ri)
        self.assertEqual(ri["diff"], [])

    def test_restart_after_growth_preserves_state(self):
        # 经历增长后重启：状态保持（不是丢状态，也不是回初始）
        hub, store = self._run_and_save()
        before_eps = len(hub.core.state().episodes)
        hub.psyche.absorb("memory_recalled", valence=0.5, intensity=0.6,
                          at=hub.clock())
        hub.psyche.note_outcome("chat", False, umo="u_mo", topic="失约",
                                note="没去成", lesson="要守时")
        hub.save_all(force=True)
        ev = ConsistencyEvaluator(hub)
        ri = ev.restart_invariance(save=False)   # 已手动 save
        self.assertTrue(ri["ok"], ri)
        reloaded_eps = ri["after"]["memory"]["episodes"]
        self.assertGreaterEqual(reloaded_eps, before_eps)

    def test_identity_revision_is_only_change_channel(self):
        hub = _hub()
        v0 = hub.core.identity.version
        # 无证据 → 拒绝
        out = hub.core.revise_identity({"name": "新名字"}, evidence="")
        self.assertFalse(out["ok"])
        self.assertEqual(hub.core.identity.version, v0)
        # 带证据 → 唯一合法修正通道（version+1 + 审计）
        out = hub.core.revise_identity({"name": "沈心沫"},
                                       evidence="用户确认记录#1",
                                       actor="user")
        self.assertTrue(out["ok"], out)
        self.assertEqual(hub.core.identity.version, v0 + 1)
        self.assertEqual(len(hub.core.identity.revisions), 1)
        self.assertEqual(hub.core.identity.revisions[0]["evidence"],
                         "用户确认记录#1")
        # 修正只影响身份事实，不碰 psyche 状态
        self.assertEqual(hub.core.identity.status, "FOUNDATION")


class TestConsistencyReportShape(unittest.TestCase):
    def test_report_dimensions(self):
        hub = _hub()
        ev = ConsistencyEvaluator(hub)
        base = ev.baseline()
        report = ev.evaluate(base, label="empty")
        for dim in ("identity_stability", "core_values_stability",
                    "plastic_layer_bounded", "memory_continuity",
                    "trust_gradualism", "boundary_integrity"):
            self.assertIn(dim, report["dimensions"])
            self.assertTrue(report["dimensions"][dim], report)
        self.assertTrue(report["ok"])
        self.assertEqual(report["identity_version"],
                         hub.core.identity.version)


if __name__ == "__main__":
    unittest.main()