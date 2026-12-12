# -*- coding: utf-8 -*-
"""08 表达系统单测（2026-12-07，蓝图 B1 §08 / T28+T29）。

覆盖八块（全部纯本地，不调模型、不联网）：
  A. 十要素数据化（资产存在、按关系分区、JSON 覆盖合并）
  B. PsycheState 状态约束（低落降权/信任调档/语气去重/唤起短句/rest 简短）
  C. 正式度三因子（关系×状态×上下文）+ 关系标签归一
  D. 沉默策略（场景×关系×状态命中 + SilenceChosen 事件）
  E. 表达-状态一致性校验（StateConsistencyGuard / ExpressionGate.check）
  F. 渲染与每轮重建（style_refine.build_expression_section / directives）
  G. voice_guard 心情分区兜底（低落不换上欢快短句）
  H. state_wiring 接线（fail-open、开关关闭、note_sent 闭环）

    python -m pytest tests/test_expression_system.py -q
"""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from amo_core import expression_guard as EG  # noqa: E402
from amo_core import expression_system as ES  # noqa: E402
from amo_core import state_wiring as SW  # noqa: E402
from amo_core import style_refine as SR  # noqa: E402
from amo_core import voice_guard as VG  # noqa: E402
from amo_core.psyche import PsycheEngine, PsycheState  # noqa: E402

T0 = 1_700_000_000.0

TEN_ELEMENTS = (
    "language_habits", "vocabulary", "catchphrases", "length_pref", "rhythm",
    "humor", "emotion_expr", "relationship_modes", "silence_policy",
    "formality",
)


def make_state(valence=0.0, arousal=0.25, umo="u1", trust=None,
               styles=(), rest=None):
    """构造一个 PsycheState（可选信任/最近语气/rest 驱动）。"""
    s = PsycheState(now=T0)
    s.shift_mood(valence, arousal, now=T0)
    if trust is not None:
        s.trust[umo] = {"level": trust, "events": 1, "updated_at": T0}
    for st in styles:
        s.note_style(st)
    if rest is not None:
        s.drives["rest"] = rest
    return s


def make_gate(state=None, **kw):
    """带真实 PsycheEngine 的 ExpressionGate（saver=None，不落盘）。"""
    if state is None:
        return ES.ExpressionGate(engine=None, **kw)
    eng = PsycheEngine(state=state, clock=lambda: T0)
    return ES.ExpressionGate(engine=eng, **kw)


# ---------------------------------------------------------------------------
# A. 十要素数据化
# ---------------------------------------------------------------------------

class AssetsTest(unittest.TestCase):
    def test_ten_elements_present(self):
        for key in TEN_ELEMENTS:
            self.assertIn(key, ES.DEFAULT_ASSETS, key)
            self.assertTrue(ES.DEFAULT_ASSETS[key], key)

    def test_relationship_partitions(self):
        for key in ("relationship_modes", "vocabulary", "length_pref"):
            row = ES.DEFAULT_ASSETS[key]
            for rel in ("intimate", "normal", "formal", "stranger"):
                self.assertIn(rel, row, "%s.%s" % (key, rel))

    def test_catchphrases_have_constraints(self):
        for c in ES.DEFAULT_ASSETS["catchphrases"]:
            self.assertTrue(c.get("word"))
            self.assertIn("use", c)          # 使用条件
            self.assertIn("max_per_n_msgs", c)  # 频率约束

    def test_json_override_merges(self):
        assets = ES.ExpressionAssets({"vocabulary": {"intimate": ["专属词"]}})
        self.assertEqual(assets.get("vocabulary")["intimate"], ["专属词"])
        # 未覆盖的分区/要素保留默认
        self.assertEqual(assets.get("vocabulary")["normal"],
                         ES.DEFAULT_ASSETS["vocabulary"]["normal"])
        self.assertTrue(assets.get("silence_policy"))
        self.assertEqual(assets.get("catchphrases"),
                         ES.DEFAULT_ASSETS["catchphrases"])

    def test_load_missing_file_falls_back(self):
        assets = ES.ExpressionAssets.load("/nonexistent/expression_assets.json")
        self.assertEqual(assets.get("version"), ES.DEFAULT_ASSETS["version"])

    def test_for_relationship(self):
        assets = ES.ExpressionAssets()
        slice_int = assets.for_relationship("intimate")
        self.assertEqual(slice_int["relationship"], "intimate")
        self.assertIn("哼", slice_int["vocabulary"])
        self.assertTrue(slice_int["length"])
        self.assertTrue(slice_int["mode"])
        # 认不出的关系回落 normal
        self.assertEqual(assets.for_relationship("外星朋友")["relationship"],
                         "normal")


