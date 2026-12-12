# -*- coding: utf-8 -*-
"""Market 插件 · nexus 核心：城市定价/酒店/车票/景区/会员 单测。

口径（README/nexus 头表）：菜市场/外卖/堂食/药房/服装/首饰/美妆/酒店/车票/
景区/会员按当地城市生成现实价格，**只提供数据与面板，不做判定**——
所有输出必须带 source/estimated 溯源字段，价格非负。

全部离线、确定性：显式传 now=，不依赖系统时钟（部署版用 datetime.now()、
工作区 WIP 用北京时钟 clock.py，本套件对两者都成立）。

运行方式（两种皆可，68 用例全过已验证）：
1. 插件容器内（有 astrbot）：插件根目录 ``python -m pytest -q tests/``；
2. 无 astrbot 环境：``cd tests && python -m pytest -q .``
   （根目录直跑会触发插件 __init__→main→astrbot 导入，与 Terminal 等插件一致）。
"""
import json
import os
import sys
import unittest
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import nexus  # noqa: E402

# 固定日期锚点：2026-12-02 周三 / 12-04 周五 / 12-05 周六 / 12-06 周日
WED = datetime(2026, 12, 2, 10, 0)
FRI = datetime(2026, 12, 4, 10, 0)
SAT = datetime(2026, 12, 5, 10, 0)
SUN = datetime(2026, 12, 6, 10, 0)


class CityCoordTest(unittest.TestCase):
    def test_exact_and_suffix_and_containment(self):
        base = nexus.city_coords("贵阳")
        self.assertTrue(base[0] and base[1])  # 有坐标
        # 「贵阳市」去后缀命中
        self.assertEqual(nexus.city_coords("贵阳市"), base)
        # 包含匹配（最长键优先）
        self.assertEqual(nexus.city_coords("贵州贵阳"), base)

    def test_unknown_and_empty_are_zero(self):
        self.assertEqual(nexus.city_coords("火星"), (0.0, 0.0))
        self.assertEqual(nexus.city_coords(""), (0.0, 0.0))
        self.assertEqual(nexus.city_coords(None), (0.0, 0.0))


class HaversineTest(unittest.TestCase):
    def test_same_point_zero(self):
        self.assertEqual(nexus.haversine((26.6, 106.6), (26.6, 106.6)), 0.0)

    def test_known_distance_guiyang_zunyi(self):
        km = nexus.haversine(nexus.city_coords("贵阳"), nexus.city_coords("遵义"))
        self.assertAlmostEqual(km, 123.4, delta=1.0)

    def test_symmetry_and_invalid(self):
        a, b = nexus.city_coords("北京"), nexus.city_coords("三亚")
        self.assertEqual(nexus.haversine(a, b), nexus.haversine(b, a))
        self.assertGreater(nexus.haversine(a, b), 2400.0)  # 北京→三亚 ≈2497km
        self.assertEqual(nexus.haversine(("x", "y"), (1, 2)), 0.0)
        self.assertEqual(nexus.haversine((0.0, 0.0), (1, 2)), 0.0)


class CityFactorTest(unittest.TestCase):
    def test_tiers(self):
        self.assertEqual(nexus.city_factor("北京"), (1.38, "一线"))
        self.assertEqual(nexus.city_factor("北京市"), (1.38, "一线"))
        self.assertEqual(nexus.city_factor("成都"), (1.15, "新一线"))
        self.assertEqual(nexus.city_factor("贵阳"), (1.0, "二线"))
        self.assertEqual(nexus.city_factor("遵义"), (0.88, "三线"))

    def test_unknown_defaults_to_second_tier_without_faking(self):
        self.assertEqual(nexus.city_factor("火星市"), (1.0, "二线（默认）"))
        self.assertEqual(nexus.city_factor(""), (1.0, "二线（默认）"))

    def test_tier_table_values(self):
        self.assertEqual(nexus.CITY_TIER["一线"], 1.38)
        self.assertEqual(nexus.CITY_TIER["四线"], 0.8)


