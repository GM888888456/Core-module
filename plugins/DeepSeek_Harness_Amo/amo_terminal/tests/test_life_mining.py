# -*- coding: utf-8 -*-
"""生活·日程类移植模块的单元测试：menstrual_cycle / special_days / sleep_ledger。

只测纯函数与文件注入路径，不打真实接口、不写插件默认 data 文件。
"""
from __future__ import annotations

import importlib.util
import json
import os
import random
import sys
import tempfile
import unittest
from datetime import date, datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, filename))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


MC = load("amo_menstrual_cycle", "menstrual_cycle.py")
SD = load("amo_special_days", "special_days.py")
SL = load("amo_sleep_ledger", "sleep_ledger.py")


def tmp_path(name):
    fd, path = tempfile.mkstemp(suffix=".json", prefix="minelife_")
    os.close(fd)
    os.unlink(path)  # 让模块自己建
    return path


class TestMenstrualCycle(unittest.TestCase):
    def test_no_records_returns_blank(self):
        store = MC.CycleStore(tmp_path("m1.json"))
        snap = MC.period_snapshot(store, today=date(2026, 12, 6))
        self.assertEqual(snap["phase"], "非生理期")
        self.assertEqual(snap["day"], 0)
        self.assertEqual(snap["pain"], 0)

    def test_menstrual_phase_and_pain(self):
        path = tmp_path("m2.json")
        store = MC.CycleStore(path)
        store.add_start(date(2026, 12, 1))
        snap = MC.period_snapshot(store, today=date(2026, 12, 2))
        self.assertEqual(snap["phase"], "月经期")
        self.assertEqual(snap["day"], 2)
        self.assertGreaterEqual(snap["pain"], 3)
        self.assertLessEqual(snap["pain"], 10)
        self.assertTrue(snap["next_start"])

    def test_cycle_length_median_and_outlier(self):
        periods = [
            (date(2026, 1, 1), None), (date(2026, 1, 29), None),
            (date(2026, 2, 26), None), (date(2026, 3, 26), None),
            (date(2026, 6, 1), None),  # 漏记一次造成的近翻倍离群
        ]
        length, real = MC.estimate_cycle_length(periods, 28)
        self.assertTrue(real)
        self.assertEqual(length, 28)  # 离群被剔除后中位数仍是 28

    def test_phase_bounds_cover_cycle(self):
        for day in range(1, 29):
            phase = MC._phase_key_for(float(day), 28, 5)
            self.assertIn(phase, MC.PHASE_ORDER)

    def test_emotion_deterministic_same_day(self):
        a = MC.emotion_dict(14.0, "seed", date(2026, 12, 6))
        b = MC.emotion_dict(14.0, "seed", date(2026, 12, 6))
        self.assertEqual(a, b)
        self.assertTrue(0.0 <= a["pain"] <= 1.0)

    def test_prompt_summary_empty_when_blank(self):
        self.assertEqual(MC.prompt_summary({"phase": "非生理期"}), "")
        line = MC.prompt_summary({"phase": "月经期", "phase_day": 2,
                                  "pain": 6, "days_to_next": 20})
        self.assertIn("月经期", line)
        self.assertIn("腹部坠痛", line)

    def test_store_roundtrip(self):
        path = tmp_path("m3.json")
        store = MC.CycleStore(path)
        store.add_start("2026-11-01")
        store.add_end("2026-11-01", "2026-11-05")
        store2 = MC.CycleStore(path)
        periods = store2.sorted_periods()
        self.assertEqual(len(periods), 1)
        self.assertEqual(periods[0][1], date(2026, 11, 5))
        self.assertEqual(MC.estimate_bleed_days(periods, 5), 5)