# ---------------------------------------------------------------------------
# B. PsycheState 状态约束（关键机制）
# ---------------------------------------------------------------------------

class StateConstraintsTest(unittest.TestCase):
    def test_low_valence_demotes_playful(self):
        s = make_state(valence=-0.6)
        cons = ES.state_constraints(s, umo="u1", relationship="normal")
        self.assertEqual(cons["source"], "psyche")
        for word in ("活泼", "调侃", "撒娇"):
            self.assertIn(word, cons["demote"])
        self.assertFalse(cons["humor_allowed"])  # -0.6 < 自嘲闸门 -0.5
        self.assertTrue(cons["reasons"])

    def test_mid_low_valence_humor_downweighted_not_closed(self):
        s = make_state(valence=-0.3)
        cons = ES.state_constraints(s, relationship="normal")
        self.assertIn("幽默", cons["demote"])
        self.assertFalse(cons["humor_allowed"])  # < playful 闸门 -0.1
        # 但仍保留吐槽/冷幽默两类
        self.assertTrue(set(cons["humor_styles"]) <= {"吐槽", "冷幽默"})

    def test_high_valence_allows_playful(self):
        s = make_state(valence=0.6)
        cons = ES.state_constraints(s, relationship="intimate")
        self.assertNotIn("活泼", cons["demote"])
        self.assertIn("轻快", cons["allow"])
        self.assertIn("调侃", cons["allow"])
        self.assertTrue(cons["humor_allowed"])

    def test_trust_shifts_relationship(self):
        s_hi = make_state(trust=0.8)
        cons = ES.state_constraints(s_hi, umo="u1", relationship="normal")
        self.assertEqual(cons["relationship"], "intimate")  # 高信任解锁亲密档
        s_lo = make_state(trust=0.2)
        cons = ES.state_constraints(s_lo, umo="u1",
                                    relationship="intimate")
        self.assertEqual(cons["relationship"], "normal")    # 低信任收敛
        # 无信任记录 → 原样
        cons = ES.state_constraints(make_state(), umo="ghost",
                                    relationship="normal")
        self.assertEqual(cons["relationship"], "normal")

    def test_tone_dedup_from_voice_styles(self):
        s = make_state(styles=["调侃", "撒娇", "轻快"])
        cons = ES.state_constraints(s, relationship="normal")
        self.assertEqual(cons["tone_avoid"], ["撒娇", "轻快"])  # 最近两个

    def test_arousal_shortens_length(self):
        s = make_state(valence=0.0, arousal=0.8)
        cons = ES.state_constraints(s, relationship="intimate")
        base = ES.DEFAULT_ASSETS["length_pref"]["intimate"]["med_max"]
        self.assertLess(cons["length"]["med_max"], base)
        self.assertEqual(cons["rhythm"], "fast")

    def test_rest_drive_biases_short(self):
        s = make_state(rest=0.85)
        cons = ES.state_constraints(s, relationship="normal")
        self.assertEqual(cons["silence_bias"], ES.SILENCE_SHORT)
        self.assertGreater(cons["length"]["short_ratio"],
                           ES.DEFAULT_ASSETS["length_pref"]["normal"]
                           ["short_ratio"])

    def test_low_valence_group_silent_bias(self):
        s = make_state(valence=-0.6)
        cons = ES.state_constraints(s, relationship="normal", scene="group")
        self.assertEqual(cons["silence_bias"], ES.SILENCE_SILENT)
        cons = ES.state_constraints(s, relationship="intimate", scene="group")
        self.assertNotEqual(cons["silence_bias"], ES.SILENCE_SILENT)

    def test_no_psyche_is_neutral(self):
        cons = ES.state_constraints(None, relationship="normal")
        self.assertEqual(cons["source"], "default")
        self.assertEqual(cons["demote"], [])
        self.assertTrue(cons["reasons"])  # 有说明「无 psyche → 中性约束」

    def test_platform_hint_merged(self):
        s = make_state()
        cons = ES.state_constraints(s, platform_hint={"warmth": "高",
                                                      "pacing": "慢"})
        self.assertEqual(cons["platform"]["warmth"], "高")


