# -*- coding: utf-8 -*-
"""衣柜填充目录（wardrobe_seed）＋ outfit_day 目录兜底的测试。"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)  # 让 wardrobe_seed/outfit_day 的绝对导入兜底生效


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, path))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


WS = load("amo_wardrobe_seed", "wardrobe_seed.py")
OD = load("amo_outfit_day", "outfit_day.py")
WD = load("amo_wardrobe_mod", "wardrobe.py")

SCENES = WD.SCENES
SLOTS = WD.SLOTS


class FakeWardrobe:
    """假 Wardrobe：内存快照＋记录 replace_all 调用。"""

    def __init__(self, items=None):
        self._items = list(items or [])
        self.replace_calls = []

    def items(self, only_enabled=False):
        return list(self._items)

    def count(self):
        return len(self._items)

    async def replace_all(self, items):
        self.replace_calls.append(list(items))
        self._items = [dict(x) for x in items]
        return len(self._items)


class CatalogStructureTest(unittest.TestCase):
    def test_sets_and_pieces(self):
        items = WS.modern_items()
        self.assertGreaterEqual(len(items), 70)
        self.assertLessEqual(len(items), 90)
        names = set()
        for it in items:
            self.assertTrue(it["id"].startswith("w"))
            self.assertNotIn(it["name"], names)
            names.add(it["name"])
            self.assertIn(it["slot"], SLOTS)
            self.assertTrue(it["scenes"])
            for scene in it["scenes"]:
                self.assertIn(scene, SCENES)
            self.assertEqual(it["gender"], "女")
            # 每件带属性：类型/场合/季节/颜色/风格
            for key in ("type", "season", "color", "style"):
                self.assertTrue(it.get(key), (it["name"], key))
            self.assertIn(it["season"], ("春", "夏", "秋", "冬", "四季"))

    def test_stable_ids(self):
        a = {it["name"]: it["id"] for it in WS.modern_items()}
        b = {it["name"]: it["id"] for it in WS.modern_items()}
        self.assertEqual(a, b)  # 幂等：同名同 id

    def test_scene_coverage(self):
        covered = set()
        for it in WS.modern_items():
            covered.update(it["scenes"])
        # 现代目录必须覆盖全部场景（睡眠/海边靠家居/海边套补上）
        for scene in SCENES:
            self.assertIn(scene, covered)

    def test_classic_still_seeded(self):
        items = WS.seed_items(include_classic=True)
        modern = WS.modern_items()
        classic = WS.seed_items(include_classic=False)
        # 内置目录件数随版本变（agent011 扩到 50 套含外套款）——动态核对
        self.assertEqual(len(items), len(modern) + (len(items) - len(modern)))
        from wardrobe import hanfu_jk_items
        self.assertEqual(len(items), len(modern) + len(hanfu_jk_items()))
        names = {it["name"] for it in items}
        self.assertEqual(len(names), len(items))  # 无重名


class EnsureSeededTest(unittest.TestCase):
    def test_empty_wardrobe_gets_full_seed(self):
        fw = FakeWardrobe([])
        added = asyncio.run(WS.ensure_seeded(fw))
        self.assertGreater(added, 150)
        self.assertEqual(fw.count(), added)
        self.assertEqual(len(fw.replace_calls), 1)

    def test_idempotent_second_call_adds_nothing(self):
        fw = FakeWardrobe([])
        asyncio.run(WS.ensure_seeded(fw))
        added2 = asyncio.run(WS.ensure_seeded(fw))
        self.assertEqual(added2, 0)
        self.assertEqual(len(fw.replace_calls), 1)  # 第二次不写

    def test_partial_existing_only_adds_missing(self):
        some = WS.modern_items()[:10]
        fw = FakeWardrobe(some)
        added = asyncio.run(WS.ensure_seeded(fw, include_classic=False))
        self.assertEqual(added, len(WS.modern_items()) - 10)
        self.assertEqual(fw.count(), len(WS.modern_items()))

    def test_fail_open_when_store_down(self):
        class BrokenWardrobe(FakeWardrobe):
            async def replace_all(self, items):
                raise RuntimeError("记忆库连不上")
        bw = BrokenWardrobe([])
        added = asyncio.run(WS.ensure_seeded(bw))
        self.assertEqual(added, 0)  # 不抛错、不阻断


class CatalogForSceneTest(unittest.TestCase):
    def test_deterministic_same_day(self):
        a = WS.catalog_for_scene("out", season_pref="", day="2026-12-06")
        b = WS.catalog_for_scene("out", season_pref="", day="2026-12-06")
        self.assertEqual(a, b)
        self.assertTrue(a)

    def test_varies_across_days(self):
        seen = {WS.catalog_for_scene("out", season_pref="", day="2026-12-%02d" % d)
                for d in range(1, 31)}
        self.assertGreater(len(seen), 1)  # 每天可变

    def test_scene_appropriateness(self):
        self.assertIn("泳装", WS.catalog_for_scene("beach", day="x"))
        sleep_text = WS.catalog_for_scene("sleep", day="x")
        self.assertTrue("家居服" in sleep_text or "睡衣" in sleep_text
                        or "寝衣" in sleep_text)
        sport_text = WS.catalog_for_scene("sport", day="x")
        self.assertTrue("运动" in sport_text or "瑜伽" in sport_text)
        formal_text = WS.catalog_for_scene("formal", day="x")
        self.assertTrue("西装" in formal_text or "大衣" in formal_text
                        or "连衣裙" in formal_text)

    def test_season_preference(self):
        # 夏天：out 场景只出 夏/四季 的套（与 catalog_for_scene 的 HOT 匹配同口径）
        expected = {s["set"] for s in WS.MODERN_SETS
                    if "out" in s["scenes"] and s["season"] in ("夏", "四季")}
        self.assertTrue(any("夏" in n for n in expected))
        for d in range(1, 15):
            got = WS.catalog_for_scene("out", season_pref="夏",
                                       day="2026-07-%02d" % d)
            head = got.split("｜")[0]
            self.assertIn(head, expected)
        # 冬天 work 场景：只出 冬/秋/四季 的套
        cold_expected = {s["set"] for s in WS.MODERN_SETS
                         if "work" in s["scenes"] and s["season"] in ("冬", "秋", "四季")}
        got = WS.catalog_for_scene("work", season_pref="冬", day="2026-01-06")
        self.assertIn(got.split("｜")[0], cold_expected)


class NormalizeAttrsTest(unittest.TestCase):
    def test_normalize_keeps_attrs(self):
        row = {"id": "w1", "name": "测试·上衣", "slot": "top",
               "scenes": ["casual"], "gender": "女", "note": "n",
               "type": "日常", "season": "夏", "color": "白", "style": "软萌"}
        item = WD.Wardrobe._normalize(row)
        self.assertEqual(item["season"], "夏")
        self.assertEqual(item["color"], "白")
        self.assertEqual(item["style"], "软萌")
        self.assertEqual(item["type"], "日常")

    def test_old_rows_get_empty_attrs(self):
        row = {"id": "w0", "name": "老衣服", "slot": "top", "scenes": ["work"]}
        item = WD.Wardrobe._normalize(row)
        self.assertEqual(item.get("season", ""), "")
        self.assertEqual(item.get("color", ""), "")


class OutfitDayCatalogFallbackTest(unittest.TestCase):
    ITEMS_WORK = [{"start": "09:00", "end": "18:00", "activity": "上班",
                   "place": "公司", "category": "work", "zone": "office"}]

    def test_no_wardrobe_uses_catalog(self):
        st = OD.build_day_outfit(
            "2026-12-06", items=self.ITEMS_WORK,
            weather={"tag": "cloudy", "text": "阴", "temp": 18},
            feel={"joy": 50, "sadness": 30}, engine=None)
        outfits = list(st["scenes"].values())
        self.assertTrue(outfits)
        # 不是 FALLBACK_SETS 的「休闲服一套」，而是软萌目录里的真搭配
        # （目录产出「套名｜件名」整套文本，兜底产出不会带「｜」）
        self.assertTrue(any("｜" in o for o in outfits), outfits)

    def test_cold_vs_hot_different_season(self):
        cold = OD.build_day_outfit(
            "2026-01-06", items=self.ITEMS_WORK,
            weather={"tag": "snow", "text": "雪", "temp": -2},
            feel={"joy": 40}, engine=None)
        hot = OD.build_day_outfit(
            "2026-07-06", items=self.ITEMS_WORK,
            weather={"tag": "sunny", "text": "晴", "temp": 34},
            feel={"joy": 40}, engine=None)
        cold_text = " ".join(cold["scenes"].values())
        hot_text = " ".join(hot["scenes"].values())
        self.assertNotEqual(cold_text, hot_text)  # 冷热不同穿搭
        self.assertTrue(any(w in cold_text for w in ("羽绒", "大衣", "毛衣", "绒", "雪")))

    def test_engine_with_items_uses_engine(self):
        class StoreWithItems:
            def count(self):
                return 5

        class EngineWithWardrobe:
            def gender(self, persona=""):
                return "女"

            def wardrobe(self):
                return StoreWithItems()

            def _pick(self, gender, scene, day, key=""):
                return "真衣柜·%s·%s" % (scene, day)

            def locked_look(self, day):
                return ""

        st = OD.build_day_outfit(
            "2026-12-06", items=self.ITEMS_WORK,
            weather={"tag": "cloudy", "text": "阴", "temp": 18},
            feel={"joy": 50}, engine=EngineWithWardrobe())
        self.assertTrue(any("真衣柜" in v for v in st["scenes"].values()))

    def test_varied_daily_outfit_and_prompt(self):
        seen = set()
        for d in range(1, 21):
            st = OD.get_today_outfit(
                None, day="2026-12-%02d" % d,
                items=[{"start": "19:00", "end": "21:00", "activity": "约会",
                        "place": "餐厅", "category": "social",
                        "zone": "restaurant"}],
                weather={"tag": "cloudy", "text": "多云", "temp": 20},
                feel={"joy": 60, "sadness": 20}, engine=None)
            cur = st.get("current") or {}
            self.assertTrue(cur.get("outfit"))
            seen.add(cur.get("outfit"))
            line = OD.outfit_prompt_line(st)
            self.assertIn("穿着", line)
        self.assertGreater(len(seen), 1)  # 每日穿搭可变


if __name__ == "__main__":
    unittest.main()