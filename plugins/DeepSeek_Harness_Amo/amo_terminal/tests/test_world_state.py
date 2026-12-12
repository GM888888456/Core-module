# -*- coding: utf-8 -*-
"""世界状态四层：时间线 / 场景 / 外观 / 行为。

    python -m pytest tests/test_world_state.py -q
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
    path = os.path.join(ROOT, "amo_core", "world_state.py")
    spec = importlib.util.spec_from_file_location("amo_world_state", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


W = load()

WORK = {"start": "09:00", "end": "12:00", "activity": "上班", "place": "公司",
        "zone": "office", "category": "work", "outfit": "白衬衫，黑西裤"}
SLEEP = {"start": "23:00", "end": "07:00", "activity": "睡觉", "place": "家",
         "zone": "bedroom", "category": "sleep", "outfit": "寝衣"}
MEAL = {"start": "12:00", "end": "13:00", "activity": "吃午饭", "place": "公司附近",
        "zone": "restaurant", "category": "meal", "outfit": "白衬衫，黑西裤"}


class HairstyleTest(unittest.TestCase):
    def test_same_day_is_stable(self):
        first = W.hairstyle_for(WORK, "2026-12-04")
        for _ in range(5):
            self.assertEqual(W.hairstyle_for(WORK, "2026-12-04"), first)

    def test_changes_across_days(self):
        seen = {W.hairstyle_for(WORK, "2026-12-%02d" % day) for day in range(1, 15)}
        self.assertGreaterEqual(len(seen), 2)

    def test_sleep_hair_is_loose(self):
        self.assertIn("散", W.hairstyle_for(SLEEP, "2026-12-04"))

    def test_no_category_still_gives_a_value(self):
        self.assertTrue(W.hairstyle_for({}, "2026-12-04"))


class BehaviorTest(unittest.TestCase):
    def test_sleep_is_quiet(self):
        row = W.behavior_for(SLEEP)
        self.assertFalse(row["available"])
        self.assertFalse(row["proactive"])
        self.assertFalse(row["photo"])

    def test_work_is_busy_but_reachable(self):
        row = W.behavior_for(WORK)
        self.assertTrue(row["available"])
        self.assertFalse(row["proactive"])
        self.assertFalse(row["photo"])

    def test_meal_is_open(self):
        row = W.behavior_for(MEAL)
        self.assertTrue(row["available"])
        self.assertTrue(row["photo"])
        self.assertTrue(row["proactive"])

    def test_returns_copy(self):
        row = W.behavior_for(MEAL)
        row["photo"] = False
        self.assertTrue(W.behavior_for(MEAL)["photo"])


class DecorateTest(unittest.TestCase):
    def test_four_layers_present(self):
        item = W.decorate(WORK, "2026-12-04")
        self.assertEqual(item["place"], "公司")
        self.assertEqual(item["scene"]["zone"], "office")
        self.assertEqual(item["appearance"]["outfit"], "白衬衫，黑西裤")
        self.assertTrue(item["appearance"]["hairstyle"])
        self.assertIn("photo", item["behavior"])

    def test_does_not_mutate_input(self):
        source = dict(WORK)
        W.decorate(source, "2026-12-04")
        self.assertNotIn("appearance", source)
        self.assertNotIn("hairstyle", source)

    def test_keeps_existing_hairstyle(self):
        item = W.decorate(dict(WORK, hairstyle="盘发"), "2026-12-04")
        self.assertEqual(item["hairstyle"], "盘发")
        self.assertEqual(item["appearance"]["hairstyle"], "盘发")


class MinimalTest(unittest.TestCase):
    def test_minimal_keys(self):
        row = W.minimal(WORK)
        self.assertEqual(set(row), {"activity", "scene", "appearance", "behavior", "available"})
        self.assertTrue(row["available"])

    def test_minimal_accepts_raw_activity(self):
        row = W.minimal(SLEEP)
        self.assertFalse(row["available"])

    def test_state_line(self):
        self.assertEqual(W.state_line(WORK), "在公司，上班")
        self.assertEqual(W.state_line({"activity": "发呆"}), "发呆")


class StageTest(unittest.TestCase):
    def test_stage_carries_scene_and_opportunities(self):
        stage = W.new_stage(WORK, "2026-12-04", 1000.0)
        self.assertEqual(stage["key"], W.scene_key(W.decorate(WORK, "2026-12-04")))
        self.assertEqual(stage["place"], "公司")
        self.assertEqual(stage["hairstyle"], W.decorate(WORK, "2026-12-04")["hairstyle"])
        self.assertIn("photo", stage["opportunities"])
        self.assertEqual(stage["end"], "12:00")
        self.assertEqual(stage["opp"], {})

    def test_stage_keeps_scene_end(self):
        stage = W.new_stage(dict(WORK, end="12:00"), "2026-12-04", 0)
        self.assertEqual(stage["end"], "12:00")


class OpportunityTest(unittest.TestCase):
    def test_sleep_has_no_opportunity(self):
        row = W.opportunities(SLEEP)
        self.assertFalse(row["photo"])
        self.assertFalse(row["chat"])

    def test_meal_has_photo_and_chat(self):
        row = W.opportunities(MEAL)
        self.assertTrue(row["photo"])
        self.assertTrue(row["chat"])

    def test_no_outfit_no_photo(self):
        row = W.opportunities(dict(MEAL, outfit=""))
        self.assertFalse(row["photo"])

    def test_scene_key_changes(self):
        a = W.scene_key(WORK)
        b = W.scene_key(dict(WORK, place="咖啡店"))
        self.assertNotEqual(a, b)


if __name__ == "__main__":
    unittest.main()