class TestSpecialDays(unittest.TestCase):
    def test_rule_parsing_and_matching(self):
        rule = SD.parse_rule({"type": "annual", "mmdd": "5-1"})
        self.assertEqual(rule["mmdd"], "05-01")
        self.assertTrue(SD.rule_matches(rule, date(2026, 5, 1)))
        self.assertFalse(SD.rule_matches(rule, date(2026, 5, 2)))

    def test_nth_weekday_mothers_day(self):
        rule = {"type": "nth_weekday", "month": 5, "weekday": 7, "n": 2}
        self.assertTrue(SD.rule_matches(rule, date(2026, 5, 10)))  # 5月第2个周日
        self.assertFalse(SD.rule_matches(rule, date(2026, 5, 17)))
        self.assertFalse(SD.rule_matches(rule, date(2026, 6, 10)))

    def test_one_time_expired(self):
        rule = SD.parse_rule({"type": "one_time", "date": "2025-01-29"})
        self.assertTrue(SD.rule_matches(rule, date(2025, 1, 29)))
        self.assertFalse(SD.rule_matches(rule, date(2026, 1, 29)))

    def test_bad_rule_raises(self):
        with self.assertRaises(ValueError):
            SD.parse_rule({"type": "annual", "mmdd": "13-99"})
        with self.assertRaises(ValueError):
            SD.parse_rule({"type": "lunar"})

    def test_store_custom_overrides_builtin(self):
        path = tmp_path("s1.json")
        store = SD.SpecialDayStore(path)
        store.add({"id": "cn_christmas", "name": "平安夜加餐", "tone": "festive",
                   "rule": {"type": "annual", "mmdd": "12-24"}})
        days = {d["id"]: d for d in store.all_days()}
        self.assertEqual(days["cn_christmas"]["name"], "平安夜加餐")
        self.assertEqual(days["cn_christmas"]["source"], "custom")
        # 重新加载仍认
        store2 = SD.SpecialDayStore(path)
        self.assertTrue(store2.remove("cn_christmas"))
        days2 = {d["id"]: d for d in store2.all_days()}
        self.assertEqual(days2["cn_christmas"]["name"], "平安夜")

    def test_matches_and_upcoming(self):
        store = SD.SpecialDayStore(tmp_path("s2.json"))
        hits = store.matches_on(date(2026, 10, 1))
        self.assertIn("国庆节", [h["name"] for h in hits])
        upcoming = store.upcoming(400, today=date(2026, 1, 1))
        self.assertTrue(any(u["name"] == "国庆节" for u in upcoming))

    def test_prompt_block_solemn_suppresses_meme(self):
        matches = [
            {"name": "某纪念日", "tone": "solemn", "priority": 60,
             "rule": {"type": "annual", "mmdd": "07-20"}, "description": ""},
            {"name": "光棍节", "tone": "meme", "priority": 40,
             "rule": {"type": "annual", "mmdd": "11-11"}, "description": ""},
        ]
        block = SD.build_prompt_block(matches, current=date(2026, 7, 20))
        self.assertIsNotNone(block)
        self.assertIn("某纪念日", block)
        self.assertNotIn("光棍节", block)  # solemn 在场压 meme
        self.assertIn("保持庄重", block)
        self.assertIsNone(SD.build_prompt_block([]))

    def test_tone_normalization(self):
        self.assertEqual(SD.normalize_tone("节日"), "festive")
        self.assertEqual(SD.normalize_tone("纪念"), "solemn")
        self.assertEqual(SD.normalize_tone("", "neutral"), "neutral")


