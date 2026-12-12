# -*- coding: utf-8 -*-
"""认知系统单测（2026-12-07，蓝图 B1「01 认知」）。

覆盖六子能力 + 接线 + 兼容：
  A. ① 感知输入（四类来源归一/未知类型兜底）
  B. ② 注意力分配（硬信号打分/确定性/重复衰减）
  C. ③ 信息理解（人物/意图/事件/因果）
  D. ④ 推理（分析/比较/预测/判断草稿）
  E. ⑤ 元认知（来源/可信度/不确定性；hits=0 说「记不清」；推测不升事实）
  F. ⑥ 认知修正（CONFIRMED/REVISED 留痕；无证据反证被拒）
  G. 接线（fact_guard 两层出口检查；psyche 同步 fail-open）
  H. 兼容（fact_guard 既有经历闸行为不变）

    python -m pytest tests/test_cognition_system.py -q
"""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from amo_core.cognition import (  # noqa: E402
    CognitionEngine, attention, correction, metacognition, perception,
    reasoning, understanding)
from amo_core import fact_guard  # noqa: E402

T0 = 1_700_000_000.0


def make_engine(**kw):
    kw.setdefault("clock", lambda: T0)
    return CognitionEngine(**kw)


class FakePsyche:
    def __init__(self, fail=False):
        self.calls = []
        self.fail = fail

    def form_judgment(self, topic, stance, *, confidence=0.5, basis="",
                      note="", now=None):
        if self.fail:
            raise RuntimeError("psyche down")
        self.calls.append({"topic": topic, "stance": stance,
                           "confidence": confidence, "basis": basis})
        return {}


# --- A. ① 感知输入 -----------------------------------------------------------

class PerceptionTest(unittest.TestCase):
    def test_four_kinds_normalize(self):
        for kind, want in (("user_message", "dialogue"),
                           ("scene_changed", "environment"),
                           ("reminder", "schedule"),
                           ("notification", "system")):
            p = perception.perceive(kind, source="test", at=T0)
            self.assertEqual(p["kind"], want)
            self.assertTrue(p["normalized"])

    def test_source_preserved(self):
        p = perception.perceive("dialogue", source="qq:123", at=T0)
        self.assertEqual(p["source"], "qq:123")

    def test_unknown_kind_falls_back_to_system_flagged(self):
        p = perception.perceive("weird_kind_xyz", at=T0)
        self.assertEqual(p["kind"], "system")
        self.assertFalse(p["normalized"])


# --- B. ② 注意力分配 ---------------------------------------------------------

class AttentionTest(unittest.TestCase):
    def test_direct_address_scores_higher_than_plain(self):
        plain = perception.perceive("dialogue", text="随便说点什么", at=T0)
        named = perception.perceive("dialogue", text="小明 你在干嘛", at=T0)
        s1 = attention.score(plain, known_names=["小明"])
        s2 = attention.score(named, known_names=["小明"])
        self.assertGreater(s2["score"], s1["score"])
        self.assertIn("direct_address", s2["signals"])

    def test_deterministic(self):
        p = perception.perceive("dialogue", text="我累了想抱抱", at=T0)
        a = attention.score(p)
        b = attention.score(p)
        self.assertEqual(a["score"], b["score"])
        self.assertEqual(a["level"], b["level"])

    def test_repeated_spam_decays_to_ignore(self):
        p = perception.perceive("dialogue", text="在吗在吗在吗", at=T0)
        first = attention.score(p)
        second = attention.score(p, recent_texts=["在吗在吗在吗"])
        self.assertLess(second["score"], first["score"])
        self.assertEqual(second["level"], attention.LEVEL_IGNORE)

    def test_schedule_urgency_beats_plain_dialogue(self):
        sch = attention.score(perception.perceive("schedule", text="提醒 别迟到了", at=T0))
        dia = attention.score(perception.perceive("dialogue", text="嗯嗯", at=T0))
        self.assertGreater(sch["score"], dia["score"])


# --- C. ③ 信息理解 -----------------------------------------------------------

