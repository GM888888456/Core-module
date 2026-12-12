# -*- coding: utf-8 -*-
"""03 心理统一门面单测（2026-12-07，蓝图 B1 系统 03）。

覆盖：
  A. 统一读：read() 十状态全览（结论制 + 来源/派生标记）
  B. 统一写：apply/bump/satisfy/tick 落到 AMSM 与 psyche 真源
  C. 状态影响反应：同一事件 × 不同内部状态 → 不同反应（蓝图验收）
  D. 愤怒四来源：被冒犯/不公平/失望/长期压力 各自归因
  E. 内外分离：expression_hint 键契约（沿用 persona_client）+ 不吐裸数字
  F. 事件快照随事件落盘（环形缓冲 + kv）
  G. fail-open：AMSM/psyche 缺席只降级不炸
  H. 接线：from_plugin / state_wiring.setup_psychology

    python3 -m pytest tests/test_psychology_facade.py -q
"""

from __future__ import annotations

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from amo_core.mental_state import MentalState  # noqa: E402
from amo_core.psyche import PsycheEngine, PsycheState  # noqa: E402
from amo_core.psychology import (DIMENSIONS, PSYCH_EVENTS_KEY,  # noqa: E402
                                 PsychologyFacade, anger_sources,
                                 derive_curiosity, derive_desire,
                                 derive_self_worth, modulation,
                                 predict_emotion, scale_appraisal)
from amo_core.psychology.facade import (MAX_SNAPSHOTS, build_context)  # noqa: E402

T0 = 1_700_000_000.0
HOUR = 3600.0


class ClockBox:
    def __init__(self, t=T0):
        self.t = float(t)

    def __call__(self):
        return self.t


def make_ms(clock):
    ms = MentalState(None, now=clock)
    ms.load()
    return ms


def make_engine(clock, state=None):
    return PsycheEngine(state or PsycheState(now=clock()), clock=clock)


def make_facade(clock, *, ms=True, psyche=True):
    return PsychologyFacade(
        ms=make_ms(clock) if ms else None,
        engine=make_engine(clock) if psyche else None,
        clock=clock,
    )


class ReadTest(unittest.TestCase):
    """A. 一个入口读全部心理状态。"""

    def test_read_returns_all_ten_dimensions(self):
        f = make_facade(ClockBox())
        view = f.read()
        dims = view["dimensions"]
        self.assertEqual(set(dims), set(DIMENSIONS))
        self.assertEqual(len(DIMENSIONS), 10)
        for name in DIMENSIONS:
            d = dims[name]
            self.assertIn("label", d)
            self.assertTrue(d["label"], "%s 缺结论词" % name)
            self.assertIn("source", d)
            self.assertIn("derived", d)

    def test_read_is_conclusion_first_not_bare_numbers(self):
        """蓝图验收：心理维度不再是裸数字——每个维度先给结论词。"""
        f = make_facade(ClockBox())
        view = f.read()
        for name in ("stress", "security", "energy", "trust", "self_worth",
                     "curiosity", "desire"):
            label = view["dimensions"][name]["label"]
            self.assertIsInstance(label, str)
            self.assertNotEqual(label.strip(), "", name)
        # 情绪给的是离散状态名 + 程度词，不是数值
        emo = view["dimensions"]["emotion"]
        self.assertIn(emo["state"], ("平静", "愉悦", "兴奋", "低落", "烦躁",
                                     "紧张", "依恋", "疏离"))

    def test_derived_dimensions_flagged(self):
        f = make_facade(ClockBox())
        dims = f.read()["dimensions"]
        for name in ("desire", "self_worth", "curiosity"):
            self.assertTrue(dims[name]["derived"], "%s 应标记派生" % name)
            self.assertIn("from", dims[name])
        # 真源维度不标派生
        for name in ("stress", "security", "energy", "emotion"):
            self.assertFalse(dims[name]["derived"])

    def test_derived_formulas(self):
        clock = ClockBox()
        f = make_facade(clock)
        ctx = build_context(f, clock())
        # 好奇 = 0.6×驱动 + 0.4×exploration
        cur = derive_curiosity(ctx)
        expect = 0.6 * ctx["amsm_drives"]["curiosity"] + 0.4 * ctx["inner"]["exploration"]
        self.assertAlmostEqual(cur["level"], round(expect, 3), places=3)
        # 自尊 = agency/autonomy/certainty/pleasure 加权 − 教训折损
        sw = derive_self_worth(ctx)
        inner = ctx["inner"]
        base = (0.35 * inner["agency"] + 0.25 * inner["autonomy"]
                + 0.20 * inner["certainty"] + 0.20 * inner["pleasure"])
        self.assertAlmostEqual(sw["level"], round(base - 0.04 * min(ctx["lesson_count"], 4), 3),
                               places=3)
        # 欲望：安静态无积压 → 低
        self.assertLess(derive_desire(ctx)["level"], 0.3)
        # 动机积压 → 欲望升起
        ctx["psyche_drives"]["connection"] = 0.9
        d = derive_desire(ctx)
        self.assertGreater(d["level"], 0.5)
        self.assertEqual(d["object"], "想有人陪")

    def test_internal_projection(self):
        clock = ClockBox()
        f = make_facade(clock)
        inner = f.internal()
        self.assertIsNotNone(inner["amsm"])
        self.assertIn("inner", inner["amsm"])          # 九维真源
        self.assertIsNotNone(inner["psyche"])           # psyche 投影
        self.assertEqual(set(inner["derived"]), {"desire", "self_worth", "curiosity"})
        self.assertEqual(inner["events"], [])