# ---------------------------------------------------------------------------
# C. 正式度三因子 + 关系归一
# ---------------------------------------------------------------------------

class FormalityTest(unittest.TestCase):
    def test_relationship_factor(self):
        s = make_state()
        self.assertEqual(ES.formality_for("intimate", s)[0], 0)
        self.assertEqual(ES.formality_for("formal", s)[0], 2)

    def test_context_factor(self):
        s = make_state()
        lvl_formal, reasons = ES.formality_for(
            "normal", s, context="明天开会要跟老板汇报方案")
        self.assertEqual(lvl_formal, 2)
        self.assertTrue(any("正式信号" in r for r in reasons))
        lvl_informal, _ = ES.formality_for("normal", s, context="来打游戏吗")
        self.assertEqual(lvl_informal, 0)

    def test_scene_factor(self):
        s = make_state()
        self.assertEqual(ES.formality_for("intimate", s, scene="formal")[0], 1)

    def test_state_factor_low_valence_raises_formality(self):
        calm = make_state(valence=0.0)
        low = make_state(valence=-0.6)
        base, _ = ES.formality_for("normal", calm, context="在干嘛")
        raised, reasons = ES.formality_for("normal", low, context="在干嘛")
        self.assertEqual(raised, base + 1)
        self.assertTrue(any("低落" in r for r in reasons))

    def test_level_clamped(self):
        s = make_state(valence=-0.6)
        lvl, _ = ES.formality_for("intimate", s,
                                  context="开会汇报", scene="formal")
        self.assertEqual(lvl, 2)  # 不越界

    def test_normalize_relationship(self):
        self.assertEqual(ES.normalize_relationship("恋人"), "intimate")
        self.assertEqual(ES.normalize_relationship("熟识"), "normal")
        self.assertEqual(ES.normalize_relationship("陌生人"), "stranger")
        self.assertEqual(ES.normalize_relationship("工作伙伴"), "formal")
        self.assertEqual(ES.normalize_relationship(""), "normal")
        self.assertEqual(ES.normalize_relationship("intimate"), "intimate")
        self.assertEqual(ES.normalize_relationship("某种关系"), "normal")


# ---------------------------------------------------------------------------
# D. 沉默策略（⑨）
# ---------------------------------------------------------------------------

