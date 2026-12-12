# -*- coding: utf-8 -*-
"""① 系统间联动联调：统一数据层 + 记忆→情绪→判断→行动→经历→人格闭环。

    python -m pytest tests/integration/test_linkage_closed_loop.py -q

验收（蓝图①）：
- 九大系统共享同一 PsycheState（统一数据层，对象同一性）；
- 系统间通过事件和状态变化相互作用（cognition→psyche 同步、
  闭环→psyche 回写、core→psyche 吸收）；
- 闭环六跳真跑通：每一跳都有可观察的状态变化证据；
- 演化纪律：CORE 恒不变、GROWTH 漂移有界、反思产物恒为提案。
"""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from amo_core.integration import (  # noqa: E402
    ClosedLoopTrace, FakeClock, IntegrationHub, verify_closed_loop,
)
from amo_core.psyche import couplings as C  # noqa: E402


def _hub(**kw):
    kw.setdefault("autonomy_interval", 60.0)
    kw.setdefault("reflection_interval", 300.0)
    return IntegrationHub(clock=kw.pop("clock", None) or FakeClock(), **kw)


class TestUnifiedDataLayer(unittest.TestCase):
    """统一数据层：同一 PsycheState，系统间经事件/状态变化相互作用。"""

    def test_core_and_psyche_share_same_state_object(self):
        hub = _hub()
        self.assertIsNotNone(hub.core.state())
        self.assertIs(hub.core.state(), hub.psyche.state)

    def test_cognition_judgment_syncs_into_shared_state(self):
        hub = _hub()
        hub.cognition.judge("周末去哪", "墨辞烟想去看展览",
                            source_refs=["m1"], evidence_kind="memory",
                            confidence=0.7, stance=0.3)
        # 认知系统落的判断出现在同一份 PsycheState.judgments 里
        j = hub.core.state().judgments.get("周末去哪")
        self.assertIsNotNone(j)
        self.assertEqual(j["stance"], 0.3)

    def test_unified_ingest_feeds_psyche_and_cognition(self):
        hub = _hub()
        rec = hub.ingest("user_message", umo="u_mo", text="周末有空吗")
        self.assertTrue(rec.get("core", {}).get("ok"))
        self.assertIn("cognition", rec)          # 认知管线跑了
        self.assertNotIn("core_error", rec)
        self.assertNotIn("cognition_error", rec)
        # 事件进了统一日志与总线
        self.assertTrue(hub.events)
        self.assertTrue(hub.bus_log)

    def test_closed_loop_writes_back_to_same_state(self):
        hub = _hub()
        before_eps = len(hub.core.state().episodes)
        hub.loop.run({"kind": "整理房间", "source": "PROBLEM_FOUND",
                      "title": "整理房间", "umo": "u_mo"})
        # 闭环第⑩步经历回写落在同一状态对象上
        self.assertGreater(len(hub.core.state().episodes), before_eps)