class WriteTest(unittest.TestCase):
    """B. 一个入口写/更新：全部落到真源，门面不存第二套数。"""

    def test_apply_writes_amsm_and_psyche(self):
        clock = ClockBox()
        f = make_facade(clock)
        ms_before = f.ms.data["inner"]["pleasure"]
        mv_before = f.engine.state.mood["valence"]
        out = f.apply("被夸")
        self.assertTrue(out["written"]["amsm"])
        self.assertTrue(out["written"]["psyche"])
        # AMSM 真源动了（愉悦上升）
        self.assertGreater(f.ms.data["inner"]["pleasure"], ms_before)
        # psyche 心境动了（被夸 → 正向 valence 涟漪）
        self.assertGreater(f.engine.state.mood["valence"], mv_before)
        self.assertIn("emotion_after", out)

    def test_bump_routes_to_true_source(self):
        clock = ClockBox()
        f = make_facade(clock)
        # mood → psyche
        r = f.bump("mood", 0.3)
        self.assertTrue(r["ok"])
        self.assertAlmostEqual(f.engine.state.mood["valence"], 0.3, places=6)
        # stress → AMSM axes
        r = f.bump("stress", 0.1)
        self.assertTrue(r["ok"])
        self.assertAlmostEqual(f.ms.axes["stress"], 0.35, places=6)
        # security → AMSM inner（维度名消歧到 inner，不是驱动）
        r = f.bump("security", -0.2)
        self.assertTrue(r["ok"])
        self.assertAlmostEqual(f.ms.data["inner"]["security"], 0.40, places=6)
        # connection → psyche 动机
        r = f.bump("connection", -0.2)
        self.assertTrue(r["ok"])
        self.assertAlmostEqual(f.engine.state.drives["connection"], 0.25, places=6)
        # curiosity → 派生维度路由回底层（驱动 + exploration）
        cur_before = f.ms.data["drives"]["curiosity"]
        r = f.bump("curiosity", 0.2)
        self.assertTrue(r["ok"])
        self.assertIn("amsm.drives.curiosity", r["routed"])
        self.assertAlmostEqual(f.ms.data["drives"]["curiosity"],
                               cur_before + 0.12, places=6)
        # 未知维度 → 明确拒绝
        r = f.bump("不存在的维度", 0.1)
        self.assertFalse(r["ok"])
        self.assertIn("未知维度", r["reason"])

    def test_satisfy_lowers_both_drive_systems(self):
        clock = ClockBox()
        f = make_facade(clock)
        f.engine.state.drives["connection"] = 0.8
        f.ms.data["drives"]["proximity"] = 0.7
        out = f.satisfy("connection", 0.3)
        self.assertTrue(out["psyche"])
        self.assertAlmostEqual(f.engine.state.drives["connection"], 0.5, places=6)
        out = f.satisfy("proximity", 0.2)
        self.assertTrue(out["amsm"])
        self.assertAlmostEqual(f.ms.data["drives"]["proximity"], 0.5, places=6)

    def test_tick_advances_both_machines(self):
        clock = ClockBox(T0)
        f = make_facade(clock)
        rev_before = f.engine.state.revision
        out = f.tick()
        self.assertTrue(out["amsm"])
        self.assertIsNotNone(out["psyche"])
        self.assertGreaterEqual(f.engine.state.revision, rev_before)

    def test_react_is_pure_no_write(self):
        clock = ClockBox()
        f = make_facade(clock)
        before = json.dumps(f.ms.data, sort_keys=True, ensure_ascii=False)
        mv_before = f.engine.state.mood["valence"]
        f.react("被凶", 1.2, topic="猫")
        self.assertEqual(json.dumps(f.ms.data, sort_keys=True, ensure_ascii=False), before)
        self.assertEqual(f.engine.state.mood["valence"], mv_before)


