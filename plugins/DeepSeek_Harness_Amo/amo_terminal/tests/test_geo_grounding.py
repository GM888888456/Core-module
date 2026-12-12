# -*- coding: utf-8 -*-
"""泛地理 grounding（geo2）单测：模糊距离/方位/层级 + fail-open。

2026-12-06 Agent 11：text_clean 的 _GEO_CITY_LATLON/_GEO_CITY_PROVINCE、
_haversine_km/_bearing_cn、geo_relation/geo_fact_line、spatial_fact_line
扩展，以及 context.py 的「任意两地」接线。

text_clean.py 是纯标准库模块（只 import re/math），不需要 astrbot 桩。
"""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import text_clean as TC  # noqa: E402


class GeoTableTest(unittest.TestCase):
    def test_tables_aligned(self):
        # 经纬度表里的每个城市都要有省/国家层级，且国家非空
        for city in TC._GEO_CITY_LATLON:
            self.assertIn(city, TC._GEO_CITY_PROVINCE, city)
            province, country = TC._GEO_CITY_PROVINCE[city]
            self.assertTrue(country, city)
        for city in TC._GEO_CITY_PROVINCE:
            self.assertIn(city, TC._GEO_CITY_LATLON, city)

    def test_table_scale_and_key_cities(self):
        # 规模：中国主要城市＋世界主要城市，合计至少 80 城
        self.assertGreaterEqual(len(TC._GEO_CITY_LATLON), 80)
        for city in ("金华", "贵阳", "北京", "上海", "广州", "成都", "西安", "武汉",
                     "东京", "首尔", "曼谷", "新加坡", "巴黎", "伦敦", "纽约"):
            self.assertIn(city, TC._GEO_CITY_LATLON, city)
            lat, lon = TC._GEO_CITY_LATLON[city]
            self.assertTrue(-90 <= lat <= 90)
            self.assertTrue(-180 <= lon <= 180)

    def test_suffix_normalization(self):
        # 「金华市」「贵阳」应解析到同一坐标
        self.assertEqual(TC._resolve_geo_place("金华市"), TC._resolve_geo_place("金华"))
        self.assertEqual(TC._resolve_geo_place("贵阳市"), TC._resolve_geo_place("贵阳"))
        self.assertIsNone(TC._resolve_geo_place("不存在城"))
        self.assertIsNone(TC._resolve_geo_place(""))
        # 元组直传
        self.assertEqual(TC._resolve_geo_place((29.08, 119.65)), (29.08, 119.65))
        self.assertIsNone(TC._resolve_geo_place((999, 0)))


class GeoDistanceBearingTest(unittest.TestCase):
    def test_jinhua_guiyang_distance(self):
        km = TC._haversine_km("金华", "贵阳")
        self.assertIsNotNone(km)
        # 直线约 1300 公里（公路约 1500）：量级必须落在千公里级
        self.assertTrue(1200 <= km <= 1700, km)
        # 后缀归一化等价
        self.assertAlmostEqual(km, TC._haversine_km("金华市", "贵阳"), delta=1)

    def test_same_city_zero(self):
        self.assertAlmostEqual(TC._haversine_km("金华", "金华"), 0.0, delta=1)

    def test_cross_border_distance(self):
        km = TC._haversine_km("金华", "东京")
        self.assertTrue(1800 <= km <= 2300, km)

    def test_unknown_fail_open(self):
        self.assertIsNone(TC._haversine_km("金华", "不存在城"))
        self.assertIsNone(TC._haversine_km("", "东京"))
        self.assertIsNone(TC._haversine_km(None, None))

    def test_bearing_eight_directions(self):
        # A 在 B 的什么方向
        self.assertEqual(TC._bearing_cn("贵阳", "金华"), "西南")   # 贵阳在金华西南
        self.assertEqual(TC._bearing_cn("东京", "金华"), "东北")   # 东京在金华东北
        self.assertEqual(TC._bearing_cn("上海", "北京"), "东南")   # 上海在北京东南
        # 正南：坐标直传（同一经度）
        self.assertEqual(TC._bearing_cn((30.0, 116.4), (39.9, 116.4)), "南")
        self.assertEqual(TC._bearing_cn((39.9, 116.4), (30.0, 116.4)), "北")
        # 重合 / 未知 → 空（fail-open）
        self.assertEqual(TC._bearing_cn("贵阳", "贵阳"), "")
        self.assertEqual(TC._bearing_cn("贵阳", "不存在城"), "")