class UnderstandingTest(unittest.TestCase):
    def test_persons_known_and_pronouns(self):
        u = understanding.understand(
            {"text": "小明说他累了", "source": "t"}, known_names=["小明"])
        names = [p["name"] for p in u["persons"]]
        self.assertIn("小明", names)
        self.assertIn("他", names)

    def test_intent_question(self):
        self.assertEqual(understanding.detect_intent("今天吃什么呢？"),
                         understanding.INTENT_QUESTION)

    def test_intent_complaint(self):
        self.assertEqual(understanding.detect_intent("我好烦啊"),
                         understanding.INTENT_COMPLAINT)

    def test_events_extracted(self):
        u = understanding.understand({"text": "我吃了火锅", "source": "t"})
        self.assertTrue(u["events"])
        self.assertEqual(u["events"][0]["actor"], "我")

    def test_causes_same_clause(self):
        u = understanding.understand({"text": "因为下雨所以没去", "source": "t"})
        self.assertTrue(u["causes"])
        self.assertIn("因为", u["causes"][0]["cause"])

    def test_causes_cross_clause(self):
        u = understanding.understand(
            {"text": "因为下雨，所以没去", "source": "t"})
        self.assertEqual(len(u["causes"]), 1)
        self.assertIn("因为", u["causes"][0]["cause"])
        self.assertIn("所以", u["causes"][0]["effect"])

    def test_fail_open_on_garbage(self):
        u = understanding.understand(None)
        self.assertEqual(u["persons"], [])


# --- D. ④ 推理 ----------------------------------------------------------------

class ReasoningTest(unittest.TestCase):
    def test_analyze_claims(self):
        u = understanding.understand({"text": "我吃了火锅", "source": "t"})
        claims = reasoning.analyze(u)
        kinds = {c["kind"] for c in claims}
        self.assertIn("event", kinds)

    def test_compare(self):
        r = reasoning.compare("我喜欢吃火锅", "我喜欢吃烧烤")
        self.assertTrue(r["shared"])
        self.assertLess(r["overlap"], 1.0)

    def test_predict_no_history_is_honest(self):
        r = reasoning.predict([])
        self.assertEqual(r["confidence"], 0.0)
        self.assertEqual(r["prediction"], "")

    def test_draft_without_evidence_is_unknown(self):
        j = reasoning.draft("火锅", "火锅好吃", jid="j1")
        self.assertEqual(j["status"], metacognition.STATUS_UNKNOWN)

    def test_draft_with_record_evidence_is_asserted(self):
        j = reasoning.draft("火锅", "火锅好吃", source_refs=["m1"],
                            evidence_kind="record", jid="j2")
        self.assertEqual(j["status"], metacognition.STATUS_ASSERTED)


# --- E. ⑤ 元认知（蓝图重点） ---------------------------------------------------

class MetacognitionTest(unittest.TestCase):
    def test_judgment_carries_source_confidence_uncertainty(self):
        j = metacognition.make_judgment("x", "t", source_refs=["a"],
                                        evidence_kind="record", at=T0, jid="j1")
        self.assertEqual(j["source_refs"], ["a"])
        self.assertIsInstance(j["confidence"], float)
        self.assertIsInstance(j["uncertainty"], float)
        self.assertEqual(metacognition.audit(j), [])

    def test_no_evidence_is_unknown_not_asserted(self):
        j = metacognition.make_judgment("我肯定见过他", "t", at=T0, jid="j1")
        self.assertEqual(j["status"], metacognition.STATUS_UNKNOWN)
        self.assertLessEqual(j["confidence"], metacognition.UNKNOWN_CONF_CAP)

    def test_speculation_capped(self):
        j = metacognition.make_judgment("x", "t", source_refs=["s1"],
                                        evidence_kind="speculation",
                                        confidence=0.95, at=T0, jid="j1")
        self.assertEqual(j["status"], metacognition.STATUS_SPECULATIVE)
        self.assertLessEqual(j["confidence"],
                             metacognition.SPECULATIVE_CONF_CAP)

    def test_asserted_requires_hard_evidence(self):
        j = metacognition.make_judgment("x", "t", source_refs=["s1"],
                                        evidence_kind="secondhand", at=T0, jid="j1")
        self.assertEqual(j["status"], metacognition.STATUS_SPECULATIVE)
        j2 = metacognition.make_judgment("x", "t", source_refs=["u1"],
                                         evidence_kind="user_confirmed", at=T0, jid="j2")
        self.assertEqual(j2["status"], metacognition.STATUS_ASSERTED)

    def test_audit_catches_untraceable_asserted(self):
        bad = {"id": "jx", "status": "ASSERTED", "source_refs": [],
               "confidence": 0.9, "uncertainty": 0.1}
        self.assertTrue(metacognition.audit(bad))

    def test_abstain_phrase_for_speculative(self):
        j = metacognition.make_judgment("x", "t", at=T0, jid="j1")
        self.assertEqual(metacognition.abstain_suggestion(j),
                         metacognition.ABSTAIN_PHRASE)
        j2 = metacognition.make_judgment("x", "t", source_refs=["a"],
                                         evidence_kind="record", at=T0, jid="j2")
        self.assertEqual(metacognition.abstain_suggestion(j2), "")

    def test_unsupported_general_claims_detection(self):
        self.assertEqual(
            fact_guard.unsupported_general_claims("我记得他说过这话"),
            ["我记得他说过这话"])
        # 自己留了不确定性 → 不算编造
        self.assertEqual(
            fact_guard.unsupported_general_claims("我记得好像他说过这话"), [])
        # 否定弃权 → 不算断言
        self.assertEqual(
            fact_guard.unsupported_general_claims("我不记得他说过"), [])
        # 证据里找得到佐证 → 不算无佐证
        self.assertEqual(
            fact_guard.unsupported_general_claims("我记得他说过这话",
                                                  "他说过这话没错"), [])