class StateInfluencesReactionTest(unittest.TestCase):
    """C. 蓝图验收：同一事件 × 不同内部状态 → 不同反应。"""

    def _two_states(self):
        clock = ClockBox()
        hi = make_facade(clock)
        lo = make_facade(clock)
        # 高 valence 状态：心情好、安全、压力低
        hi.engine.state.shift_mood(0.6, now=clock())
        hi.ms.bump_inner("pleasure", 0.15)
        hi.ms.bump_inner("security", 0.12)
        # 低 valence 状态：心情差、安全低、压力大（长期压力累积）
        lo.engine.state.shift_mood(-0.6, now=clock())
        lo.ms.bump_inner("pleasure", -0.20)
        lo.ms.bump_inner("security", -0.25)
        lo.ms.bump_axis("stress", 0.35)
        return hi, lo

    def test_modulation_differs_by_state(self):
        hi, lo = self._two_states()
        m_hi = modulation(build_context(hi, T0))
        m_lo = modulation(build_context(lo, T0))
        # 心境差 → 负面放大、正面钝化
        self.assertGreater(m_lo["negative"], m_hi["negative"])
        self.assertLess(m_lo["positive"], m_hi["positive"])
        # 压力大 + 安全感低 → 威胁反应增强
        self.assertGreater(m_lo["threat"], m_hi["threat"])

    def test_scale_appraisal_state_dependent(self):
        base = {"valence": -0.62, "threat": 0.55, "uncertainty": 0.0,
                "goal_block": 0.25, "relationship": -0.25, "control": 0.20,
                "value_violation": 0.20}
        neutral = modulation({"stress": 0.25, "security": 0.60, "trust": 0.55,
                              "mood_valence": 0.0, "arousal": 0.32})
        stressed = modulation({"stress": 0.60, "security": 0.35, "trust": 0.55,
                               "mood_valence": -0.6, "arousal": 0.32})
        s_neutral = scale_appraisal(base, neutral)
        s_stressed = scale_appraisal(base, stressed)
        self.assertLess(s_stressed["valence"], s_neutral["valence"])
        self.assertGreater(s_stressed["threat"], s_neutral["threat"])

    def test_same_event_different_state_different_reaction(self):
        """蓝图验收对照测试：valence 高/低各跑一次「被凶」，输出不同。"""
        hi, lo = self._two_states()
        r_hi = hi.react("被凶")
        r_lo = lo.react("被凶")
        self.assertEqual(r_hi["event"], r_lo["event"])  # 同一外部事件
        # 反应不同：增益、九维增量、愤怒量值、行为倾向至少一处可辨地不同
        self.assertNotEqual(r_hi["modulation"], r_lo["modulation"])
        self.assertLess(r_lo["inner_delta"]["inner"]["pleasure"],
                        r_hi["inner_delta"]["inner"]["pleasure"])  # 低状态掉得更多
        # 状态调制超出基线的部分：低状态下愉悦被额外压低（excess 更负）
        self.assertLess(r_lo["excess"]["inner"]["pleasure"],
                        r_hi["excess"]["inner"]["pleasure"])
        self.assertNotEqual(r_hi["anger"], r_lo["anger"])
        # 整体输出对象不同
        self.assertNotEqual(r_hi, r_lo)

    def test_apply_reaction_differs_end_to_end(self):
        hi, lo = self._two_states()
        out_hi = hi.apply("被凶")
        out_lo = lo.apply("被凶")
        # 写进真源后的结果不同：AMSM 愉悦残留不同、psyche 心境涟漪不同
        self.assertTrue(out_hi["written"]["amsm"] and out_lo["written"]["psyche"])
        self.assertNotAlmostEqual(hi.ms.data["inner"]["pleasure"],
                                  lo.ms.data["inner"]["pleasure"], places=3)
        self.assertGreater(hi.engine.state.mood["valence"],
                           lo.engine.state.mood["valence"])

    def test_predict_emotion_reason_quotes_state(self):
        """状态影响反应要在输出里可解释（reason 引用增益）。"""
        ctx_calm = {"arousal": 0.32, "stress": 0.25, "security": 0.60,
                    "trust": 0.55, "mood_valence": 0.0, "emotion_trend": 0}
        ctx_stress = {"arousal": 0.32, "stress": 0.65, "security": 0.30,
                      "trust": 0.55, "mood_valence": -0.6, "emotion_trend": -1}
        appr = {"valence": -0.62, "threat": 0.55, "uncertainty": 0.0,
                "goal_block": 0.25, "relationship": -0.25, "control": 0.20,
                "value_violation": 0.20}
        p_calm = predict_emotion(appr, ctx_calm, modulation(ctx_calm))
        p_stress = predict_emotion(appr, ctx_stress, modulation(ctx_stress))
        self.assertIn("放大", p_calm["reason"])     # calm 也引用（威胁增益略大于1）
        self.assertIn("放大", p_stress["reason"])
        # 心境差 → 负面放大写入原因
        self.assertIn("心境差", p_stress["reason"])
        self.assertNotIn("心境差", p_calm["reason"])

    def test_anger_four_sources_attribution(self):
        """D. 愤怒可来自被冒犯/不公平/失望/长期压力。"""
        ctx_base = {"stress": 0.25, "trust": 0.55, "emotion_trend": 0}
        # 被冒犯：value_violation 主导（被凶/争执）
        a = anger_sources({"value_violation": 0.35, "control": 0.25,
                           "goal_block": 0.40, "relationship": 0.0}, ctx_base)
        self.assertEqual(a["dominant"], "offense")
        # 不公平：被安排 + 目标受阻（行程被改，低压力）
        a = anger_sources({"value_violation": 0.0, "control": 0.35,
                           "goal_block": 0.10, "relationship": 0.0}, ctx_base)
        self.assertEqual(a["dominant"], "unfairness")
        # 失望：关系疏远 × 信任低（被冷落，信任 0.2）
        a = anger_sources({"relationship": -0.45},
                          {"stress": 0.25, "trust": 0.2, "emotion_trend": 0})
        self.assertEqual(a["dominant"], "disappointment")
        # 长期压力：压力轴高 + 趋势向下（事件本身中性）
        a = anger_sources({"valence": 0.0},
                          {"stress": 0.80, "trust": 0.55, "emotion_trend": -1})
        self.assertEqual(a["dominant"], "chronic")
        self.assertGreater(a["chronic"], a["offense"])

    def test_low_trust_deepens_disappointment(self):
        appr = {"relationship": -0.45}
        a_high = anger_sources(appr, {"stress": 0.25, "trust": 0.9, "emotion_trend": 0})
        a_low = anger_sources(appr, {"stress": 0.25, "trust": 0.2, "emotion_trend": 0})
        self.assertGreater(a_low["disappointment"], a_high["disappointment"])


