# -*- coding: utf-8 -*-
"""天气缓存降级（WEATHER001/002/003）。纯逻辑，宿主机可跑。"""

from __future__ import annotations

import importlib.util
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def load():
    spec = importlib.util.spec_from_file_location(
        "amo_weather_cache", os.path.join(ROOT, "amo_core/weather_cache.py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


W = load()

GOOD = {"city": "贵阳", "text": "晴", "temp": 18, "ts": 1000.0,
        "source": "qweather", "ok": True, "city_key": "101260101"}


class WeatherFallbackTest(unittest.TestCase):
    def test_good_cache_is_kept_and_marked_stale(self):
        data = W.weather_fallback(GOOD, {"text": "多云", "temp": 20}, reason="api_failed")
        self.assertEqual(data["temp"], 18)              # 好数据没被模拟值盖掉
        self.assertTrue(data["stale"])
        self.assertEqual(data["stale_reason"], "api_failed")
        self.assertEqual(GOOD.get("stale"), None)       # 不改原对象

    def test_no_cache_falls_back_to_simulated(self):
        data = W.weather_fallback({}, {"text": "多云", "temp": 20})
        self.assertEqual(data["temp"], 20)
        self.assertTrue(data["stale"])
        self.assertEqual(data["stale_reason"], "simulated")

    def test_broken_cache_counts_as_missing(self):
        broken = dict(GOOD)
        broken["ok"] = False
        data = W.weather_fallback(broken, {"text": "多云", "temp": 20})
        self.assertEqual(data["stale_reason"], "simulated")

    def test_city_switch_forces_refetch(self):
        self.assertTrue(W.city_changed(GOOD, "101260201"))     # 换了 LocationID
        self.assertTrue(W.city_changed(GOOD, "101.1,26.5"))    # 换成坐标
        self.assertFalse(W.city_changed(GOOD, "101260101"))    # 同城市不重复打接口

    def test_old_cache_without_city_key_refetches_once(self):
        legacy = {k: v for k, v in GOOD.items() if k != "city_key"}
        self.assertTrue(W.city_changed(legacy, "101260101"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