# --- F. ⑥ 认知修正 -------------------------------------------------------------

class CorrectionTest(unittest.TestCase):
    def _spec(self):
        return metacognition.make_judgment("x", "t", source_refs=["s1"],
                                           evidence_kind="speculation",
                                           at=T0, jid="j1")

    def test_confirm_requires_refs(self):
        j, new, rec = correction.confirm(self._spec(), {"kind": "record"})
        self.assertFalse(rec["accepted"])
        self.assertEqual(rec["reason"], "no_evidence_refs")
        self.assertEqual(j["status"], metacognition.STATUS_SPECULATIVE)

    def test_speculation_cannot_confirm_itself(self):
        j, new, rec = correction.confirm(
            self._spec(), {"source_refs": ["s1"], "kind": "speculation"})
        self.assertFalse(rec["accepted"])
        self.assertEqual(rec["reason"], "speculation_cannot_confirm")

    def test_confirm_with_record_evidence(self):
        j, new, rec = correction.confirm(
            self._spec(), {"source_refs": ["r1"], "kind": "record"}, now=T0)
        self.assertTrue(rec["accepted"])
        self.assertEqual(j["status"], metacognition.STATUS_CONFIRMED)
        self.assertIn("r1", j["source_refs"])

    def test_revise_leaves_trace(self):
        j, new, rec = correction.revise(
            self._spec(), {"source_refs": ["r2"], "kind": "record"},
            new_text="其实不是", now=T0)
        self.assertTrue(rec["accepted"])
        self.assertEqual(j["status"], metacognition.STATUS_REVISED)
        self.assertEqual(j["revised_by"], new["id"])
        self.assertEqual(new["derived_from"], [j["id"]])

    def test_asserted_rejects_unsupported_counter(self):
        a = metacognition.make_judgment("x", "t", source_refs=["a"],
                                        evidence_kind="record", at=T0, jid="j1")
        j, new, rec = correction.revise(a, {"kind": "record"})
        self.assertFalse(rec["accepted"])
        self.assertEqual(j["status"], metacognition.STATUS_ASSERTED)


# --- G. 引擎 + 接线 --------------------------------------------------------------