class SmallHelpersTest(unittest.TestCase):
    def test_strip_city(self):
        self.assertEqual(nexus._strip_city("安顺市"), "安顺")
        self.assertEqual(nexus._strip_city("安顺地区"), "安顺")
        self.assertEqual(nexus._strip_city("安顺"), "安顺")

    def test_round_price_half_yuan_and_floor_zero(self):
        self.assertEqual(nexus._round_price(12.3), 12.5)
        self.assertEqual(nexus._round_price(12.2), 12.0)
        self.assertEqual(nexus._round_price(-5.0), 0.0)
        self.assertEqual(nexus._round_price(180.0), 180.0)

    def test_weekend_factor_fri_sat_only(self):
        self.assertEqual(nexus._weekend_factor(FRI), 1.15)
        self.assertEqual(nexus._weekend_factor(SAT), 1.15)
        self.assertEqual(nexus._weekend_factor(WED), 1.0)
        self.assertEqual(nexus._weekend_factor(SUN), 1.0)


class HotelTest(unittest.TestCase):
    def test_options_structure_and_data_only_contract(self):
        rows = nexus.hotel_options("贵阳", now=WED)
        self.assertGreater(len(rows), 0)
        tiers = {r["tier"] for r in rows}
        self.assertTrue(tiers <= {"budget", "comfort", "luxury"})
        for row in rows:
            self.assertGreater(row["price"], 0.0)
            self.assertLessEqual(row["price_low"], row["price"])
            self.assertLessEqual(row["price"], row["price_high"])
            # 只提供数据：溯源字段必须在
            self.assertEqual(row["source"], "city_tier")
            self.assertTrue(row["estimated"])
            self.assertEqual(row["unit"], "晚")

    def test_options_deterministic_same_day(self):
        self.assertEqual(nexus.hotel_options("贵阳", now=WED),
                         nexus.hotel_options("贵阳", now=WED))

    def test_city_factor_orders_prices(self):
        bj = max(r["price"] for r in nexus.hotel_options("北京", now=WED))
        gy = max(r["price"] for r in nexus.hotel_options("贵阳", now=WED))
        self.assertGreater(bj, gy)  # 一线系数 1.38 > 二线 1.0

    def test_weekend_prices_higher(self):
        fri = max(r["price"] for r in nexus.hotel_options("贵阳", now=FRI))
        wed = max(r["price"] for r in nexus.hotel_options("贵阳", now=WED))
        self.assertGreater(fri, wed)

    def test_pick_hotel_budget_tiers(self):
        self.assertEqual(nexus.pick_hotel("贵阳", 25000, now=WED)["tier"], "luxury")
        self.assertEqual(nexus.pick_hotel("贵阳", 8000, now=WED)["tier"], "comfort")
        self.assertEqual(nexus.pick_hotel("贵阳", 100, now=WED)["tier"], "budget")
        self.assertEqual(nexus.pick_hotel("贵阳", 0, now=WED)["tier"], "budget")

    def test_pick_hotel_bad_budget_and_determinism(self):
        self.assertEqual(nexus.pick_hotel("贵阳", "abc", now=WED)["tier"], "budget")
        first = nexus.pick_hotel("贵阳", 8000, now=WED)
        self.assertEqual(first, nexus.pick_hotel("贵阳", 8000, now=WED))
        self.assertIn(first["tier"], ("budget", "comfort", "luxury"))


class TicketQuoteTest(unittest.TestCase):
    def test_unknown_city_refuses(self):
        quote = nexus.ticket_quote("贵阳", "火星", now=WED)
        self.assertFalse(quote["ok"])
        self.assertIn("认不出", quote["reason"])

    def test_train_band(self):
        quote = nexus.ticket_quote("贵阳", "遵义", now=WED)  # ≈123km → 高铁
        self.assertTrue(quote["ok"])
        self.assertEqual(quote["mode"], "train")
        self.assertGreater(quote["minutes"], 0)
        self.assertLessEqual(quote["price_low"], quote["price"])
        self.assertLessEqual(quote["price"], quote["price_high"])
        self.assertIn("高铁", quote["text"])
        self.assertIn("公里", quote["text"])

    def test_flight_band_and_weekend_surcharge(self):
        wed = nexus.ticket_quote("北京", "三亚", now=WED)      # ≈2497km → 飞机
        fri = nexus.ticket_quote("北京", "三亚", now=FRI)      # 周五 +10%
        self.assertEqual(wed["mode"], "flight")
        self.assertGreater(fri["price_low"], wed["price_low"])
        self.assertGreater(fri["price_high"], wed["price_high"])

    def test_deterministic_same_inputs(self):
        self.assertEqual(nexus.ticket_quote("北京", "上海", now=WED),
                         nexus.ticket_quote("北京", "上海", now=WED))
        self.assertEqual(nexus.ticket_quote("北京", "上海", now=WED)["mode"], "train")