class TestClosedLoopHops(unittest.TestCase):
    """闭环六跳：每跳真实状态变化 + 证据。"""

    def setUp(self):
        self.hub = _hub()
        self.trace = ClosedLoopTrace(self.hub)

    def test_hop_memory_to_emotion(self):
        hop = self.trace.hop_memory_to_emotion()
        self.assertTrue(hop["changed"], hop)
        self.assertGreater(hop["after"]["valence"], hop["before"]["valence"])

    def test_hop_emotion_to_judgment_contrast(self):
        # 先有点心情，再落判断
        self.trace.hop_memory_to_emotion()
        hop = self.trace.hop_emotion_to_judgment()
        self.assertTrue(hop["changed"], hop)
        ev = hop["evidence"]
        # 同一判断输入 × 不同内部状态 → 不同输出（心理验收口径）
        self.assertNotEqual(ev["mood_bias_high"]["stance"],
                            ev["mood_bias_low"]["stance"])
        # 判断带来源/可信度（元认知），且同步进了 psyche
        self.assertIn("周末去哪", self.hub.core.state().judgments)

    def test_hop_judgment_to_action(self):
        hop = self.trace.hop_judgment_to_action()
        self.assertTrue(hop["changed"], hop)
        kinds = [p["kind"] for p in hop["evidence"]["proposals"]]
        self.assertTrue("voice_stance" in kinds or "fulfill_commitment" in kinds)

    def test_hop_action_gated_and_completed(self):
        hop = self.trace.hop_action()
        self.assertTrue(hop["changed"], hop)
        ev = hop["evidence"]
        self.assertTrue(ev["loop_completed"])
        self.assertGreaterEqual(ev["gate_checks"], 2)   # 每步都过了闸
        # 行为记忆：只有完成才写
        self.assertTrue(getattr(self.hub.behavior_memory, "entries", []))

    def test_hop_experience_success_and_failure(self):
        ok_hop = self.trace.hop_experience(fail=False)
        self.assertTrue(ok_hop["changed"], ok_hop)
        fail_hop = self.trace.hop_experience(fail=True)
        self.assertTrue(fail_hop["changed"], fail_hop)
        # 失败路径：教训入库
        self.assertGreater(len(self.hub.core.state().lessons), 0)

    def test_hop_personality_discipline(self):
        hop = self.trace.hop_personality(failures=3)
        self.assertTrue(hop["changed"], hop)
        ev = hop["evidence"]
        self.assertGreater(ev["trait_drift"].get("caution", 0.0), 0.0)
        self.assertTrue(ev["bounded"])
        self.assertTrue(ev["core_stable"])
        self.assertFalse(ev["persona_inputs_applied"])  # 提案不生效

    def test_full_closed_loop_verifies(self):
        ok, report = verify_closed_loop(self.hub)
        self.assertTrue(ok, report)
        for hop in ("memory", "emotion", "judgment", "action",
                    "experience", "personality"):
            self.assertIn(hop, report["hops"])
            self.assertTrue(report["hops"][hop]["changed"],
                            "%s hop not changed" % hop)
        inv = report["invariants"]
        self.assertTrue(inv["all_hops_changed"])
        self.assertTrue(inv["core_unchanged"])
        self.assertTrue(inv["drift_bounded"])
        self.assertTrue(inv["reflection_proposal_only"])


class TestEvolutionDiscipline(unittest.TestCase):
    """人格演化纪律：单次事件不改核心；证据累积只产生有界慢漂移。"""

    def test_single_event_never_changes_core(self):
        hub = _hub()
        before = hub.core.identity.snapshot()
        values_before = list(before["values"])
        # 一次强烈的负面经历
        hub.psyche.note_outcome("goal_loop", False, umo="u_mo",
                                topic="重要约定", note="放鸽子",
                                lesson="要守时")
        after = hub.core.identity.snapshot()
        self.assertEqual(after, before)              # 身份恒不变
        self.assertEqual(list(after["values"]), values_before)
        self.assertEqual(hub.core.identity.status, "FOUNDATION")

    def test_repeated_evidence_causes_bounded_drift(self):
        hub = _hub()
        traits0 = dict(hub.core.state().traits)
        for i in range(5):
            hub.psyche.note_outcome("goal_loop", False, umo="u_mo",
                                    topic="t%d" % i, note="失败",
                                    lesson="教训")
        traits1 = dict(hub.core.state().traits)
        drift = traits1["caution"] - traits0["caution"]
        # 每次小步（trait_drift_step），5 次累积有界
        self.assertGreater(drift, 0.0)
        self.assertLessEqual(drift,
                             C.COUPLING["trait_drift_step"] * 5 + 1e-9)

    def test_reflection_persona_inputs_are_proposals(self):
        hub = _hub()
        hub.psyche.note_outcome("goal_loop", False, umo="u_mo",
                                topic="t", note="失败", lesson="教训")
        traits_before = dict(hub.core.state().traits)
        refl = hub.reflection.run(force=True)
        self.assertIsNotNone(refl)
        self.assertIn("persona_inputs", refl)
        # 反思产物不直接生效（提案语义）
        self.assertEqual(dict(hub.core.state().traits), traits_before)


if __name__ == "__main__":
    unittest.main()