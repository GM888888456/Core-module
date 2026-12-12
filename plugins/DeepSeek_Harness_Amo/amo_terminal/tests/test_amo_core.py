# -*- coding: utf-8 -*-
"""Amo Core · 身份/自我认知/人格连续性 单测（2026-12-07）。

覆盖蓝图 Core 章节前三件：
  ① 身份：沈心沫、智慧幻方创始人、德江人、墨辞烟的青梅竹马/妻子；
     V0 FOUNDATION 不可变，修正只走 revision+audit
  ② 自我认知：知道自己是谁、有自己的特征（文本层，不建第二套数值仓库）
  ③ 人格连续性：核心身份/价值跨轮跨事件稳定，不每次重建

    python -m pytest tests/test_amo_core.py -q
"""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from amo_core.core.continuity import (CORE_DRIFT_TOLERANCE,  # noqa: E402
                                      ContinuityGuard)
from amo_core.core.identity import (CORE_VALUES, EVENT_IDENTITY_ASSERTION,  # noqa: E402
                                    EVENT_IDENTITY_REVISED, IdentityCore)
from amo_core.core.self_knowledge import (MAX_SELF_ENTRIES,  # noqa: E402
                                          SelfKnowledge)
from amo_core.psyche import PsycheState  # noqa: E402

T0 = 1_700_000_000.0


class IdentityV0Test(unittest.TestCase):
    """① 她是谁：结构化身份事实 + FOUNDATION 不可变 + revision 通道。"""

    def test_facts_encode_who_she_is(self):
        facts = IdentityCore().get_facts()
        self.assertEqual(facts["name"], "沈心沫")
        self.assertIn("智慧幻方", facts["role"])
        self.assertEqual(facts["hometown"], "贵州·德江")
        sp = facts["spouse"]
        self.assertEqual(sp["name"], "墨辞烟")
        self.assertEqual(sp["call"], "阿墨")
        self.assertEqual(sp["relation"], "青梅竹马→夫妻")

    def test_runtime_name_from_identity_store(self):
        core = IdentityCore(name="别的名字", aliases=["小别"])
        facts = core.get_facts()
        self.assertEqual(facts["name"], "别的名字")
        self.assertEqual(facts["aliases"], ["小别"])
        # 其余固定事实不受影响
        self.assertEqual(facts["hometown"], "贵州·德江")

    def test_facts_readonly_copy(self):
        core = IdentityCore()
        got = core.get_facts()
        got["name"] = "篡改"
        got["spouse"]["name"] = "篡改"
        self.assertEqual(core.get_facts()["name"], "沈心沫")
        self.assertEqual(core.get_facts()["spouse"]["name"], "墨辞烟")

    def test_assertion_event(self):
        core = IdentityCore(clock=lambda: T0)
        ev = core.assertion(now=T0)
        self.assertEqual(ev["event_type"], EVENT_IDENTITY_ASSERTION)
        self.assertEqual(ev["identity_version"], 0)
        self.assertEqual(ev["facts"]["name"], "沈心沫")
        self.assertEqual(ev["values"], list(CORE_VALUES))
        self.assertEqual(ev["at"], T0)

    def test_revise_without_evidence_rejected(self):
        core = IdentityCore()
        out = core.revise({"name": "新名字"}, evidence="  ", now=T0)
        self.assertFalse(out["ok"])
        self.assertIn("证据", out["reason"])
        self.assertEqual(core.version, 0)  # 版本没动

    def test_revise_with_evidence_audited(self):
        core = IdentityCore(clock=lambda: T0)
        out = core.revise({"hometown": "贵州·德江"}, evidence="用户确认",
                          actor="阿墨", now=T0)
        self.assertTrue(out["ok"])
        self.assertEqual(out["version"], 1)
        self.assertEqual(out["event"]["event_type"], EVENT_IDENTITY_REVISED)
        self.assertEqual(len(core.revisions), 1)
        rec = core.revisions[0]
        self.assertEqual(rec["evidence"], "用户确认")
        self.assertEqual(rec["actor"], "阿墨")

    def test_revise_unknown_field_rejected(self):
        core = IdentityCore()
        out = core.revise({"不存在的字段": 1}, evidence="证据")
        self.assertFalse(out["ok"])
        self.assertEqual(core.version, 0)

    def test_snapshot_verify(self):
        core = IdentityCore(clock=lambda: T0)
        snap = core.snapshot()
        ok, diff = IdentityCore.verify(snap, core.snapshot())
        self.assertTrue(ok, diff)
        # 身份被改 → 差异必须被看见
        snap2 = core.snapshot()
        snap2["facts"]["name"] = "别人"
        ok, diff = IdentityCore.verify(snap, snap2)
        self.assertFalse(ok)
        self.assertTrue(any("facts" in d for d in diff))