class TestSleepLedger(unittest.TestCase):
    def _ledger(self):
        return SL.SleepLedger(tmp_path("l1.json"))

    def test_deficit_and_grace_ladder(self):
        ledger = self._ledger()
        self.assertEqual(ledger.grace_allowance_min(), 240.0)  # 无亏空→4h
        # 03:00 才睡、只睡 4h → 亏空 210 分钟 → 落 3~6h 档（90 分钟）
        base = datetime(2026, 12, 5, 3, 0).timestamp()
        ledger.record_night(base, base + 4 * 3600, today=date(2026, 12, 5))
        self.assertGreaterEqual(ledger.deficit(date(2026, 12, 5)), 180)
        self.assertEqual(ledger.grace_allowance_min(date(2026, 12, 5)), 90.0)

    def test_nap_relieves_deficit(self):
        ledger = self._ledger()
        base = datetime(2026, 12, 5, 1, 30).timestamp()
        ledger.record_night(base, base + 5 * 3600, today=date(2026, 12, 5))
        before = ledger.deficit(date(2026, 12, 6))
        relieved = ledger.record_nap(300, today=date(2026, 12, 6))
        self.assertEqual(relieved, 120.0)  # 300×0.4
        self.assertEqual(ledger.deficit(date(2026, 12, 6)),
                         round(before - 120.0, 1))

    def test_nap_relieve_cap(self):
        ledger = self._ledger()
        self.assertEqual(ledger.record_nap(1000, today=date(2026, 12, 6)),
                         SL.NAP_RELIEVE_CAP)

    def test_stayup_tiers(self):
        self.assertEqual(SL.SleepLedger.stayup_tier_of(0), 0)
        self.assertEqual(SL.SleepLedger.stayup_tier_of(45), 1)
        self.assertEqual(SL.SleepLedger.stayup_tier_of(60), 2)
        self.assertEqual(SL.SleepLedger.stayup_tier_of(240), 3)

    def test_grace_level_climbs_and_forces_heavy(self):
        ledger = self._ledger()
        now = 100000.0
        grace = {"bed_ts": now, "hard_cap": now + 240 * 60,
                 "step_min": 45.0, "start_level": 1}
        self.assertEqual(ledger.grace_level(now, grace), 1)
        self.assertEqual(ledger.grace_level(now + 90 * 60, grace), 3)  # 2档
        # 最后 30 分钟必到 3 档
        self.assertEqual(ledger.grace_level(now + 230 * 60, grace), 3)

    def test_grace_start_fast_when_deficit(self):
        ledger = self._ledger()
        base = datetime(2026, 12, 5, 2, 0).timestamp()
        ledger.record_night(base, base + 4 * 3600, today=date(2026, 12, 5))
        rng = random.Random(7)
        grace = ledger.grace_start(200000.0, 90.0, insomnia_last=False, rng=rng)
        self.assertGreaterEqual(grace["start_level"], 2)  # 亏空≥3h 起点+1
        self.assertLessEqual(grace["step_min"], 30.0)    # 间隔减半

    def test_night_debt_reason_and_morning_fact(self):
        ledger = self._ledger()
        self.assertIsNone(ledger.night_debt_reason())
        # 正常睡 8 小时、01:00 前入睡 → 无欠觉原因
        ok_bed = datetime(2026, 12, 5, 22, 30).timestamp()
        ledger.record_night(ok_bed, ok_bed + 8 * 3600, today=date(2026, 12, 5))
        self.assertIsNone(ledger.night_debt_reason())
        # 失眠夜 → 有原因
        bad_bed = datetime(2026, 12, 5, 2, 30).timestamp()
        ledger.record_night(bad_bed, bad_bed + 4 * 3600, insomnia=True,
                            today=date(2026, 12, 6))
        reason = ledger.night_debt_reason()
        self.assertIsNotNone(reason)
        self.assertEqual(reason[0], "02:30")
        self.assertIn("只睡了", reason[1])

    def test_drowsy_gate_throttles(self):
        ledger = self._ledger()
        today = date(2026, 12, 6)
        self.assertTrue(ledger.drowsy_gate(today))
        self.assertTrue(ledger.drowsy_gate(today))
        self.assertTrue(ledger.drowsy_gate(today))
        self.assertFalse(ledger.drowsy_gate(today))  # 当日第 4 次被节流
        self.assertTrue(ledger.drowsy_gate(date(2026, 12, 7)))  # 隔天重置

    def test_ledger_prunes_after_7_days(self):
        ledger = self._ledger()
        old = datetime(2026, 11, 1, 2, 0).timestamp()
        ledger.record_night(old, old + 4 * 3600, today=date(2026, 11, 1))
        ledger.record_night(datetime(2026, 12, 5, 2, 0).timestamp(),
                            datetime(2026, 12, 5, 6, 0).timestamp(),
                            today=date(2026, 12, 5))
        self.assertEqual(ledger.deficit(date(2026, 12, 6)),
                         ledger.deficit())  # 旧条目已被剪掉
        data = ledger.load()
        self.assertEqual(len(data["nights"]), 1)

    def test_persistence_roundtrip(self):
        path = tmp_path("l2.json")
        ledger = SL.SleepLedger(path)
        base = datetime(2026, 12, 5, 1, 30).timestamp()
        ledger.record_night(base, base + 5 * 3600, today=date(2026, 12, 5))
        again = SL.SleepLedger(path)
        self.assertEqual(again.deficit(date(2026, 12, 5)),
                         ledger.deficit(date(2026, 12, 5)))


if __name__ == "__main__":
    unittest.main(verbosity=2)