# -*- coding: utf-8 -*-
"""动态人格状态系统单测（2026-12-07）。

覆盖三类：
  A. 状态持续（跨轮/跨进程不丢，tick 演化）
  B. 模块影响闭环（记忆→情绪→判断→行动→经历→人格）
  C. 八项「像人」设计目标

    python -m pytest tests/test_psyche_state.py -q
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from amo_core.psyche import (COUPLING, PsycheEngine, PsycheState,  # noqa: E402
                             judgment_to_action, memory_to_mood,
                             mood_to_judgment, outcome_to_experience)

T0 = 1_700_000_000.0
HOUR = 3600.0


def make_engine(t0=T0, **kw):
    return PsycheEngine(PsycheState(now=t0), clock=lambda: t0, **kw)


class StatePersistenceTest(unittest.TestCase):
    """① 状态机持续运行：状态跨轮/跨实例持续，不是每轮重建。"""

    def test_state_survives_reload(self):
        box = {}
        eng = PsycheState(now=T0)
        eng.shift_mood(0.5, now=T0)
        eng.add_commitment("明早叫她起床", to="u1", due=T0 + HOUR)
        data = eng.to_dict()
        reloaded = PsycheState.from_dict(data)
        self.assertAlmostEqual(reloaded.mood["valence"], 0.5, places=6)
        self.assertEqual(len(reloaded.open_commitments()), 1)
        self.assertEqual(reloaded.commitments[0]["to"], "u1")

    def test_engine_persists_via_loader_saver(self):
        store = {}
        eng = PsycheEngine(loader=lambda: store.get("k"),
                           saver=lambda d: store.__setitem__("k", d),
                           clock=lambda: T0)
        eng.form_judgment("猫", 0.8, confidence=0.7)
        eng.save(force=True)
        self.assertIn("k", store)
        eng2 = PsycheEngine(loader=lambda: store.get("k"),
                            saver=lambda d: store.__setitem__("k", d),
                            clock=lambda: T0 + 10)
        self.assertAlmostEqual(eng2.state.judgment("猫")["stance"], 0.8, places=6)

    def test_tick_advances_state_without_events(self):
        eng = make_engine()
        eng.state.shift_mood(0.8, now=T0)
        out = eng.tick(now=T0 + HOUR)
        self.assertGreater(out["dt"], 0)
        # 情绪向基线衰减
        self.assertLess(eng.state.mood["valence"], 0.8)
        self.assertGreater(eng.state.revision, 0)

    def test_drives_accumulate_over_time(self):
        eng = make_engine()
        before = dict(eng.state.drives)
        eng.tick(now=T0 + 600)
        for k in ("connection", "novelty", "order", "rest"):
            self.assertGreaterEqual(eng.state.drives[k], before[k])


class ClosedLoopTest(unittest.TestCase):
    """② 模块互相影响：记忆→情绪→判断→行动→经历→认知/人格。"""

    def test_memory_affects_mood(self):
        st = PsycheState(now=T0)
        out = memory_to_mood(st, {"valence": 1.0, "intensity": 1.0, "at": T0},
                             now=T0)
        self.assertGreater(out["delta_valence"], 0.0)
        st2 = PsycheState(now=T0)
        out2 = memory_to_mood(st2, {"valence": -1.0, "intensity": 1.0, "at": T0},
                              now=T0)
        self.assertLess(out2["delta_valence"], 0.0)

    def test_old_memory_fades(self):
        st = PsycheState(now=T0)
        fresh = memory_to_mood(st, {"valence": 1.0, "intensity": 1.0, "at": T0},
                               now=T0)
        st2 = PsycheState(now=T0)
        old = memory_to_mood(st2, {"valence": 1.0, "intensity": 1.0,
                                   "at": T0 - 30 * 24 * HOUR}, now=T0)
        self.assertGreater(fresh["strength"], old["strength"])

    def test_mood_biases_judgment(self):
        st = PsycheState(now=T0)
        j = {"stance": 0.1, "confidence": 0.5}
        st.mood["valence"] = -0.8
        neg = mood_to_judgment(st, j)
        st.mood["valence"] = 0.8
        pos = mood_to_judgment(st, j)
        self.assertLess(neg["stance"], pos["stance"])
        self.assertGreater(neg["confidence"], pos["confidence"])
        # 偏置不覆盖原判断（立场仍是她自己的）
        self.assertAlmostEqual(st.judgments.get("x", {}).get("stance", 0.0), 0.0)

    def test_judgment_drives_action(self):
        eng = make_engine()
        eng.form_judgment("熬夜伤身", -0.9, confidence=0.9)
        kinds = [p["kind"] for p in eng.initiative()]
        self.assertIn("voice_stance", kinds)

    def test_action_outcome_closes_loop(self):
        """行动→新经历→认知/人格调整：失败产生教训并改变后续判断置信。"""
        eng = make_engine()
        out = eng.note_outcome("confess", False, umo="u1", topic="表白",
                               note="被拒了", lesson="以后先观察再行动")
        self.assertLess(out["trust_delta"], 0)
        self.assertIsNotNone(out["lesson_added"])
        self.assertEqual(len(eng.state.episodes), 1)
        # 教训折损该话题判断置信度（从后果学习）
        eng.form_judgment("表白", 0.2, confidence=0.9)
        st = eng.stance_toward("表白")
        self.assertLess(st["confidence"], 0.9)
        self.assertGreater(len(eng.state.lessons), 0)

    def test_full_loop_episode_to_personality(self):
        """多次负面经历 → 特质漂移（caution 升、warmth 降）= 长期演化。"""
        eng = make_engine()
        c0, w0 = eng.state.traits["caution"], eng.state.traits["warmth"]
        for i in range(6):
            eng.note_outcome("task%d" % i, False, topic="t%d" % i,
                             lesson="L%d" % i,
                             now=T0 + i * 60)
        self.assertGreater(eng.state.traits["caution"], c0)
        self.assertLess(eng.state.traits["warmth"], w0)


class EightGoalsTest(unittest.TestCase):
    """③ 八项「像人」设计目标逐一落地。"""

    def test_goal1_tone_not_same_every_time(self):
        eng = make_engine()
        seen = []
        for i in range(6):
            opts = eng.tone_directives()
            self.assertTrue(opts)
            seen.append(tuple(opts))
            eng.state.note_style(opts[0])
        self.assertGreater(len(set(seen)), 1)

    def test_goal2_not_always_agree(self):
        eng = make_engine()
        eng.form_judgment("该不该熬夜", -0.9, confidence=0.9)
        r = eng.stance_toward("该不该熬夜", user_stance=0.9)
        self.assertFalse(r["agree"])
        eng.form_judgment("该不该熬夜", 0.9, confidence=0.9)
        r2 = eng.stance_toward("该不该熬夜", user_stance=0.9)
        self.assertTrue(r2["agree"])

    def test_goal3_own_judgment_independent_of_user(self):
        eng = make_engine()
        eng.form_judgment("电影X", 0.7, basis="我看哭了")
        # 用户立场相反，她的判断不变
        r = eng.stance_toward("电影X", user_stance=-0.8)
        self.assertGreater(r["stance"], 0.3)
        self.assertEqual(eng.state.judgment("电影X")["basis"], "我看哭了")

    def test_goal4_commitment_tracking(self):
        eng = make_engine()
        c = eng.register_commitment("明早发照片", to="u1", due=T0 + HOUR)
        self.assertEqual(eng.check_commitments(now=T0)[0]["status"], "open")
        # 到期未兑现 → overdue
        eng.tick(now=T0 + 2 * HOUR)
        self.assertEqual(eng.check_commitments(now=T0 + 2 * HOUR)[0]["status"],
                         "overdue")
        # 兑现 → kept + 信任上升
        before = eng.trust_of("u1")["level"]
        self.assertTrue(eng.resolve_commitment(c["id"], True, now=T0 + 2 * HOUR))
        self.assertGreater(eng.trust_of("u1")["level"], before)

    def test_goal5_aware_of_opinion_change(self):
        eng = make_engine()
        eng.form_judgment("远程办公", 0.8)
        eng.form_judgment("远程办公", -0.2, note="后来觉得效率低")
        note = eng.opinion_change_note("远程办公")
        self.assertIsNotNone(note)
        self.assertAlmostEqual(note["delta"], -1.0, places=2)

    def test_goal6_trust_differs_per_relationship(self):
        eng = make_engine()
        eng.note_outcome("chat", True, umo="friend", now=T0)
        eng.note_outcome("chat", True, umo="friend", now=T0 + 1)
        eng.note_outcome("chat", False, umo="stranger", now=T0 + 2)
        self.assertGreater(eng.trust_of("friend")["level"],
                           eng.trust_of("stranger")["level"])

    def test_goal7_proactive_action_without_input(self):
        eng = make_engine()
        eng.register_commitment("答应给她讲个故事", to="u1", due=T0 - 10)
        acts = eng.initiative(umo="u1")
        self.assertTrue(acts)
        self.assertEqual(acts[0]["kind"], "fulfill_commitment")
        # 动机积压也能触发主动联络
        eng2 = make_engine()
        eng2.state.drives["connection"] = 0.95
        eng2.state.trust["u9"] = {"level": 0.8}
        kinds = [p["kind"] for p in eng2.initiative(umo="u9")]
        self.assertIn("reach_out", kinds)

    def test_goal8_mistake_then_learn(self):
        eng = make_engine()
        eng.note_outcome("joke", False, topic="玩笑尺度",
                         note="过头了", lesson="对她少用尖锐玩笑", now=T0)
        eng.form_judgment("玩笑尺度", 0.0, confidence=0.8)
        st = eng.stance_toward("玩笑尺度")
        self.assertLess(st["confidence"], 0.8)  # 教训降低了自信
        self.assertTrue(any("尖锐" in x["lesson"] for x in eng.state.lessons))


class WiringSmokeTest(unittest.TestCase):
    """state_wiring 的 psyche 接线（无 AstrBot 依赖，用假 plugin）。"""

    def _fake_plugin(self, store):
        class DB:
            def kv_get(self, k):
                return store.get(k)

            def kv_set(self, k, v):
                store[k] = v

        class P:
            db = DB()
            amo_psyche = None

            def cfg_bool(self, key, default=True):
                return default

        return P()

    def test_setup_absorb_and_tick(self):
        from amo_core import state_wiring as sw
        store = {}
        p = self._fake_plugin(store)
        eng = sw.setup_psyche(p)
        self.assertIsNotNone(eng)
        self.assertIs(sw.psyche_of(p), eng)
        sw.psyche_absorb(p, "user_message", umo="u1", text="在吗")
        self.assertEqual(len(eng.state.episodes) >= 1, True)
        sw.psyche_absorb(p, "action_outcome", kind="x", ok=False,
                         lesson="记一笔")
        self.assertTrue(eng.state.lessons)
        sw.psyche_tick(p)
        self.assertTrue(store.get(sw.PSYCHE_KEY))

    def test_setup_disabled_by_config(self):
        from amo_core import state_wiring as sw

        class P:
            db = None
            amo_psyche = None

            def cfg_bool(self, key, default=True):
                return False

        p = P()
        self.assertIsNone(sw.setup_psyche(p))
        self.assertEqual(sw.psyche_absorb(p, "user_message"), {})


if __name__ == "__main__":
    unittest.main(verbosity=2)