class ExpressionHintTest(unittest.TestCase):
    """E. 内外分离：expression_hint 沿用 persona_client 契约，不吐裸数字。"""

    def test_hint_contract_keys(self):
        from amo_core.persona_client import NEUTRAL_EXPRESSION_HINT
        f = make_facade(ClockBox())
        hint = f.expression_hint()
        for key in NEUTRAL_EXPRESSION_HINT:
            self.assertIn(key, hint)
        self.assertIsInstance(hint["notes"], list)
        self.assertIsInstance(hint["avoid_misread"], list)

    def test_hint_follows_state(self):
        clock = ClockBox()
        f = make_facade(clock)
        neutral = f.expression_hint()
        f.engine.state.shift_mood(-0.7, now=clock())
        f.ms.bump_axis("stress", 0.45)
        hint = f.expression_hint()
        self.assertNotEqual(hint["tone"], neutral["tone"])
        self.assertEqual(hint["warmth"], "低")
        self.assertTrue(hint["notes"])
        self.assertTrue(hint["avoid_misread"])

    def test_hint_has_no_raw_numbers(self):
        f = make_facade(ClockBox())
        f.apply("被凶")
        hint = f.expression_hint()
        blob = json.dumps(hint, ensure_ascii=False)
        # 结论制：提示里不出现内部状态数值（0.x 刻度）
        import re
        self.assertIsNone(re.search(r"\d\.\d", blob))