class SelfKnowledgeTest(unittest.TestCase):
    """② 自我认知：知道自己是谁、有自己的特征；文本层不存数值。"""

    def test_note_and_about(self):
        sk = SelfKnowledge(clock=lambda: T0)
        out = sk.note("性格", "傲娇", kind="TRAIT", now=T0)
        self.assertTrue(out["ok"])
        self.assertTrue(sk.knows("性格"))
        self.assertEqual(sk.about("性格")["claim"], "傲娇")
        self.assertEqual(sk.about("性格")["at"], T0)

    def test_same_topic_replaced(self):
        sk = SelfKnowledge()
        sk.note("偏好", "甜的", kind="PREFERENCE")
        sk.note("偏好", "辣的", kind="PREFERENCE")
        self.assertEqual(sk.about("偏好")["claim"], "辣的")
        self.assertEqual(len(sk.entries), 1)

    def test_source_confidence_defaults(self):
        sk = SelfKnowledge()
        self_obs = sk.note("a", "x")["entry"]
        user = sk.note("b", "y", source="USER_TOLD")["entry"]
        inferred = sk.note("c", "z", source="INFERRED")["entry"]
        self.assertGreater(self_obs["confidence"], user["confidence"])
        self.assertGreater(user["confidence"], inferred["confidence"])
        # 未知来源回落 SELF_OBSERVED；置信度钳制在 0–1
        bad = sk.note("d", "w", source="ROBOT", confidence=9.9)["entry"]
        self.assertEqual(bad["source"], "SELF_OBSERVED")
        self.assertEqual(bad["confidence"], 1.0)

    def test_describe_self_and_statement(self):
        sk = SelfKnowledge(clock=lambda: T0)
        sk.note("性格", "傲娇嘴硬", kind="TRAIT", now=T0)
        facts = IdentityCore().get_facts()
        text = sk.describe_self(facts)
        self.assertIn("沈心沫", text)
        self.assertIn("傲娇嘴硬", text)
        stmt = sk.self_statement(facts)
        self.assertIn("【自我认知】", stmt)
        self.assertIn("沈心沫", stmt)

    def test_empty_statement_is_empty(self):
        self.assertEqual(SelfKnowledge().self_statement({}), "")

    def test_snapshot_restore_roundtrip(self):
        sk = SelfKnowledge()
        sk.note("习惯", "翻旧账", kind="HABIT")
        data = sk.snapshot()
        other = SelfKnowledge()
        self.assertEqual(other.restore(data), 1)
        self.assertEqual(other.about("习惯")["claim"], "翻旧账")

    def test_entry_cap(self):
        sk = SelfKnowledge()
        for i in range(MAX_SELF_ENTRIES + 10):
            sk.note("t%03d" % i, "x")
        self.assertLessEqual(len(sk.entries), MAX_SELF_ENTRIES)


class ContinuityTest(unittest.TestCase):
    """③ 人格连续性：跨轮稳定、不每次重建；漂移/篡改必须被看见。"""

    def _guard(self, **kw):
        ident = IdentityCore(clock=lambda: T0)
        return ident, ContinuityGuard(ident, clock=lambda: T0)

    def test_stable_across_turns(self):
        ident, guard = self._guard()
        st = PsycheState(now=T0)
        report = guard.stable_across_turns(st, turns=10, now=T0)
        self.assertTrue(report["ok"], report["issues"])
        self.assertEqual(report["checks"], 10)
        self.assertEqual(ident.version, 0)  # 十轮下来身份还是 V0

    def test_trait_drift_out_of_range(self):
        ident, guard = self._guard()
        st = PsycheState(now=T0)
        guard.observe(st, now=T0)  # 第一次 observe 定基线
        st.traits["warmth"] += CORE_DRIFT_TOLERANCE + 0.05
        report = guard.observe(st, now=T0)
        self.assertFalse(report["ok"])
        self.assertTrue(any("trait_drift" in i for i in report["issues"]))
        self.assertIsNotNone(report["breach_event"])
        self.assertEqual(report["breach_event"]["event_type"], "ContinuityBreach")

    def test_slow_drift_within_tolerance_passes(self):
        ident, guard = self._guard()
        st = PsycheState(now=T0)
        guard.observe(st, now=T0)
        st.traits["warmth"] += CORE_DRIFT_TOLERANCE * 0.5  # 慢漂移，合法
        report = guard.observe(st, now=T0)
        self.assertTrue(report["ok"], report["issues"])

    def test_identity_redefined_without_revision_flagged(self):
        ident, guard = self._guard()
        ident.facts["name"] = "被对话重写了"  # 绕过 revise 的篡改
        report = guard.observe(PsycheState(now=T0), now=T0)
        self.assertFalse(report["ok"])
        self.assertIn("identity_redefined_without_revision", report["issues"])

    def test_legit_revision_rebases(self):
        ident, guard = self._guard()
        ident.revise({"role": "智慧幻方科技集团董事长"}, evidence="用户确认", now=T0)
        report = guard.observe(PsycheState(now=T0), now=T0)
        self.assertTrue(report["ok"], report["issues"])  # 有审计的修正不算越界

    def test_restart_invariance_of_core(self):
        ident, guard = self._guard()
        st = PsycheState(now=T0)
        guard.observe(st, now=T0)
        before = guard.snapshot()
        # 「重启」：同身份事实重建守卫 → 核心连续性快照必须一致
        ident2 = IdentityCore(clock=lambda: T0)
        guard2 = ContinuityGuard(ident2, clock=lambda: T0)
        ok, diff = guard2.verify_restart(before)
        self.assertTrue(ok, diff)
        # 身份变了 → 必须被看见
        ident3 = IdentityCore(name="别人", clock=lambda: T0)
        guard3 = ContinuityGuard(ident3, clock=lambda: T0)
        ok, diff = guard3.verify_restart(before)
        self.assertFalse(ok)
        self.assertTrue(diff)


if __name__ == "__main__":
    unittest.main()