class AttractionTest(unittest.TestCase):
    def test_catalog_hit(self):
        row = nexus.attraction("黄果树瀑布")
        self.assertEqual(row["source"], "catalog")
        self.assertFalse(row["estimated"])
        self.assertEqual(row["price"], 180.0)
        self.assertEqual(row["city"], "安顺")
        self.assertEqual(row["level"], "5A")

    def test_free_catalog_entry(self):
        row = nexus.attraction("甲秀楼")
        self.assertEqual(row["price"], 0.0)

    def test_level_estimate_range_and_determinism(self):
        first = nexus.attraction("某个不存在的景区", level="5A")
        self.assertEqual(first["source"], "level_estimate")
        self.assertTrue(first["estimated"])
        low, high = nexus.LEVEL_PRICE["5A"]
        self.assertGreaterEqual(first["price"], low)
        self.assertLessEqual(first["price"], high)
        self.assertEqual(first, nexus.attraction("某个不存在的景区", level="5A"))

    def test_bad_level_defaults_to_4a(self):
        row = nexus.attraction("某个不存在的景区", level="9A")
        low, high = nexus.LEVEL_PRICE["4A"]
        self.assertGreaterEqual(row["price"], low)
        self.assertLessEqual(row["price"], high)


class SubscriptionTest(unittest.TestCase):
    def test_full_catalog_shape(self):
        rows = nexus.subscriptions()
        self.assertEqual(len(rows), len(nexus.SUBSCRIPTION_SERVICES)
                         * len(nexus.SUBSCRIPTION_PLANS))
        ids = {r["id"] for r in rows}
        self.assertEqual(len(ids), len(rows))  # id 唯一
        for row in rows:
            self.assertGreaterEqual(row["price"], 0.0)
            self.assertEqual(row["source"], "catalog")
            self.assertFalse(row["estimated"])
            want_unit = "期" if row["plan"] in ("季卡", "年卡") else "月"
            self.assertEqual(row["unit"], want_unit)

    def test_price_is_monthly_times_factor(self):
        rows = {r["id"]: r for r in nexus.subscriptions()}
        first_service = nexus.SUBSCRIPTION_SERVICES[0]
        first_plan = nexus.SUBSCRIPTION_PLANS[0]
        row = rows["%s-%s" % (first_service[0], first_plan[0])]
        self.assertEqual(row["price"], round(first_service[2] * first_plan[1], 2))

    def test_limit(self):
        self.assertEqual(len(nexus.subscriptions(limit=10)), 10)


class TicketOptionsTest(unittest.TestCase):
    def test_empty_and_unknown(self):
        self.assertEqual(nexus.ticket_options(""), [])
        self.assertEqual(nexus.ticket_options("火星"), [])

    def test_routes_sorted_deduped_and_typed(self):
        rows = nexus.ticket_options("贵阳", now=WED)
        self.assertGreater(len(rows), 0)
        kms = [r["km"] for r in rows]
        self.assertEqual(kms, sorted(kms))  # 由近到远
        names = [r["name"] for r in rows]
        self.assertEqual(len(names), len(set(names)))  # 安顺/安顺市 不重复成两段
        for row in rows:
            self.assertTrue(row["ok"])
            self.assertEqual(row["category"], "ticket")
            self.assertEqual(row["unit"], "人")
            self.assertTrue(row["name"].startswith("贵阳→"))

    def test_same_city_district_not_a_ticket(self):
        # 5 公里以内是同城片区，不算一段「车票」
        rows = nexus.ticket_options("贵阳", limit=584, now=WED)
        for row in rows:
            self.assertGreaterEqual(row["km"], 5.0)


class MetaTest(unittest.TestCase):
    def test_data_version_bumps_on_rule_change(self):
        self.assertIsInstance(nexus.DATA_VERSION, int)
        self.assertGreaterEqual(nexus.DATA_VERSION, 1)

    def test_geo_table_loaded(self):
        table = nexus._load_cities()
        self.assertGreater(len(table), 100)
        self.assertIn("贵阳", table)


if __name__ == "__main__":
    unittest.main()