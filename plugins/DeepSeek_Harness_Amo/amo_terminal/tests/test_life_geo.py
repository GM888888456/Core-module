# -*- coding: utf-8 -*-
"""她世界观里的地理知识（geo-knowledge）单测。

2026-12-06：生活地点（家乡德江/大学东京/现在贵阳/京都老宅）接入 geo
引擎的地理关系；world/entries 的「她的地理地图」词条；context.py 与
memory_ops.py 的接线。text_clean.py 是纯标准库模块，不需要 astrbot 桩。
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

import text_clean as TC  # noqa: E402


class LifeGeoTableTest(unittest.TestCase):
    def test_homeplace_in_geo_tables(self):
        # 家乡一带的地名必须进了通用地理表（两张表对齐由 test_geo_grounding 兜着）
        for city in ("德江", "铜仁"):
            self.assertIn(city, TC._GEO_CITY_LATLON, city)
            self.assertEqual(TC._GEO_CITY_PROVINCE[city], ("贵州", "中国"))

    def test_home_to_current_same_province(self):
        # 家乡德江 ↔ 现在贵阳：同省贵州省，几百公里量级，贵阳在德江西南
        rel = TC.geo_relation("德江", "贵阳")
        self.assertIsNotNone(rel)
        self.assertEqual(rel["band"], "同省")
        self.assertTrue(rel["same_province"])
        self.assertGreater(rel["km"], 150)
        self.assertLess(rel["km"], 400)
        self.assertEqual(rel["direction"], "西南")

    def test_current_to_school_cross_border(self):
        # 现在贵阳 ↔ 大学东京：跨国、几千公里，东京在贵阳东北
        rel = TC.geo_relation("贵阳", "东京")
        self.assertIsNotNone(rel)
        self.assertTrue(rel["band"].startswith("跨国"))
        self.assertGreater(rel["km"], 2500)
        self.assertEqual(rel["direction"], "东北")
        self.assertTrue(rel["same_continent"])   # 同属亚洲


class LifeGeoLineTest(unittest.TestCase):
    def test_line_has_places_distances_hierarchy(self):
        line = TC.life_geo_line()
        # 生活地点
        for word in ("德江", "铜仁", "贵阳", "东京", "御茶水女子大学",
                     "观山湖", "贵安", "京都老宅"):
            self.assertIn(word, line)
        # 算出来的距离/方向（模糊量级）
        self.assertIn("公里", line)
        self.assertIn("西南", line)
        self.assertIn("东北", line)
        self.assertIn("同属贵州省", line)
        self.assertIn("分属不同国家", line)
        # 层级：家乡/现在→贵州→中国→亚洲→地球；大学→日本→亚洲→地球
        self.assertIn("贵州→中国→亚洲→地球", line)
        self.assertIn("日本→亚洲→地球", line)

    def test_user_city_clause(self):
        line = TC.life_geo_line("金华")
        self.assertIn("用户在金华", line)
        self.assertIn("贵阳", line)
        self.assertIn("公里", line)
        # 用户在华东、她基地在西南：金华↔贵阳 一千多公里
        self.assertIn("同在中国、不同省份", line)

    def test_user_city_unknown_fails_open(self):
        line = TC.life_geo_line("火星城")
        self.assertNotIn("火星城", line)      # 算不出就不提，不瞎编
        self.assertIn("德江", line)           # 静态部分照常
        same = TC.life_geo_line("贵阳")       # 用户就在贵阳 → 不加用户子句
        self.assertNotIn("用户在", same)

    def test_trigger_regex(self):
        for text in ("我明天回老家", "德江那边", "我大学在东京", "母校还好吗",
                     "御茶水女子大学", "公司总部在观山湖"):
            self.assertTrue(TC.LIFE_GEO_RE.search(text), text)
        for text in ("今天吃什么", "天气怎么样", "哈哈哈哈哈"):
            self.assertIsNone(TC.LIFE_GEO_RE.search(text), text)


class WorldEntryTest(unittest.TestCase):
    def test_geo_life_map_entry(self):
        path = os.path.join(ROOT, "world", "entries", "world.json")
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        entry = next((e for e in data["entries"]
                      if e.get("id") == "geo_life_map"), None)
        self.assertIsNotNone(entry, "world.json 缺 geo_life_map 词条")
        keys = set(entry.get("keys") or [])
        for key in ("家乡", "老家", "德江", "铜仁", "大学", "御茶水", "东京", "日本"):
            self.assertIn(key, keys)
        content = str(entry.get("content") or "")
        # 层级与相对地理（静态口径，不写死精确公里数）
        for word in ("德江县", "铜仁市", "贵州省", "御茶水女子大学", "东京",
                     "贵阳", "观山湖区", "贵州→中国→亚洲→地球",
                     "日本→亚洲→地球", "跨国"):
            self.assertIn(word, content)


class WiringTest(unittest.TestCase):
    def test_context_wired(self):
        with open(os.path.join(ROOT, "amo_core", "context.py"),
                  encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn("life_geo_line", src)
        self.assertIn("LIFE_GEO_RE", src)

    def test_memory_ops_wired(self):
        # life_history 协同：家乡/东京等地名要触发教育/家庭域召回
        with open(os.path.join(ROOT, "amo_core", "memory_ops.py"),
                  encoding="utf-8") as fh:
            src = fh.read()
        for word in ("德江", "铜仁", "家乡", "东京", "日本", "母校"):
            self.assertIn(word, src)
        # geo4：工作地专名（智慧幻方科技集团）也要触发职业域召回
        self.assertIn("智慧幻方", src)
        self.assertIn("幻方科技", src)


if __name__ == "__main__":
    unittest.main()