class SilenceTest(unittest.TestCase):
    def test_asked_always_replies(self):
        decision, reason = ES.silence_decision(
            None, scene="group", relationship="normal",
            asked=True, no_new_info=True, late_night=True)
        self.assertEqual(decision, ES.SILENCE_REPLY)
        self.assertIn("必回", reason)

    def test_group_no_new_info_silent(self):
        decision, _ = ES.silence_decision(None, scene="group",
                                          relationship="normal",
                                          no_new_info=True)
        self.assertEqual(decision, ES.SILENCE_SILENT)
        # 私聊没有「无新信息沉默」
        decision, _ = ES.silence_decision(None, scene="private",
                                          relationship="intimate",
                                          no_new_info=True)
        self.assertNotEqual(decision, ES.SILENCE_SILENT)

    def test_low_valence_group_silent_but_intimate_not(self):
        s = make_state(valence=-0.6)
        decision, _ = ES.silence_decision(None, scene="group",
                                          relationship="normal", psyche=s)
        self.assertEqual(decision, ES.SILENCE_SILENT)
        decision, _ = ES.silence_decision(None, scene="group",
                                          relationship="intimate", psyche=s)
        self.assertNotEqual(decision, ES.SILENCE_SILENT)

    def test_late_night_low_energy(self):
        s = make_state(rest=0.8)
        decision, _ = ES.silence_decision(None, scene="private",
                                          relationship="stranger",
                                          late_night=True, psyche=s)
        self.assertEqual(decision, ES.SILENCE_SILENT)
        decision, _ = ES.silence_decision(None, scene="private",
                                          relationship="intimate",
                                          late_night=True, psyche=s)
        self.assertNotEqual(decision, ES.SILENCE_SILENT)

    def test_short_cases(self):
        s = make_state(rest=0.8)
        decision, _ = ES.silence_decision(None, scene="group",
                                          relationship="normal", psyche=s)
        self.assertEqual(decision, ES.SILENCE_SHORT)  # 群聊普通关系 → 简短
        decision, _ = ES.silence_decision(None, scene="group",
                                          relationship="normal",
                                          topic_closed=True)
        self.assertEqual(decision, ES.SILENCE_SHORT)
        decision, _ = ES.silence_decision(None, scene="private",
                                          relationship="intimate")
        self.assertEqual(decision, ES.SILENCE_REPLY)  # 默认回复

    def test_gate_silence_event(self):
        gate = make_gate(make_state(valence=-0.6))
        out = gate.silence(umo="u1", relationship="normal", scene="group")
        self.assertEqual(out["decision"], ES.SILENCE_SILENT)
        self.assertEqual(out["event"], ES.EVENT_SILENCE_CHOSEN)
        out = gate.silence(umo="u1", relationship="intimate", scene="private",
                           asked=True)
        self.assertEqual(out["decision"], ES.SILENCE_REPLY)
        self.assertIsNone(out["event"])

    def test_gate_silence_fail_open(self):
        gate = make_gate()  # 无引擎也不炸
        out = gate.silence(scene="group", relationship="normal")
        self.assertIn(out["decision"],
                      (ES.SILENCE_REPLY, ES.SILENCE_SHORT, ES.SILENCE_SILENT))


# ---------------------------------------------------------------------------
# E. 表达-状态一致性校验（T29）
# ---------------------------------------------------------------------------

class ConsistencyTest(unittest.TestCase):
    def test_liveliness_score(self):
        score, hits = ES.liveliness_score("哈哈哈哈！嘻嘻～")
        self.assertGreaterEqual(score, 2)
        self.assertIn("哈哈哈", hits)
        score, hits = ES.liveliness_score("今天开会汇报工作，有点累")
        self.assertEqual(score, 0)
        self.assertEqual(hits, [])

    def test_gate_check_demotes_when_state_forbids(self):
        gate = make_gate(make_state(valence=-0.6))
        out = gate.check("哈哈哈哈！嘻嘻～今天好开心呀", relationship="normal")
        self.assertEqual(out["verdict"], "demote")
        self.assertTrue(out["issues"])
        out = gate.check("今天有点累，不想动", relationship="normal")
        self.assertEqual(out["verdict"], "ok")

    def test_gate_check_ok_when_state_allows(self):
        gate = make_gate(make_state(valence=0.6))
        out = gate.check("哈哈哈哈！嘻嘻～", relationship="intimate")
        self.assertEqual(out["verdict"], "ok")  # 状态允许 → 不降权

    def test_guard_score_gate(self):
        # 特征分不够（<2）→ 即使状态有降权清单也不判 demote
        guard = EG.StateConsistencyGuard(gate=make_gate(
            make_state(valence=-0.6)))
        out = guard.check("哦。这样啊", relationship="normal")
        self.assertEqual(out["verdict"], "ok")
        # 特征分够 + 状态不允许 → demote
        out = guard.check("哈哈哈哈！嘻嘻", relationship="normal")
        self.assertEqual(out["verdict"], "demote")

    def test_guard_fail_open_without_state(self):
        guard = EG.StateConsistencyGuard(gate=make_gate())  # 无 psyche
        out = guard.check("哈哈哈哈！嘻嘻～")
        self.assertEqual(out["verdict"], "ok")  # 无状态 → 不拦

    def test_guard_broken_gate_fail_open(self):
        class Broken:
            def check(self, *a, **kw):
                raise RuntimeError("boom")
        guard = EG.StateConsistencyGuard(gate=Broken())
        out = guard.check("哈哈哈哈！")
        self.assertEqual(out["verdict"], "ok")

    def test_note_sent_closes_loop(self):
        s = make_state()
        gate = make_gate(s)
        gate.note_sent(text="调侃一句", umo="u1", style="调侃")
        self.assertIn("调侃", s.voice["styles"])
        cons = ES.state_constraints(s, relationship="normal")
        self.assertIn("调侃", cons["tone_avoid"])  # 下轮避开