class SnapshotTest(unittest.TestCase):
    """F. 内部状态快照随事件一起落盘（蓝图 03）。"""

    def test_snapshot_records_before_state(self):
        clock = ClockBox()
        f = make_facade(clock)
        f.apply("被凶", umo="u1")
        snaps = f.recent_events()
        self.assertEqual(len(snaps), 1)
        snap = snaps[0]
        self.assertEqual(snap["event"], "被凶")
        before = snap["before"]
        self.assertIn("emotion", before)
        self.assertIn("mood_valence", before)
        self.assertIn("signature", before)
        self.assertIn("dominant_anger", snap["reaction"])
        self.assertIn("tendency", snap["reaction"])

    def test_snapshot_ring_buffer_cap(self):
        clock = ClockBox()
        f = make_facade(clock)
        for i in range(MAX_SNAPSHOTS + 5):
            f.apply("陪聊")
        self.assertLessEqual(len(f.recent_events(limit=1000)), MAX_SNAPSHOTS)

    def test_snapshot_persisted_via_saver(self):
        clock = ClockBox()
        store = {}
        f = PsychologyFacade(
            ms=make_ms(clock), engine=make_engine(clock), clock=clock,
            saver=lambda data: store.__setitem__(PSYCH_EVENTS_KEY, data),
            loader=lambda: store.get(PSYCH_EVENTS_KEY))
        f.apply("被夸")
        self.assertIn(PSYCH_EVENTS_KEY, store)
        data = json.loads(store[PSYCH_EVENTS_KEY])
        self.assertEqual(len(data["events"]), 1)
        # 新实例从 kv 恢复快照
        f2 = PsychologyFacade(ms=make_ms(clock), engine=make_engine(clock),
                              clock=clock, loader=lambda: store.get(PSYCH_EVENTS_KEY))
        self.assertEqual(len(f2.recent_events()), 1)


