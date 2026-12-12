# -*- coding: utf-8 -*-
"""心相状态机回归测试（纯本地，不依赖 AstrBot）。

覆盖：初始化 / 默认平静 / 普通刺激 / 强刺激穿透 / 迟滞 / 停留期 /
衰减 / 关注点 TTL / 关系升降级与迟滞 / 0~1 clamp / 时间回拨 /
数据恢复 / 空数据 / 损坏数据 / 保存节流 / 旧数据迁移。

时间一律走 FakeClock —— 测试绝不能依赖 time.time()（2026-11-30 踩过）。
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import unittest


HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, path))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


MS = load("amo_mental_state", "amo_core/mental_state.py")

T0 = 1764547200  # 2026-12-01 00:00:00 UTC 附近，固定值即可


class FakeClock:
    def __init__(self, now=T0):
        self.now = float(now)

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += float(seconds)
        return self.now


class MemStore:
    """模拟 kv 表：读写都做 JSON 深拷贝，行为和 sqlite 保持一致。"""

    def __init__(self, value=None):
        self.value = json.loads(json.dumps(value)) if value is not None else None
        self.writes = 0

    def kv_get(self, key, default=None):
        return json.loads(json.dumps(self.value)) if self.value is not None else default

    def kv_set(self, key, value):
        self.value = json.loads(json.dumps(value))
        self.writes += 1


def make(clock=None, store=None):
    clock = clock or FakeClock()
    ms = MS.MentalState(store or MemStore(), now=clock)
    ms.load()
    return ms


class InitTest(unittest.TestCase):
    def test_default_is_calm(self):
        ms = make()
        self.assertEqual(ms.data["emotion"]["state"], MS.CALM)
        self.assertTrue(ms.fresh)
        self.assertEqual(ms.data["schema_version"], MS.SCHEMA_VERSION)

    def test_axes_and_relation_in_sync(self):
        ms = make()
        ms.bump_axis("trust", 0.2)
        ms.evaluate_state()
        self.assertAlmostEqual(ms.data["relation"]["trust"], ms.data["axes"]["trust"], places=6)
        self.assertAlmostEqual(ms.data["relation"]["security"], ms.data["axes"]["security"], places=6)

    def test_clamp(self):
        ms = make()
        ms.bump_axis("valence", 5)
        self.assertEqual(ms.data["axes"]["valence"], 1.0)
        ms.bump_axis("valence", -5)
        self.assertEqual(ms.data["axes"]["valence"], 0.0)

    def test_physiology_only_value(self):
        ms = make()
        ms.set_physiology(pain=0.4)
        self.assertAlmostEqual(ms.data["physiology"]["pain"], 0.4, places=3)

    def test_calm_summary_has_no_adverb(self):
        ms = make()
        text = ms.summary()
        self.assertTrue(text.startswith("心情：平静"))
        self.assertNotIn("很平静", text)
        self.assertNotIn("有点平静", text)
        self.assertNotIn("比较平静", text)


class EmotionTest(unittest.TestCase):
    def test_mild_event_does_not_switch(self):
        # 极小的事件（轴只动一点点）不该换脸；「被夸」在新刻度下已经够得着开心，
        # 见 test_compliment_makes_her_cheerful。
        clock = FakeClock()
        ms = make(clock)
        clock.advance(MS.MIN_DWELL + 5)
        ms.bump_axis("valence", 0.03)
        ms.evaluate_state()
        self.assertEqual(ms.data["emotion"]["state"], MS.CALM)

    def test_compliment_makes_her_cheerful(self):
        clock = FakeClock()
        ms = make(clock)
        clock.advance(MS.MIN_DWELL + 5)
        ms.apply("被夸", weight=1.0)
        self.assertEqual(ms.data["emotion"]["state"], MS.CHEERFUL)

    def test_strong_stimulus_breaks_dwell(self):
        clock = FakeClock()
        ms = make(clock)
        # 刚初始化、停留时间远不到 MIN_DWELL，但强刺激必须能穿透
        ms.bump_axis("stress", 0.75)
        ms.bump_axis("tension", 0.80)
        ms.bump_axis("arousal", 0.65)
        ms.evaluate_state()
        self.assertEqual(ms.data["emotion"]["state"], MS.IRRITATED)
        self.assertEqual(ms.data["emotion"]["switch_reason"], "event")

    def test_dwell_blocks_normal_switch(self):
        clock = FakeClock()
        ms = make(clock)
        # 烦躁分数已经领先，但差距没到 STRONG_BREAK：停留期不到 90 秒就该压住
        # （2026-12-01 第二轮改刻度后，这里的刺激换成「中等」量级；
        #  原来那组在新刻度下已经算强刺激，归 test_strong_stimulus_breaks_dwell 管）
        ms.bump_axis("stress", 0.25)
        ms.bump_axis("arousal", 0.20)
        ms.bump_axis("tension", 0.10)
        ms.evaluate_state()
        self.assertEqual(ms.data["emotion"]["state"], MS.CALM)
        clock.advance(MS.MIN_DWELL + 5)
        ms.evaluate_state()
        self.assertEqual(ms.data["emotion"]["state"], MS.IRRITATED)

    def test_scolded_switches_to_a_real_emotion(self):
        # 2026-12-01 用户口径：不能被夸被凶都一样「平静」
        clock = FakeClock()
        ms = make(clock)
        clock.advance(MS.MIN_DWELL + 5)
        ms.apply("被凶", weight=1.0)
        self.assertNotEqual(ms.data["emotion"]["state"], MS.CALM)

    def test_hysteresis_margin(self):
        clock = FakeClock()
        ms = make(clock)
        clock.advance(ms.MIN_DWELL + 5 if hasattr(ms, "MIN_DWELL") else 100)
        # 只比当前状态高一点点，不该换
        ms.bump_axis("stress", 0.06)
        ms.evaluate_state()
        self.assertEqual(ms.data["emotion"]["state"], MS.CALM)

    def test_decay_and_release(self):
        clock = FakeClock()
        ms = make(clock)
        ms.bump_axis("stress", 0.75)
        ms.bump_axis("tension", 0.80)
        ms.bump_axis("arousal", 0.45)
        ms.evaluate_state()
        self.assertEqual(ms.data["emotion"]["state"], MS.IRRITATED)
        clock.advance(4 * 3600)  # 四小时不理她，情绪该回平静
        ms.tick()
        self.assertEqual(ms.data["emotion"]["state"], MS.CALM)

    def test_intensity_decays(self):
        clock = FakeClock()
        ms = make(clock)
        ms.data["emotion"]["intensity"] = 1.0
        clock.advance(MS.INTENSITY_HALF_LIFE)
        ms.tick()
        self.assertLess(ms.data["emotion"]["intensity"], 0.8)


class DecayTest(unittest.TestCase):
    def test_attachment_decays(self):
        clock = FakeClock()
        ms = make(clock)
        ms.bump_axis("attachment", 0.35)  # 0.55 -> 0.90
        clock.advance(7200)               # 依恋半衰期 2 小时
        ms.tick()
        self.assertAlmostEqual(ms.data["axes"]["attachment"], 0.725, places=2)

    def test_stress_decays(self):
        clock = FakeClock()
        ms = make(clock)
        ms.bump_axis("stress", 0.65)      # 0.25 -> 0.90
        clock.advance(1800)
        ms.tick()
        self.assertAlmostEqual(ms.data["axes"]["stress"], 0.56, places=2)

    def test_drive_decays(self):
        clock = FakeClock()
        ms = make(clock)
        ms.bump_drive("proximity", 0.60)  # 0.30 -> 0.90
        clock.advance(2400)
        ms.tick()
        self.assertAlmostEqual(ms.data["drives"]["proximity"], 0.60, places=2)

    def test_time_rollback_is_safe(self):
        clock = FakeClock()
        ms = make(clock)
        ms.apply("被凶", weight=2.0)
        state = ms.data["emotion"]["state"]
        ms.tick(now=clock.now - 7200)  # 时间倒退
        self.assertEqual(ms.data["emotion"]["state"], state)
        self.assertGreaterEqual(ms.data["axes"]["stress"], 0.0)


class FocusTest(unittest.TestCase):
    def test_focus_expires(self):
        clock = FakeClock()
        ms = make(clock)
        ms.set_focus("等他下班", kind="short")
        self.assertIn("在意：等他下班", ms.summary())
        clock.advance(MS.FOCUS_TTL["short"] + 1)
        ms.tick()
        self.assertEqual(ms.data["focus"]["text"], "")
        self.assertNotIn("在意", ms.summary())

    def test_focus_ttl_is_capped(self):
        clock = FakeClock()
        ms = make(clock)
        ms.set_focus("永远在意", ttl=10 ** 9)
        self.assertLessEqual(ms.data["focus"]["until"], int(clock.now) + MS.FOCUS_MAX_TTL)

    def test_summary_ignores_expired_focus_without_tick(self):
        clock = FakeClock()
        ms = make(clock)
        ms.set_focus("刚才的事", kind="short")
        clock.advance(MS.FOCUS_TTL["short"] + 1)
        self.assertNotIn("在意", ms.summary())


class RelationTest(unittest.TestCase):
    def _raise_axes(self, ms):
        for name in ("attachment", "trust", "security"):
            ms.bump_axis(name, 0.40)
        ms.bump_axis("tension", -0.20)

    def _lower_axes(self, ms):
        for name in ("attachment", "trust", "security"):
            ms.bump_axis(name, -0.40)

    def test_upgrade_needs_time_and_multi_axis(self):
        clock = FakeClock()
        ms = make(clock)
        clock.advance(MS.RELATION_MIN_DWELL + 10)
        self._raise_axes(ms)
        ms.evaluate_state()                     # 开始计时，不立刻升级
        self.assertEqual(ms.data["relation"]["stage"], "亲近")
        clock.advance(MS.RELATION_UP_HOLD + 10)
        self._raise_axes(ms)                    # 持续满足（没有 tick，不会被衰减带走）
        ms.evaluate_state()
        self.assertEqual(ms.data["relation"]["stage"], "依恋")

    def test_high_attachment_low_security_does_not_upgrade(self):
        clock = FakeClock()
        ms = make(clock)
        clock.advance(MS.RELATION_MIN_DWELL + 10)
        ms.bump_axis("attachment", 0.45)        # 依恋 1.0
        ms.bump_axis("trust", -0.35)            # 信任 0.20
        ms.bump_axis("security", -0.45)         # 安全感 0.15
        ms.evaluate_state()
        clock.advance(MS.RELATION_UP_HOLD * 2)
        ms.evaluate_state()
        self.assertEqual(ms.data["relation"]["stage"], "亲近")

    def test_downgrade_needs_time(self):
        clock = FakeClock()
        ms = make(clock)
        clock.advance(MS.RELATION_MIN_DWELL + 10)
        self._lower_axes(ms)
        ms.evaluate_state()
        self.assertEqual(ms.data["relation"]["stage"], "亲近")  # 一次冲突/低谷不够
        clock.advance(MS.RELATION_DOWN_HOLD + 10)
        self._lower_axes(ms)
        ms.evaluate_state()
        self.assertEqual(ms.data["relation"]["stage"], "熟悉")

    def test_hysteresis_band_keeps_stage(self):
        clock = FakeClock()
        ms = make(clock)
        clock.advance(MS.RELATION_MIN_DWELL + 10)
        ms.bump_axis("attachment", -0.10)       # 分数仍落在 0.40~0.65 之间
        ms.evaluate_state()
        self.assertEqual(ms.data["relation"]["stage"], "亲近")

    def test_single_conflict_does_not_drop_stage(self):
        clock = FakeClock()
        ms = make(clock)
        ms.apply("争执", weight=2.5)
        ms.evaluate_state()
        self.assertEqual(ms.data["relation"]["stage"], "亲近")

    def test_relation_score_uses_three_axes(self):
        ms = make()
        ms.bump_axis("attachment", 0.20)
        score_a = ms.relation_score()
        ms.bump_axis("trust", 0.20)
        self.assertGreater(ms.relation_score(), score_a)


class PersistenceTest(unittest.TestCase):
    def test_roundtrip(self):
        clock = FakeClock()
        store = MemStore()
        ms = make(clock, store)
        ms.set_focus("改代码", kind="important")
        ms.apply("被夸", weight=2.0)
        ms.maybe_save(force=True)
        self.assertGreaterEqual(store.writes, 1)

        ms2 = MS.MentalState(store, now=clock)
        ms2.load()
        self.assertFalse(ms2.fresh)
        self.assertEqual(ms2.data["axes"]["valence"], ms.data["axes"]["valence"])
        self.assertEqual(ms2.data["focus"]["text"], "改代码")

    def test_save_throttle_for_ordinary_change(self):
        clock = FakeClock()
        store = MemStore()
        ms = make(clock, store)
        ms.save()                               # 先建立保存基线
        base = store.writes
        ms.bump_axis("valence", 0.05)
        ms.maybe_save()
        self.assertEqual(store.writes, base)    # 60 秒内不写
        clock.advance(MS.SAVE_THROTTLE + 1)
        ms.maybe_save()
        self.assertEqual(store.writes, base + 1)

    def test_major_change_saves_immediately(self):
        clock = FakeClock()
        store = MemStore()
        ms = make(clock, store)
        ms.bump_axis("stress", 0.75)
        ms.bump_axis("tension", 0.80)
        ms.bump_axis("arousal", 0.65)
        ms.evaluate_state()
        ms.maybe_save()
        self.assertEqual(store.writes, 1)       # 重大变化不等 60 秒

    def test_tick_does_not_write_every_poll(self):
        clock = FakeClock()
        store = MemStore()
        ms = make(clock, store)
        for _ in range(10):
            clock.advance(5)
            ms.tick()
            ms.maybe_save()
        self.assertLessEqual(store.writes, 1)   # 50 秒内最多一次

    def test_empty_store_is_fine(self):
        ms = MS.MentalState(None)
        ms.load()
        self.assertEqual(ms.data["emotion"]["state"], MS.CALM)

    def test_corrupt_store_is_fine(self):
        store = MemStore({"emotion": "bad", "axes": "bad", "relation": [], "focus": 3})
        ms = MS.MentalState(store, now=FakeClock())
        ms.load()
        self.assertEqual(ms.data["emotion"]["state"], MS.CALM)
        self.assertIn("valence", ms.data["axes"])
        self.assertEqual(ms.data["relation"]["stage"], "亲近")

    def test_missing_new_fields_are_filled(self):
        old = {
            "version": 1,
            "emotion": {"state": MS.CHEERFUL, "intensity": 0.5, "since": T0},
            "axes": {"valence": 0.8, "arousal": 0.5, "attachment": 0.6},
        }
        ms = MS.MentalState(MemStore(old), now=FakeClock())
        ms.load()
        self.assertEqual(ms.data["emotion"]["state"], MS.CHEERFUL)
        self.assertIn("security", ms.data["axes"])
        self.assertEqual(ms.data["schema_version"], MS.SCHEMA_VERSION)
        self.assertEqual(ms.data["meta"]["migrated_from_legacy"], "stored")

    def test_legacy_migration_runs_once(self):
        clock = FakeClock()
        store = MemStore()
        ms = make(clock, store)
        feel = {"joy": 70, "sadness": 20, "anger": 10, "fear": 10,
                "love": 80, "surprise": 30, "energy": 80, "hunger": 40, "base": 34}
        self.assertTrue(ms.migrate_legacy(feel))
        self.assertEqual(store.writes, 1)
        self.assertEqual(ms.data["meta"]["migrated_from_legacy"], "legacy")
        before = ms.data["axes"]["attachment"]
        self.assertFalse(ms.migrate_legacy({"love": 0, "joy": 0, "base": 34}))
        self.assertEqual(ms.data["axes"]["attachment"], before)

    def test_legacy_migration_without_data_marks_done(self):
        clock = FakeClock()
        store = MemStore()
        ms = make(clock, store)
        self.assertFalse(ms.migrate_legacy({}))
        self.assertEqual(ms.data["meta"]["migrated_from_legacy"], "none")
        self.assertEqual(store.writes, 1)


if __name__ == "__main__":
    unittest.main()