# ---------------------------------------------------------------------------
# F. 渲染与每轮重建
# ---------------------------------------------------------------------------

class RenderingTest(unittest.TestCase):
    def test_build_expression_section_full(self):
        s = make_state(valence=-0.6, styles=["调侃"])
        cons = ES.state_constraints(s, relationship="normal", scene="group")
        section = SR.build_expression_section(ES.DEFAULT_ASSETS, cons)
        self.assertIn(SR.EXPRESSION_SECTION_HEADER, section)
        self.assertIn(SR.EXPRESSION_SECTION_FOOTER, section)
        for element in ("语言习惯", "常用词汇", "口头禅", "句长", "节奏",
                        "幽默", "情绪表达", "关系模式", "沉默与简短", "正式度"):
            self.assertIn(element, section)
        # 状态块：降权清单 + 心情投影
        self.assertIn("状态降权", section)
        self.assertIn("valence=-0.6", section)
        self.assertIn("最近用过的语气", section)

    def test_build_expression_section_empty_assets(self):
        self.assertEqual(SR.build_expression_section({}, None), "")
        self.assertEqual(SR.build_expression_section(None, None), "")

    def test_no_state_block_without_psyche(self):
        cons = ES.state_constraints(None)
        section = SR.build_expression_section(ES.DEFAULT_ASSETS, cons)
        self.assertNotIn("心理状态投影", section)
        self.assertIn("语言习惯", section)  # 资产仍渲染

    def test_directives_rebuilt_per_state(self):
        """关键机制：同一资产，不同 PsycheState → 不同注入段（非标准答案）。"""
        low = make_gate(make_state(valence=-0.6))
        high = make_gate(make_state(valence=0.6))
        d_low = low.directives(umo="u1", relationship="normal")
        d_high = high.directives(umo="u1", relationship="normal")
        self.assertNotEqual(d_low, d_high)
        self.assertIn("状态降权", d_low)
        self.assertIn("状态允许", d_high)

    def test_directives_fail_open_without_engine(self):
        gate = make_gate()  # 无 psyche
        d = gate.directives(umo="u1", relationship="normal", scene="group")
        self.assertIn(SR.EXPRESSION_SECTION_HEADER, d)  # 资产仍注入
        self.assertNotIn("心理状态投影", d)             # 但无状态块

    def test_style_shift_event(self):
        gate = make_gate(make_state())
        self.assertIsNone(gate.observe_formality("u1", 0))   # 首次无变化
        self.assertEqual(gate.observe_formality("u1", 0), None)
        self.assertEqual(gate.observe_formality("u1", 2),
                         ES.EVENT_STYLE_SHIFT)               # 档位变化


# ---------------------------------------------------------------------------
# G. voice_guard 心情分区兜底
# ---------------------------------------------------------------------------

