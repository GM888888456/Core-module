# -*- coding: utf-8 -*-
"""地理距离/真实车程（route_time）回归测试。

覆盖 2026-11-26 用户口径「从 A 到 B 要 X 时间——要有时间因果」的修复：

- 别名/城市解析（query_for）；
- BAKED 实查路线（观山湖↔贵安 27 分钟/28.1 公里）双向一致；
- 同一地点 → (0, 0)，不会把「就在隔壁」算成通勤；
- 解析失败 → (0, 0)，绝不抛异常、绝不返回负数；
- 没查到路线时同城/异地估算：同城 _SAME_CITY、异地 _FAR_CITY，**永远 > 0**
  （绝不返回 0 分钟——地理不感知 bug 的判据）；
- facts_line 给上下文的一句话事实（含/不含公里尾缀、无路线时为空）。

全部离线：``_load`` 打桩为空缓存，``background=False`` 不触发网络线程。
"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import route_time  # noqa: E402

EMPTY_CACHE = {"route": {}, "geo": {}}


def _hermetic(case: unittest.TestCase):
    """把缓存打桩为空，保证测试与机器上的 route_cache.json 无关。"""
    return mock.patch.object(route_time, "_load", lambda: dict(EMPTY_CACHE, **{}))


class QueryForTest(unittest.TestCase):
    def test_alias_resolution(self):
        self.assertEqual(route_time.query_for("贵安机房"), "贵安新区")
        self.assertEqual(route_time.query_for("观山湖"), "贵阳 观山湖区")
        self.assertEqual(route_time.query_for("智脑"), "贵阳 观山湖区")

    def test_city_qualification_no_duplication(self):
        self.assertEqual(route_time.query_for("花果园", city="贵阳"), "贵阳 花果园")
        # 名字里已含城市时不再重复前缀。
        self.assertEqual(route_time.query_for("贵阳 花果园", city="贵阳"), "贵阳 花果园")

    def test_empty_and_parentheses(self):
        self.assertEqual(route_time.query_for(""), "")
        self.assertEqual(route_time.query_for("   "), "")
        self.assertEqual(route_time.query_for("观山湖（一期）"), "贵阳 观山湖区")


class DriveMinutesTest(unittest.TestCase):
    def test_baked_route_both_directions(self):
        # 实查过的常见路线：没网也保住时间因果，双向一致。
        forward = route_time.drive_minutes("观山湖", "贵安", background=False)
        backward = route_time.drive_minutes("贵安", "观山湖", background=False)
        self.assertEqual(forward, (27.0, 28.1))
        self.assertEqual(backward, (27.0, 28.1))

    def test_same_place_is_zero_not_commute(self):
        minutes, km = route_time.drive_minutes("观山湖", "观山湖", background=False)
        self.assertEqual((minutes, km), (0.0, 0.0))

    def test_unresolvable_is_zero_and_never_raises(self):
        self.assertEqual(route_time.drive_minutes("", "观山湖", background=False), (0.0, 0.0))
        self.assertEqual(route_time.drive_minutes("观山湖", "", background=False), (0.0, 0.0))

    def test_same_city_estimate_never_zero(self):
        # 云岩↔南明：同市不同区，无实查路线 → 同城估算，必须 > 0 分钟。
        with _hermetic(self):
            minutes, km = route_time.drive_minutes("云岩", "南明", background=False)
        self.assertGreater(minutes, 0.0)
        self.assertEqual(minutes, float(route_time._SAME_CITY))
        self.assertEqual(km, 0.0)

    def test_far_city_estimate_never_zero(self):
        # 贵阳↔京都：异地，必须给出大的合理估算，绝不 0（地理不感知判据）。
        with _hermetic(self):
            minutes, km = route_time.drive_minutes("观山湖", "京都", background=False)
        self.assertGreater(minutes, 0.0)
        self.assertEqual(minutes, float(route_time._FAR_CITY))
        self.assertGreater(minutes, float(route_time._SAME_CITY))

    def test_never_negative(self):
        for origin, dest in (("观山湖", "贵安"), ("云岩", "南明"), ("", "x"), ("x", "")):
            minutes, km = route_time.drive_minutes(origin, dest, background=False)
            self.assertGreaterEqual(minutes, 0.0)
            self.assertGreaterEqual(km, 0.0)


class FactsLineTest(unittest.TestCase):
    def test_baked_line_has_minutes_and_km(self):
        line = route_time.facts_line("观山湖", "贵安")
        self.assertIn("27 分钟", line)
        self.assertIn("28 公里", line)  # 28.1 → %.0f → 28

    def test_same_city_line_no_km_tail(self):
        with _hermetic(self):
            line = route_time.facts_line("云岩", "南明")
        self.assertIn("18 分钟", line)
        self.assertNotIn("公里", line)

    def test_no_route_empty_line(self):
        self.assertEqual(route_time.facts_line("", "观山湖"), "")


class CityAwarenessTest(unittest.TestCase):
    def test_city_of_alias(self):
        self.assertEqual(route_time._city_of("观山湖"), "贵阳")
        self.assertEqual(route_time._city_of("京都"), "日本")

    def test_same_area_same_city_districts(self):
        self.assertTrue(route_time._same_area("云岩", "南明"))
        self.assertFalse(route_time._same_area("观山湖", "京都"))


if __name__ == "__main__":
    unittest.main()