class GeoRelationTest(unittest.TestCase):
    def test_jinhua_guiyang(self):
        rel = TC.geo_relation("金华", "贵阳")
        self.assertIsNotNone(rel)
        self.assertTrue(1200 <= rel["km"] <= 1700, rel)
        self.assertEqual(rel["direction"], "西南")            # 贵阳在金华西南
        self.assertFalse(rel["same_province"])                # 同国不同省
        self.assertTrue(rel["band"].startswith("国内"), rel["band"])
        self.assertIn("1300", rel["band"])                    # 国内约1300公里
        self.assertEqual(rel["hierarchy"]["a"], {"city": "金华", "province": "浙江", "country": "中国"})
        self.assertEqual(rel["hierarchy"]["b"], {"city": "贵阳", "province": "贵州", "country": "中国"})

    def test_same_city(self):
        rel = TC.geo_relation("贵阳", "贵阳")
        self.assertEqual(rel["band"], "同城")
        self.assertEqual(rel["km"], 0)
        self.assertEqual(rel["direction"], "")
        self.assertTrue(rel["same_province"])
        # 「义乌市」归一化后与自身同城
        self.assertEqual(TC.geo_relation("金华", "金华市")["band"], "同城")

    def test_same_province(self):
        rel = TC.geo_relation("金华", "杭州")
        self.assertTrue(rel["same_province"])
        self.assertEqual(rel["band"], "同省")
        self.assertTrue(50 <= rel["km"] <= 300, rel)          # 浙中短途

    def test_cross_border(self):
        rel = TC.geo_relation("金华", "东京")
        self.assertEqual(rel["hierarchy"]["b"]["country"], "日本")
        self.assertTrue(rel["band"].startswith("跨国"), rel["band"])
        self.assertEqual(rel["direction"], "东北")            # 东京在金华东北
        self.assertTrue(1800 <= rel["km"] <= 2300, rel)

    def test_same_country_foreign(self):
        # 日本国内两城：同国不同「省」（海外省分为 None）
        rel = TC.geo_relation("东京", "大阪")
        self.assertTrue(rel["band"].startswith("同国"), rel["band"])
        self.assertFalse(rel["same_province"])
        self.assertEqual(rel["direction"], "西南")            # 大阪在东京西南

    def test_unknown_fail_open(self):
        self.assertIsNone(TC.geo_relation("金华", "不存在城"))
        self.assertIsNone(TC.geo_relation("", "东京"))
        self.assertIsNone(TC.geo_relation(None, None))

    def test_geo_fact_line(self):
        line = TC.geo_fact_line("金华", "贵阳")
        self.assertIn("金华", line)
        self.assertIn("贵阳", line)
        self.assertIn("西南", line)
        self.assertIn("1300", line)
        self.assertIn("中国", line)
        # 未知地 → 空串（fail-open，不瞎判）
        self.assertEqual(TC.geo_fact_line("金华", "不存在城"), "")
        self.assertEqual(TC.geo_fact_line("", ""), "")

    def test_geo_fact_line_cross_border(self):
        line = TC.geo_fact_line("金华", "东京")
        self.assertIn("日本", line)
        self.assertIn("东北", line)
        self.assertNotIn("同在中国", line)


class SpatialFactLineGeoTest(unittest.TestCase):
    def test_rich_line_has_direction_band(self):
        line = TC.spatial_fact_line("金华", "贵阳")
        self.assertIn("金华", line)
        self.assertIn("贵阳", line)
        self.assertIn("西南", line)                # 方向
        self.assertIn("公里", line)                # 距离带
        self.assertIn("不同省份", line)            # 层级
        # 原有正反例口径保留
        self.assertIn("你过来", line)
        self.assertIn("视频里", line)

    def test_same_city_line(self):
        line = TC.spatial_fact_line("贵阳", "贵阳")
        self.assertIn("同城", line)

    def test_unknown_city_fail_open(self):
        self.assertEqual(TC.spatial_fact_line("", "贵阳"), "")
        line = TC.spatial_fact_line("金华", "不存在城")
        self.assertIn("不在同一城市", line)        # 仍提醒异地
        self.assertNotIn("公里", line)             # 但不编距离
        self.assertNotIn("西南", line)             # 不编方向