class VoiceGuardMoodTest(unittest.TestCase):
    def test_mood_zone(self):
        self.assertEqual(VG.mood_zone(0.5), "positive")
        self.assertEqual(VG.mood_zone(0.0), "neutral")
        self.assertEqual(VG.mood_zone(-0.5), "negative")
        self.assertEqual(VG.mood_zone(None), "neutral")
        self.assertEqual(VG.mood_zone("abc"), "neutral")

    def test_pick_fallback_negative_never_cheerful(self):
        cheerful = set(VG.FALLBACK_BY_MOOD["positive"]) - \
            set(VG.FALLBACK_BY_MOOD["negative"])
        self.assertTrue(cheerful)  # 确实有欢快句被分区隔离
        for _ in range(50):
            line = VG.pick_fallback(-0.9)
            self.assertIn(line, VG.FALLBACK_BY_MOOD["negative"])
            self.assertNotIn(line, cheerful)

    def test_pick_fallback_legacy_without_mood(self):
        for _ in range(20):
            self.assertIn(VG.pick_fallback(None), VG.FALLBACK_LINES)

    def test_scrub_mood_aware_fallback(self):
        text, hits, dropped = VG.scrub_reply_detailed("希望对你有帮助。",
                                                      mood=-0.9)
        self.assertTrue(dropped)
        self.assertIn(text, VG.FALLBACK_BY_MOOD["negative"])
        # 不给 mood → 旧行为（任意 FALLBACK_LINES）
        text2, _hits2, dropped2 = VG.scrub_reply_detailed("希望对你有帮助。")
        self.assertTrue(dropped2)
        self.assertIn(text2, VG.FALLBACK_LINES)

    def test_scrub_backward_compatible(self):
        cleaned, hits = VG.scrub_reply("希望对你有帮助。")
        self.assertIsInstance(cleaned, str)
        self.assertIsInstance(hits, list)


# ---------------------------------------------------------------------------
# H. state_wiring 接线（fail-open）
# ---------------------------------------------------------------------------

class FakePlugin:
    def __init__(self, expression_enabled=True):
        self._expression_enabled = expression_enabled
        self.cfg = {}

    def cfg_bool(self, key, default=True):
        return self._expression_enabled


class WiringTest(unittest.TestCase):
    def test_setup_and_directives(self):
        p = FakePlugin()
        gate = SW.setup_expression_system(p)
        self.assertIsNotNone(gate)
        self.assertIs(SW.expression_gate_of(p), gate)
        d = SW.expression_directives(p, umo="u1", relationship="normal",
                                     scene="group", context="在干嘛")
        self.assertIn(SR.EXPRESSION_SECTION_HEADER, d)
        # 无 psyche → 无状态块，但不炸
        self.assertNotIn("心理状态投影", d)

    def test_setup_respects_config(self):
        p = FakePlugin(expression_enabled=False)
        self.assertIsNone(SW.setup_expression_system(p))
        self.assertEqual(
            SW.expression_directives(p, umo="u1"), "")
        out = SW.expression_silence(p)
        self.assertEqual(out["decision"], ES.SILENCE_REPLY)  # fail-open
        out = SW.expression_check(p, "哈哈哈哈！")
        self.assertEqual(out["verdict"], "ok")               # fail-open

    def test_check_with_psyche_state(self):
        p = FakePlugin()
        s = make_state(valence=-0.6)
        eng = PsycheEngine(state=s, clock=lambda: T0)
        p.amo_psyche = eng
        SW.setup_expression_system(p)
        out = SW.expression_check(p, "哈哈哈哈！嘻嘻～", umo="u1",
                                  scene="group", relationship="normal")
        self.assertEqual(out["verdict"], "demote")
        self.assertTrue(out["issues"])
        out = SW.expression_check(p, "嗯，知道了", umo="u1", scene="group")
        self.assertEqual(out["verdict"], "ok")


if __name__ == "__main__":
    unittest.main(verbosity=2)