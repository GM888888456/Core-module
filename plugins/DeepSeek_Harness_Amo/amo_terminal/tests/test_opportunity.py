# -*- coding: utf-8 -*-
"""机会引擎：场景权重 / 指数间隔 / 状态判定。

    python -m pytest tests/test_opportunity.py -q
"""

from __future__ import annotations

import importlib.util
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def load():
    path = os.path.join(ROOT, "amo_core", "opportunity.py")
    spec = importlib.util.spec_from_file_location("amo_opportunity", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


O = load()

WORK = {"category": "work", "zone": "office", "activity": "开会", "place": "公司"}
CAFE = {"category": "life", "zone": "cafe", "activity": "在咖啡店坐着", "place": "街角咖啡"}
MEAL = {"category": "meal", "zone": "restaurant", "activity": "吃午饭", "place": "食堂"}
SLEEP = {"category": "sleep", "zone": "bedroom", "activity": "睡觉", "place": "家"}


class WeightTest(unittest.TestCase):
    def test_office_is_mostly_quiet(self):
        self.assertGreater(O.weights_for(WORK)[O.KIND_QUIET], 0.8)
        self.assertLess(O.weights_for(WORK)[O.KIND_PHOTO], 0.05)

    def test_cafe_is_lively(self):
        weights = O.weights_for(CAFE)
        self.assertGreater(weights[O.KIND_PHOTO], weights[O.KIND_QUIET])
        self.assertGreater(weights[O.KIND_CHAT], 0.25)

    def test_bedroom_is_quiet(self):
        self.assertGreaterEqual(O.weights_for(SLEEP)[O.KIND_QUIET], 0.6)

    def test_unknown_category_falls_back(self):
        self.assertEqual(set(O.weights_for({"category": "nope"})), set(O.KINDS))


class PickTest(unittest.TestCase):
    def _dist(self, activity):
        counts = {}
        for i in range(1000):
            kind = O.pick_kind(activity, i / 1000.0)
            counts[kind] = counts.get(kind, 0) + 1
        return counts

    def test_work_distribution_is_mostly_quiet(self):
        counts = self._dist(WORK)
        self.assertGreater(counts.get(O.KIND_QUIET, 0), 800)
        self.assertLess(counts.get(O.KIND_PHOTO, 0), 60)

    def test_cafe_gets_photo_and_chat(self):
        counts = self._dist(CAFE)
        self.assertGreater(counts.get(O.KIND_PHOTO, 0), 250)
        self.assertGreater(counts.get(O.KIND_CHAT, 0), 250)

    def test_roll_bounds(self):
        self.assertEqual(O.pick_kind(WORK, -1), O.pick_kind(WORK, 0))
        self.assertEqual(O.pick_kind(WORK, 2), O.KIND_QUIET)


class GapTest(unittest.TestCase):
    def test_min_and_max(self):
        self.assertEqual(O.gap_seconds(0.0, mean=45, min_minutes=8, max_minutes=120), 480)
        self.assertEqual(O.gap_seconds(0.999, mean=45, min_minutes=8, max_minutes=120), 7200)

    def test_exponential_is_clustered(self):
        short = sum(1 for i in range(1000)
                    if O.gap_seconds(i / 1000.0, mean=45, min_minutes=1, max_minutes=600) < 45 * 60)
        self.assertGreater(short, 600)

    def test_scene_too_short_returns_none(self):
        self.assertIsNone(O.gap_seconds(0.9, mean=45, min_minutes=8, max_minutes=120,
                                        remaining_minutes=10))
        self.assertIsNotNone(O.gap_seconds(0.0, mean=45, min_minutes=8, max_minutes=120,
                                           remaining_minutes=60))

    def test_mean_by_scene(self):
        self.assertGreater(O.mean_minutes(WORK, 45), O.mean_minutes(MEAL, 45))


class JudgeTest(unittest.TestCase):
    def test_quiet_never_acts(self):
        self.assertFalse(O.judge(O.KIND_QUIET)["act"])

    def test_sleeping_and_quiet_clock_block_everything(self):
        for kind in (O.KIND_PHOTO, O.KIND_CHAT, O.KIND_SOCIAL):
            self.assertFalse(O.judge(kind, sleeping=True)["act"])
            self.assertFalse(O.judge(kind, quiet=True)["act"])

    def test_photo_respects_gap_and_quota(self):
        self.assertFalse(O.judge(O.KIND_PHOTO, since_photo=600)["act"])
        self.assertFalse(O.judge(O.KIND_PHOTO, daily_photo=10, max_photo=10)["act"])
        row = O.judge(O.KIND_PHOTO, since_photo=99999, daily_photo=0,
                      roll=0.1, photo_prob=0.28)
        self.assertTrue(row["act"])

    def test_photo_needs_probability(self):
        self.assertFalse(O.judge(O.KIND_PHOTO, since_photo=99999, roll=0.5,
                                 photo_prob=0.28)["act"])

    def test_photo_waits_when_he_just_talked(self):
        self.assertFalse(O.judge(O.KIND_PHOTO, since_photo=99999, since_his_msg=30,
                                 roll=0.0, photo_prob=1.0)["act"])

    def test_chat_respects_gap_and_daily(self):
        self.assertFalse(O.judge(O.KIND_CHAT, since_chat=600)["act"])
        self.assertFalse(O.judge(O.KIND_CHAT, daily_chat=3, max_chat=3)["act"])
        self.assertFalse(O.judge(O.KIND_CHAT, since_his_msg=30)["act"])
        self.assertTrue(O.judge(O.KIND_CHAT, since_chat=99999, roll=0.1)["act"])

    def test_chat_gets_bonus_when_he_is_around(self):
        base = O.judge(O.KIND_CHAT, since_chat=99999, roll=0.0)["score"]
        near = O.judge(O.KIND_CHAT, since_chat=99999, since_his_msg=1200, roll=0.0)["score"]
        self.assertGreater(near, base)

    def test_social_respects_gap_and_daily(self):
        self.assertFalse(O.judge(O.KIND_SOCIAL, since_social=1000)["act"])
        self.assertFalse(O.judge(O.KIND_SOCIAL, daily_social=1, max_social=1)["act"])
        self.assertTrue(O.judge(O.KIND_SOCIAL, since_social=99999, roll=0.1)["act"])

    def test_low_energy_lowers_score(self):
        tired = O.judge(O.KIND_CHAT, since_chat=99999, energy=0.1, roll=0.0)["score"]
        fresh = O.judge(O.KIND_CHAT, since_chat=99999, energy=0.9, roll=0.0)["score"]
        self.assertGreater(fresh, tired)


if __name__ == "__main__":
    unittest.main()