class GeoEndToEndTest(unittest.TestCase):
    """366 城 geo_relation 端到端不变量（抽样组合；全量 66795 对已脚本验证）。

    band↔层级一致、direction↔bearing 同源（正方位±9.1°/隅方位±37.6° 容差，
    含 bearing 取整误差）、km 对称、八方位取反、earth_pct 一致、事实行非空。
    """

    DIRS = {"北": 0.0, "东北": 45.0, "东": 90.0, "东南": 135.0,
            "南": 180.0, "西南": 225.0, "西": 270.0, "西北": 315.0}
    OPP = {"北": "南", "南": "北", "东": "西", "西": "东",
           "东北": "西南", "西南": "东北", "东南": "西北", "西北": "东南"}

    @staticmethod
    def _ang_diff(a, b):
        d = abs(a - b) % 360.0
        return min(d, 360.0 - d)

    def _check_pair(self, a, b):
        rel = TC.geo_relation(a, b)
        self.assertIsNotNone(rel, (a, b))          # 已知城市必须算得出
        ha, hb = rel["hierarchy"]["a"], rel["hierarchy"]["b"]
        # band ↔ 层级一致
        if ha["country"] == hb["country"] and ha["province"] and ha["province"] == hb["province"]:
            self.assertEqual(rel["band"], "同省", (a, b))
        elif ha["country"] == hb["country"] and ha["country"] == "中国":
            self.assertTrue(rel["band"].startswith("国内"), (a, b, rel["band"]))
        elif ha["country"] == hb["country"]:
            self.assertTrue(rel["band"].startswith("同国"), (a, b, rel["band"]))
        else:
            ca, cb = rel["continents"]["a"], rel["continents"]["b"]
            if ca and cb and ca != cb:
                self.assertTrue(rel["band"].startswith("跨洲"), (a, b, rel["band"]))
            else:
                self.assertTrue(rel["band"].startswith("跨国"), (a, b, rel["band"]))
        # direction ↔ bearing 同源一致
        d = rel["direction"]
        if d:
            self.assertIn(d, self.DIRS, (a, b))
            half = 9.1 if d in ("北", "东", "南", "西") else 37.6
            self.assertLessEqual(self._ang_diff(rel["bearing"], self.DIRS[d]),
                                 half, (a, b, d, rel["bearing"]))
        # 对称性：km 相等、八方位取反
        rel2 = TC.geo_relation(b, a)
        self.assertIsNotNone(rel2, (b, a))
        self.assertLessEqual(abs(rel2["km"] - rel["km"]), 1, (a, b))
        if d and rel2["direction"]:
            self.assertEqual(rel2["direction"], self.OPP[d], (a, b))
        # 地球占比一致、事实行非空
        self.assertLessEqual(
            abs(rel["earth_pct"] - rel["km"] / TC._GEO_EARTH_CIRC_KM * 100.0),
            1.0, (a, b))
        self.assertTrue(TC.geo_fact_line(a, b), (a, b))

    def test_sampled_all_city_pairs(self):
        # 每 5 城取 1（≈74 城 → 2701 对）覆盖全表；全量验证另见脚本口径
        import itertools
        cities = list(TC._GEO_CITY_LATLON)[::5]
        self.assertGreaterEqual(len(cities), 60)
        for a, b in itertools.combinations(cities, 2):
            self._check_pair(a, b)

    def test_life_places_pairs(self):
        # 生活地点（家乡德江/铜仁、大学东京、现在贵阳）必须算得出且方向对
        for a, b, d in (("德江", "贵阳", "西南"), ("铜仁", "贵阳", "西南"),
                        ("贵阳", "东京", "东北"), ("德江", "铜仁", "东南"),
                        ("金华", "德江", "西")):
            rel = TC.geo_relation(a, b)
            self.assertIsNotNone(rel, (a, b))
            self.assertEqual(rel["direction"], d, (a, b))
            self.assertTrue(TC.geo_fact_line(a, b), (a, b))

    def test_life_geo_line_end_to_end(self):
        line = TC.life_geo_line("金华")
        for word in ("德江", "铜仁", "贵阳", "东京", "御茶水女子大学",
                     "观山湖", "贵安", "京都老宅", "公里"):
            self.assertIn(word, line)
        # 触发正则：生活地点消息命中、日常闲聊不命中
        self.assertTrue(TC.LIFE_GEO_RE.search("我明天回老家"))
        self.assertTrue(TC.LIFE_GEO_RE.search("公司最近怎么样"))
        self.assertIsNone(TC.LIFE_GEO_RE.search("今天吃什么"))

    def test_unknown_places_fail_open_e2e(self):
        # 未知地组合全链路 fail-open：关系 None、事实行空、生活地图不提
        self.assertIsNone(TC.geo_relation("德江", "火星城"))
        self.assertEqual(TC.geo_fact_line("东京", "不存在城"), "")
        line = TC.life_geo_line("不存在城")
        self.assertNotIn("不存在城", line)
        self.assertIn("德江", line)


class GeoMentionAndWiringTest(unittest.TestCase):
    def test_places_in_text(self):
        places = TC.geo_places_in_text("我下周去东京出差，顺便看看大阪的朋友")
        self.assertIn("东京", places)
        self.assertIn("大阪", places)

    def test_pairs_in_text(self):
        pairs = TC.geo_pairs_in_text("我在金华，朋友在贵阳，还想去看东京", limit=3)
        # 配对顺序按表内顺序，这里只查组合存在
        flat = {frozenset(p) for p in pairs}
        self.assertIn(frozenset(("金华", "贵阳")), flat)
        self.assertIn(frozenset(("金华", "东京")), flat)
        self.assertLessEqual(len(pairs), 3)

    def test_no_mention_empty(self):
        self.assertEqual(TC.geo_places_in_text("今天天气不错"), [])
        self.assertEqual(TC.geo_pairs_in_text(""), [])

    def test_context_wired(self):
        # context.py 接线存在性（源码级）：消息侧存 geo_pairs，状态行侧注入
        with open(os.path.join(ROOT, "amo_core/context.py"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn("geo_pairs_in_text", src)
        self.assertIn("geo_fact_line", src)
        self.assertIn("geo_pairs", src)
        # 原有 user/role 空间事实接线不丢
        self.assertIn("spatial_fact_line", src)


if __name__ == "__main__":
    unittest.main()