class EngineTest(unittest.TestCase):
    def test_process_unknown_evidence_says_dont_know(self):
        """蓝图验收：检索 hits=0 → 判断 UNKNOWN + 「记不清」口径，不编造。"""
        eng = make_engine(known_names=["小明"])
        trace = eng.process(perception.perceive(
            "dialogue", source="qq", text="小明 你昨天说的是什么来着？", at=T0))
        self.assertEqual(trace["attention"]["level"], attention.LEVEL_FOCUS)
        js = eng.judgments()
        self.assertTrue(js)
        self.assertEqual(js[0]["status"], metacognition.STATUS_UNKNOWN)
        self.assertEqual(trace["synthesis"], metacognition.ABSTAIN_PHRASE)
        self.assertIn("no_evidence:abstain", trace["gaps"])

    def test_process_with_evidence_asserts(self):
        eng = make_engine()
        eng.process(perception.perceive(
            "dialogue", source="qq", text="小明 他昨天到楼下了", at=T0,
            payload={"evidence": {"hits": 2, "refs": ["mem_9"],
                                  "kind": "record"}}))
        js = eng.judgments()
        self.assertEqual(js[0]["status"], metacognition.STATUS_ASSERTED)
        self.assertEqual(js[0]["source_refs"], ["mem_9"])

    def test_judgment_formed_event_carries_refs_and_confidence(self):
        eng = make_engine()
        j = eng.judge("火锅", "火锅好吃", source_refs=["u1"],
                      evidence_kind="user_confirmed", now=T0)
        evs = eng.events("JudgmentFormed")
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0]["source_refs"], ["u1"])
        self.assertEqual(evs[0]["confidence"], j["confidence"])
        self.assertEqual(evs[0]["uncertainty"], j["uncertainty"])

    def test_speculative_never_becomes_fact_automatically(self):
        eng = make_engine()
        j = eng.judge("t", "他大概不会来", source_refs=["s1"],
                      evidence_kind="speculation", confidence=0.9, now=T0)
        self.assertEqual(j["status"], metacognition.STATUS_SPECULATIVE)
        self.assertLessEqual(j["confidence"],
                             metacognition.SPECULATIVE_CONF_CAP)

    def test_correct_emits_cognition_corrected(self):
        eng = make_engine()
        j = eng.judge("t", "他大概不会来", source_refs=["s1"],
                      evidence_kind="speculation", now=T0)
        out = eng.correct(j["id"], {"source_refs": ["r1"], "kind": "record"},
                          now=T0)
        self.assertTrue(out["ok"])
        self.assertEqual(out["judgment"]["status"],
                         metacognition.STATUS_CONFIRMED)
        evs = eng.events("CognitionCorrected")
        self.assertTrue(evs)
        self.assertTrue(evs[-1]["accepted"])

    def test_correct_counter_revises_with_derivation(self):
        eng = make_engine()
        j = eng.judge("t", "他大概不会来", source_refs=["s1"],
                      evidence_kind="speculation", now=T0)
        out = eng.correct(j["id"], {"source_refs": ["r2"], "kind": "record"},
                          counter=True, new_text="他来了", now=T0)
        self.assertEqual(out["judgment"]["status"],
                         metacognition.STATUS_REVISED)
        self.assertEqual(out["new_judgment"]["derived_from"], [j["id"]])

    def test_correct_without_evidence_rejected(self):
        eng = make_engine()
        j = eng.judge("t", "x", source_refs=["s1"],
                      evidence_kind="speculation", now=T0)
        out = eng.correct(j["id"], {"kind": "record"}, now=T0)
        self.assertFalse(out["record"]["accepted"])
        self.assertEqual(out["judgment"]["status"],
                         metacognition.STATUS_SPECULATIVE)

    def test_psyche_sync_on_judge(self):
        fake = FakePsyche()
        eng = make_engine(psyche=fake)
        eng.judge("火锅", "火锅好吃", stance=0.6, source_refs=["u1"], now=T0)
        self.assertTrue(fake.calls)
        self.assertEqual(fake.calls[0]["topic"], "火锅")
        self.assertEqual(fake.calls[0]["stance"], 0.6)
        self.assertIn("u1", fake.calls[0]["basis"])

    def test_psyche_failure_is_fail_open(self):
        eng = make_engine(psyche=FakePsyche(fail=True))
        j = eng.judge("t", "x", stance=0.5, source_refs=["a"],
                      evidence_kind="record", now=T0)
        self.assertEqual(j["status"], metacognition.STATUS_ASSERTED)

    def test_exit_guard_delegates_fact_guard(self):
        eng = make_engine()
        text, info = eng.exit_guard("我今天吃了火锅")
        self.assertIn(info["action"], ("replaced", "rewritten"))
        self.assertNotIn("火锅", text)  # 编造的分句被剥掉/整条换老实话

    def test_exit_guard_flags_unsupported_general_claims(self):
        eng = make_engine()
        text, info = eng.exit_guard("我记得他说过这话")
        self.assertIn("我记得他说过这话", info["unsupported"])
        self.assertEqual(info["verdict"], "abstain")

    def test_save_load_with_real_box(self):
        store = {}

        def saver(s):
            store["data"] = s
            return True

        eng = make_engine(saver=saver)
        eng.judge("t", "x", source_refs=["a"], evidence_kind="record", now=T0)
        eng2 = make_engine(loader=lambda: store.get("data", ""))
        self.assertEqual(len(eng2.judgments()), 1)

    def test_process_fail_open_on_garbage(self):
        eng = make_engine()
        trace = eng.process(None)
        self.assertIn("at", trace)
        trace = eng.process("随便一段文本")
        self.assertIn("attention", trace)

    def test_trace_has_six_segments(self):
        eng = make_engine()
        trace = eng.process(perception.perceive(
            "dialogue", source="qq", text="小明 他呢", at=T0))
        for key in ("question", "decomposition", "sources", "claims",
                    "synthesis", "gaps"):
            self.assertIn(key, trace)


# --- H. fact_guard 兼容（既有行为不变） ------------------------------------------

class FactGuardCompatTest(unittest.TestCase):
    def test_meal_guard_still_works(self):
        text, info = fact_guard.guard_fabricated_claims("我今天吃了火锅")
        self.assertEqual(info["action"], "replaced")
        self.assertEqual(text, fact_guard.MEAL_FALLBACK)

    def test_supported_meal_passes(self):
        text, info = fact_guard.guard_fabricated_claims(
            "我今天吃了火锅", evidence={"meal_line": "火锅"})
        self.assertEqual(info["action"], "pass")

    def test_new_api_exported(self):
        for name in ("unsupported_general_claims", "GENERAL_CLAIM_RE",
                     "GENERAL_ABSTAIN"):
            self.assertTrue(hasattr(fact_guard, name), name)


if __name__ == "__main__":
    unittest.main()