class FailOpenTest(unittest.TestCase):
    """G. fail-open：任一真源缺席只降级。"""

    def test_no_sources_read_degrades(self):
        f = PsychologyFacade(clock=ClockBox())
        view = f.read()
        self.assertEqual(view["sources"], {"amsm": False, "psyche": False})
        self.assertEqual(len(view["dimensions"]), 10)
        self.assertFalse(view["dimensions"]["stress"]["available"])
        out = f.apply("被凶")
        self.assertFalse(out["written"]["amsm"])
        self.assertFalse(out["written"]["psyche"])
        r = f.bump("stress", 0.1)
        self.assertFalse(r["ok"])
        # react 仍可用（默认状态上下文）
        r = f.react("被凶")
        self.assertEqual(r["event"], "被凶")

    def test_psyche_missing_still_works(self):
        clock = ClockBox()
        f = make_facade(clock, psyche=False)
        out = f.apply("被夸")
        self.assertTrue(out["written"]["amsm"])
        self.assertFalse(out["written"]["psyche"])
        view = f.read()
        self.assertEqual(view["sources"], {"amsm": True, "psyche": False})
        # 心境由 AMSM 愉悦度折算（标记派生）
        self.assertTrue(view["dimensions"]["mood"]["derived"])
        self.assertEqual(view["dimensions"]["mood"]["source"], "amsm(折算)")

    def test_amsm_missing_still_works(self):
        clock = ClockBox()
        f = make_facade(clock, ms=False)
        out = f.apply("被夸")
        self.assertFalse(out["written"]["amsm"])
        self.assertTrue(out["written"]["psyche"])
        view = f.read()
        self.assertFalse(view["dimensions"]["stress"]["available"])
        self.assertTrue(view["dimensions"]["mood"]["available"])
        # 派生维度不猜数
        self.assertFalse(view["dimensions"]["self_worth"]["available"])


class WiringTest(unittest.TestCase):
    """H. 接线：from_plugin / state_wiring.setup_psychology。"""

    class FakeDB:
        def __init__(self):
            self.kv = {}

        def kv_get(self, key, default=None):
            return self.kv.get(key, default)

        def kv_set(self, key, value):
            self.kv[key] = value
            return True

    class FakeHumanState:
        def __init__(self, ms):
            self._ms = ms

        def mental(self):
            return self._ms

    class FakePlugin:
        def __init__(self, ms, engine, db):
            self.state = WiringTest.FakeHumanState(ms)
            self.amo_psyche = engine
            self.db = db

        def cfg_bool(self, key, default=True):
            return True

    def test_from_plugin_binds_live_instances(self):
        clock = ClockBox()
        ms = make_ms(clock)
        engine = make_engine(clock)
        db = self.FakeDB()
        plugin = self.FakePlugin(ms, engine, db)
        f = PsychologyFacade.from_plugin(plugin)
        self.assertTrue(f.has_amsm)
        self.assertTrue(f.has_psyche)
        f.apply("被关心")
        self.assertIn(PSYCH_EVENTS_KEY, db.kv)

    def test_from_plugin_without_db_is_safe(self):
        clock = ClockBox()

        class NoDbPlugin:
            state = None
            amo_psyche = None
            db = None

        f = PsychologyFacade.from_plugin(NoDbPlugin())
        self.assertFalse(f.has_amsm)
        self.assertFalse(f.has_psyche)
        self.assertEqual(len(f.read()["dimensions"]), 10)

    def test_state_wiring_setup_psychology(self):
        try:
            from amo_core import state_wiring as SW
        except Exception as exc:  # pragma: no cover
            self.skipTest("state_wiring 不可导入: %s" % exc)
        clock = ClockBox()
        plugin = self.FakePlugin(make_ms(clock), make_engine(clock), self.FakeDB())
        facade = SW.setup_psychology(plugin)
        self.assertIsNotNone(facade)
        self.assertIs(plugin.amo_psychology, facade)
        # 幂等：再调一次返回同一实例
        self.assertIs(SW.setup_psychology(plugin), facade)
        self.assertIs(SW.psychology_of(plugin), facade)


if __name__ == "__main__":
    unittest.main(verbosity=2)