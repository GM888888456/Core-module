# -*- coding: utf-8 -*-
"""当日着装状态（outfit_day）的单元测试。

因果规则（天气/心情/场合）、发型每日可变、当日锁优先、持久化与读取接口。
"""

from __future__ import annotations

import importlib.util
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def load():
    spec = importlib.util.spec_from_file_location("amo_outfit_day",
                                                  os.path.join(ROOT, "outfit_day.py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


OD = load()


class FakeEngine:
    """假 OutfitEngine：衣柜按 场景×日期 给固定套装，可预置当日锁。"""

    def __init__(self, locked=""):
        self._locked = locked

    def gender(self, persona=""):
        return "女"

    def scene_of(self, item):
        cat = str(item.get("category") or "")
        text = str(item.get("activity") or "")
        if cat == "sleep" or "睡" in text:
            return "sleep"
        if cat == "work":
            return "work"
        if cat in ("play", "social"):
            return "formal" if "约会" in text or "婚礼" in text else "out"
        return "casual"

    def locked_look(self, day):
        return self._locked

    def look_lock_ok(self, outfit):
        return bool(outfit)

    def _pick(self, gender, scene, day, key=""):
        return "衣柜套装·%s·%s" % (scene, day)


class FakeDB:
    def __init__(self):
        self.kv = {}

    def kv_get(self, key, default=None):
        return self.kv.get(key, default)

    def kv_set(self, key, value):
        self.kv[key] = value


RAIN = {"tag": "rain", "text": "小雨", "temp": 12}
SUNNY = {"tag": "cloudy", "text": "多云", "temp": 20}
LOW_MOOD = {"joy": 25, "sadness": 65, "anger": 30, "fear": 25, "love": 30}
GOOD_MOOD = {"joy": 80, "sadness": 10, "anger": 10, "fear": 10, "love": 70}


class WeatherCauseTest(unittest.TestCase):
    def test_rain_gives_umbrella(self):
        umbrella, causes = OD.weather_causes(RAIN)
        self.assertTrue(umbrella)
        self.assertTrue(any("伞" in c for c, _s in causes))
        self.assertTrue(any(s == "weather:rain" for _c, s in causes))

    def test_sunny_no_umbrella(self):
        umbrella, _causes = OD.weather_causes(SUNNY)
        self.assertFalse(umbrella)

    def test_temp_causes(self):
        _u, cold = OD.weather_causes({"tag": "cloudy", "text": "阴", "temp": 3})
        self.assertTrue(any("暖和" in c for c, _s in cold))
        _u, hot = OD.weather_causes({"tag": "cloudy", "text": "晴", "temp": 35})
        self.assertTrue(any("轻薄" in c for c, _s in hot))


class MoodCauseTest(unittest.TestCase):
    def test_low_mood_comfort(self):
        causes = OD.mood_causes(LOW_MOOD)
        self.assertTrue(any("舒服" in c for c, _s in causes))

    def test_good_mood_nice(self):
        causes = OD.mood_causes(GOOD_MOOD)
        self.assertTrue(any("喜欢" in c or "漂亮" in c for c, _s in causes))

    def test_scene_preference_shifts(self):
        self.assertIn("casual", OD.scene_preference(LOW_MOOD)[:2])
        pref = OD.scene_preference(GOOD_MOOD)
        self.assertIn("formal", pref[:2])


class OccasionTest(unittest.TestCase):
    def test_formal_occasion(self):
        causes = OD.occasion_causes(
            {"activity": "参加婚礼", "place": "酒店", "category": "social"})
        self.assertTrue(any("正式" in c for c, _s in causes))

    def test_home_causes(self):
        causes = OD.occasion_causes(
            {"activity": "在家休息", "place": "家", "category": "rest", "zone": "home"})
        self.assertTrue(any("家居服" in c for c, _s in causes))

    def test_sleep_causes(self):
        causes = OD.occasion_causes(
            {"activity": "睡觉", "place": "家", "category": "sleep", "zone": "home"})
        self.assertTrue(any("睡衣" in c for c, _s in causes))


class HairstyleTest(unittest.TestCase):
    def test_rain_prefers_tied(self):
        hair = OD.hairstyle_for_day("2026-12-06", "work", rainy=True)
        self.assertNotEqual(hair, "自然披肩发")  # work 池：低马尾/自然披肩发
        hair2 = OD.hairstyle_for_day("2026-12-07", "social", rainy=True)
        self.assertNotEqual(hair2, "自然披肩发")  # social 池：半扎发/自然披肩发

    def test_varies_by_day(self):
        seen = {OD.hairstyle_for_day("2026-12-%02d" % d, "work") for d in range(1, 21)}
        self.assertGreater(len(seen), 1)  # 发型每天可变

    def test_stable_within_day(self):
        a = OD.hairstyle_for_day("2026-12-06", "work")
        b = OD.hairstyle_for_day("2026-12-06", "work")
        self.assertEqual(a, b)


class BuildDayOutfitTest(unittest.TestCase):
    ITEMS = [
        {"start": "09:00", "end": "12:00", "activity": "上班", "place": "公司",
         "category": "work", "zone": "office"},
        {"start": "19:00", "end": "21:00", "activity": "和朋友约会吃饭", "place": "餐厅",
         "category": "social", "zone": "restaurant"},
    ]

    def test_causal_fields_present(self):
        st = OD.build_day_outfit("2026-12-06", items=self.ITEMS, weather=RAIN,
                                 feel=LOW_MOOD, engine=FakeEngine())
        self.assertTrue(st["umbrella"])
        sources = {c["source"] for c in st["causes"]}
        self.assertIn("weather:rain", sources)
        self.assertIn("mood:low", sources)
        self.assertIn("occasion:formal", sources)
        # 见重要的人 → 主场景往正式靠
        self.assertEqual(st["main_scene"], "formal")

    def test_locked_look_wins(self):
        st = OD.build_day_outfit("2026-12-06", items=self.ITEMS, weather=SUNNY,
                                 feel=GOOD_MOOD, engine=FakeEngine(locked="他买的那条裙子"))
        self.assertEqual(st["scenes"][st["main_scene"]], "他买的那条裙子")

    def test_no_engine_fallback(self):
        st = OD.build_day_outfit("2026-12-06", items=self.ITEMS, weather=SUNNY,
                                 feel=GOOD_MOOD, engine=None)
        self.assertTrue(st["scenes"])
        self.assertTrue(all(v for v in st["scenes"].values()))

    def test_deterministic_same_day(self):
        a = OD.build_day_outfit("2026-12-06", items=self.ITEMS, weather=RAIN,
                                feel=LOW_MOOD, engine=FakeEngine())
        b = OD.build_day_outfit("2026-12-06", items=self.ITEMS, weather=RAIN,
                                feel=LOW_MOOD, engine=FakeEngine())
        self.assertEqual(a["scenes"], b["scenes"])
        self.assertEqual(a["hairstyles"], b["hairstyles"])
        self.assertEqual(a["causes"], b["causes"])


class PersistenceTest(unittest.TestCase):
    def test_ensure_and_get_roundtrip(self):
        db = FakeDB()
        items = [{"start": "10:00", "end": "12:00", "activity": "上班",
                  "place": "公司", "category": "work", "zone": "office"}]
        st1 = OD.ensure_today(db, "2026-12-06", items=items, weather=SUNNY,
                              feel=GOOD_MOOD, engine=FakeEngine())
        self.assertIn("outfit_day_2026-12-06", db.kv)
        self.assertIn("2026-12-06", db.kv["outfit_day_index"])
        # 再读一次：不重算（一天一套不抖）
        items2 = [{"start": "10:00", "end": "12:00", "activity": "逛公园",
                   "place": "公园", "category": "play", "zone": "park"}]
        st2 = OD.get_today_outfit(db, day="2026-12-06", items=items2,
                                  weather=RAIN, feel=LOW_MOOD, engine=FakeEngine())
        self.assertEqual(st2["scenes"], st1["scenes"])
        self.assertIn("current", st2)
        cur = st2["current"]
        self.assertIn("outfit", cur)
        self.assertIn("hairstyle", cur)
        self.assertIsInstance(cur["causes"], list)

    def test_index_trim_to_7(self):
        db = FakeDB()
        for d in range(1, 11):
            OD.ensure_today(db, "2026-12-%02d" % d, items=[], weather=SUNNY,
                            feel=GOOD_MOOD, engine=None)
        self.assertLessEqual(len(db.kv["outfit_day_index"]), 7)


class PromptLineTest(unittest.TestCase):
    def test_prompt_line(self):
        db = FakeDB()
        st = OD.get_today_outfit(db, day="2026-12-06",
                                 items=[{"start": "19:00", "end": "21:00",
                                          "activity": "约会", "place": "餐厅",
                                          "category": "social", "zone": "restaurant"}],
                                 weather=RAIN, feel=GOOD_MOOD, engine=FakeEngine())
        line = OD.outfit_prompt_line(st)
        self.assertIn("穿着", line)
        self.assertIn("发型", line)
        self.assertIn("带伞", line)


if __name__ == "__main__":
    unittest.main()