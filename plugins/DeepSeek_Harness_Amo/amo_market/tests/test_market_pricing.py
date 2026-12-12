# -*- coding: utf-8 -*-
"""Market 插件 · PriceBook 价格生成单测（菜价/外卖/药品/金价/大促/开门时间）。

PriceBook 设计为可注入（data_dir/fetcher/clock/cpi_fetcher），本套件全部
离线：临时目录做缓存、假 fetcher 喂数据、固定时钟——不碰网络、不依赖
系统时间（部署版与工作区 WIP 时钟实现都成立）。

运行方式（两种皆可，68 用例全过已验证）：
1. 插件容器内（有 astrbot）：插件根目录 ``python -m pytest -q tests/``；
2. 无 astrbot 环境：``cd tests && python -m pytest -q .``
   （根目录直跑会触发插件 __init__→main→astrbot 导入，与 Terminal 等插件一致）。
"""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pricing  # noqa: E402
from pricing import PriceBook  # noqa: E402

WED_NOON = datetime(2026, 12, 2, 12, 0)     # 周三午高峰
WED_MORNING = datetime(2026, 12, 2, 7, 0)   # 周三 06:30 后
WED_LATE = datetime(2026, 12, 2, 23, 0)     # 周三深夜
SAT_MORNING = datetime(2026, 12, 5, 9, 0)   # 周六
MON_MORNING = datetime(2026, 12, 7, 9, 0)   # 周一（2026-12-07 是周一）
FIRST_OF_MONTH = datetime(2026, 12, 1, 3, 0)


def basket_rows():
    return [
        {"prodName": "大白菜", "avgPrice": "2.50", "prodCat": "蔬菜"},
        {"prodName": "土豆", "avgPrice": "3.50", "prodCat": "蔬菜"},
        {"prodName": "西红柿", "avgPrice": "4.00", "prodCat": "蔬菜"},
        {"prodName": "黄瓜", "avgPrice": "abc", "prodCat": "蔬菜"},   # 坏值忽略
        {"prodName": "五花肉", "avgPrice": "15.0", "prodCat": "肉类"},  # 不在篮子
    ]


def make_book(tmpdir, fetcher=None, cpi=1.05, clock=None):
    return PriceBook(
        tmpdir,
        fetcher=fetcher or (lambda: basket_rows()),
        clock=clock or (lambda: WED_NOON),
        cpi_fetcher=lambda: cpi,
    )


class CityTableTest(unittest.TestCase):
    def test_missing_table_returns_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            book = make_book(tmp)
            self.assertEqual(book.city_table(), {})
            factor, source = book.city_factor("贵阳")
            self.assertEqual(factor, 1.0)  # 没有公开数据老实返回 1.0
            self.assertTrue(source)

    def test_city_and_province_lookup(self):
        with tempfile.TemporaryDirectory() as tmp:
            book = make_book(tmp)
            with open(book.city_path, "w", encoding="utf-8") as fh:
                json.dump({"cities": {
                    "贵阳": {"factor": 1.10, "source": "test_index"},
                    "贵州": 0.95,
                    "坏苹果": {"factor": "NaN-ish", "source": "x"},
                }}, fh, ensure_ascii=False)
            self.assertEqual(book.city_factor("贵阳"), (1.10, "test_index"))
            self.assertEqual(book.city_factor("", "贵州"), (0.95, book.city_factor("", "贵州")[1]))
            # 坏 factor 回落 1.0，不崩
            factor, _ = book.city_factor("坏苹果")
            self.assertEqual(factor, 1.0)

    def test_non_dict_table_is_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            book = make_book(tmp)
            with open(book.city_path, "w", encoding="utf-8") as fh:
                json.dump([1, 2, 3], fh)
            self.assertEqual(book.city_table(), {})


class BasketValueTest(unittest.TestCase):
    def test_basket_average_skips_bad_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            book = make_book(tmp)
            value = book._basket_value(basket_rows())
            self.assertEqual(value, round((2.5 + 3.5 + 4.0) / 3, 4))

    def test_fallback_to_vegetable_average(self):
        with tempfile.TemporaryDirectory() as tmp:
            book = make_book(tmp)
            rows = [{"prodName": "其它菜", "avgPrice": "2.0", "prodCat": "蔬菜"},
                    {"prodName": " ALSO", "avgPrice": "4.0", "prodCat": "蔬菜"},
                    {"prodName": "肉", "avgPrice": "99.0", "prodCat": "肉类"}]
            self.assertEqual(book._basket_value(rows), round((2.0 + 4.0) / 2, 4))

    def test_empty_rows_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            book = make_book(tmp)
            self.assertEqual(book._basket_value([]), 0.0)
            self.assertEqual(book._basket_value(None), 0.0)


class RefreshGroceriesTest(unittest.TestCase):
    def test_success_then_already_skip(self):
        with tempfile.TemporaryDirectory() as tmp:
            book = make_book(tmp, clock=lambda: WED_MORNING)
            first = book.refresh_groceries(now=WED_MORNING)
            self.assertTrue(first["ok"])
            self.assertAlmostEqual(first["basket"], 3.3333, delta=0.001)
            again = book.refresh_groceries(now=WED_MORNING)
            self.assertEqual(again.get("skipped"), "already")

    def test_weekend_skip_and_force_bypass(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls = []

            def fetcher():
                calls.append(1)
                return basket_rows()

            book = make_book(tmp, fetcher=fetcher, clock=lambda: SAT_MORNING)
            skipped = book.refresh_groceries(now=SAT_MORNING)
            self.assertEqual(skipped.get("skipped"), "weekend")
            self.assertEqual(len(calls), 0)  # 周末官方接口不更新，不拉
            forced = book.refresh_groceries(force=True, now=SAT_MORNING)
            self.assertTrue(forced["ok"])
            self.assertEqual(len(calls), 1)

    def test_fetch_failure_is_stale_not_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            def broken():
                raise ValueError("xinfadi down")

            book = make_book(tmp, fetcher=broken, clock=lambda: WED_MORNING)
            result = book.refresh_groceries(now=WED_MORNING)
            self.assertFalse(result["ok"])
            self.assertTrue(result["stale"])
            self.assertIn("xinfadi", result["reason"])
            again = book.refresh_groceries(now=WED_MORNING)
            self.assertEqual(again.get("skipped"), "failed_today")  # 失败不重试

    def test_cache_persists_across_instances(self):
        with tempfile.TemporaryDirectory() as tmp:
            book = make_book(tmp, clock=lambda: WED_MORNING)
            book.refresh_groceries(now=WED_MORNING)
            reopened = make_book(tmp, clock=lambda: WED_MORNING)  # 新实例读缓存
            again = reopened.refresh_groceries(now=WED_MORNING)
            self.assertEqual(again.get("skipped"), "already")


class GroceryIndexTest(unittest.TestCase):
    def test_index_is_one_on_clean_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            book = make_book(tmp, clock=lambda: WED_MORNING)
            book.refresh_groceries(now=WED_MORNING)
            self.assertEqual(book.grocery_index(), 1.0)  # basket/baseline=1，无城市表

    def test_index_scales_with_city_factor(self):
        with tempfile.TemporaryDirectory() as tmp:
            book = make_book(tmp, clock=lambda: WED_MORNING)
            book.refresh_groceries(now=WED_MORNING)
            with open(book.city_path, "w", encoding="utf-8") as fh:
                json.dump({"贵阳": {"factor": 1.2, "source": "t"}}, fh)
            self.assertEqual(book.grocery_index("贵阳"), 1.2)
            self.assertEqual(book.grocery_index("不存在"), 1.0)

    def test_index_without_data_is_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            book = make_book(tmp)
            self.assertEqual(book.grocery_index(), 1.0)


class MarketHoursTest(unittest.TestCase):
    def test_open_window_6_to_22(self):
        with tempfile.TemporaryDirectory() as tmp:
            book = make_book(tmp)
            self.assertFalse(book.market_open(now=datetime(2026, 12, 2, 5, 59)))
            self.assertTrue(book.market_open(now=datetime(2026, 12, 2, 6, 0)))
            self.assertTrue(book.market_open(now=datetime(2026, 12, 2, 12, 0)))
            self.assertTrue(book.market_open(now=datetime(2026, 12, 2, 21, 59)))
            self.assertFalse(book.market_open(now=datetime(2026, 12, 2, 22, 0)))


class SaleAndDeliveryTest(unittest.TestCase):
    def test_sale_factor_double_eleven_and_618(self):
        with tempfile.TemporaryDirectory() as tmp:
            book = make_book(tmp)
            self.assertEqual(book.sale_factor(now=datetime(2026, 11, 11, 10)), 0.5)
            self.assertEqual(book.sale_factor(now=datetime(2026, 6, 18, 10)), 0.5)
            self.assertEqual(book.sale_factor(now=WED_NOON), 1.0)

    def test_delivery_fee_windows(self):
        with tempfile.TemporaryDirectory() as tmp:
            book = make_book(tmp)
            self.assertEqual(book.delivery_fee(now=datetime(2026, 12, 2, 12)), (3.0, 1.0))
            self.assertEqual(book.delivery_fee(now=datetime(2026, 12, 2, 11)), (3.0, 1.0))
            self.assertEqual(book.delivery_fee(now=datetime(2026, 12, 2, 15)), (0.0, 1.0))
            self.assertEqual(book.delivery_fee(now=datetime(2026, 12, 2, 23)), (6.0, 1.2))
            self.assertEqual(book.delivery_fee(now=datetime(2026, 12, 2, 5)), (6.0, 1.2))


class TakeoutPriceTest(unittest.TestCase):
    def test_noon_price_formula(self):
        with tempfile.TemporaryDirectory() as tmp:
            book = make_book(tmp)
            # 外卖 = 菜价指数(1.0) × 1.5 × base + 午高峰配送费 3
            self.assertEqual(book.takeout_price(20.0, now=WED_NOON), 33.0)

    def test_late_night_is_deterministic_per_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            book = make_book(tmp)
            a = book.takeout_price(20.0, now=WED_LATE, name="张三烧烤")
            b = book.takeout_price(20.0, now=WED_LATE, name="张三烧烤")
            self.assertEqual(a, b)
            # 深夜：要么 +6 配送费，要么再 ×1.2（35%  seeded 概率）
            self.assertIn(a, (36.0, 42.0))

    def test_bad_base_falls_back_to_fee(self):
        with tempfile.TemporaryDirectory() as tmp:
            book = make_book(tmp)
            self.assertEqual(book.takeout_price("abc", now=WED_NOON), 3.0)
            self.assertEqual(book.takeout_price(None, now=WED_NOON), 3.0)


class DrugIndexTest(unittest.TestCase):
    def test_monday_refresh_ok(self):
        with tempfile.TemporaryDirectory() as tmp:
            book = make_book(tmp, cpi=1.05, clock=lambda: MON_MORNING)
            result = book.refresh_drug_index(now=MON_MORNING)
            self.assertTrue(result["ok"])
            self.assertEqual(result["factor"], 1.05)
            self.assertEqual(book.drug_factor(now=MON_MORNING), 1.05)

    def test_non_monday_skips(self):
        with tempfile.TemporaryDirectory() as tmp:
            book = make_book(tmp, clock=lambda: WED_NOON)
            result = book.refresh_drug_index(now=WED_NOON)
            self.assertEqual(result.get("skipped"), "not_monday")

    def test_out_of_range_cpi_is_failure_not_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            book = make_book(tmp, cpi=1.5, clock=lambda: MON_MORNING)
            result = book.refresh_drug_index(now=MON_MORNING)
            self.assertFalse(result["ok"])
            self.assertTrue(result["stale"])
            again = book.refresh_drug_index(now=MON_MORNING)
            self.assertEqual(again.get("skipped"), "failed_today")

    def test_seasonal_cold_medicine_markup(self):
        with tempfile.TemporaryDirectory() as tmp:
            book = make_book(tmp)
            spring = datetime(2026, 4, 10, 10)
            summer = datetime(2026, 7, 10, 10)
            self.assertEqual(book.seasonal_drug_factor("连花清瘟胶囊", now=spring), 1.05)
            self.assertEqual(book.seasonal_drug_factor("感冒灵", now=spring), 1.05)
            self.assertEqual(book.seasonal_drug_factor("连花清瘟胶囊", now=summer), 1.0)
            self.assertEqual(book.seasonal_drug_factor("布洛芬", now=spring), 1.0)

    def test_drug_factor_bad_cache_is_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            book = make_book(tmp)
            book.cache["drug_index"] = {"factor": "bad"}
            self.assertEqual(book.drug_factor(), 1.0)


class GoldTest(unittest.TestCase):
    def test_gold_factor_without_data_is_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            book = make_book(tmp)
            self.assertEqual(book.gold_factor(), 1.0)

    def test_gold_factor_ratio(self):
        with tempfile.TemporaryDirectory() as tmp:
            book = make_book(tmp)
            book.cache["gold"] = {"price": 1100.0, "baseline": 1000.0}
            book._save_gold(book.cache["gold"])
            reopened = make_book(tmp)
            self.assertEqual(reopened.gold_factor(), 1.1)


class TickTest(unittest.TestCase):
    def test_weekday_morning_pulls_groceries(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls = []

            def fetcher():
                calls.append(1)
                return basket_rows()

            book = make_book(tmp, fetcher=fetcher, clock=lambda: WED_MORNING)
            book.tick(now=WED_MORNING)
            self.assertGreaterEqual(len(calls), 1)  # 06:30 后拉菜价

    def test_first_of_month_pulls_gold_via_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            book = make_book(tmp, clock=lambda: FIRST_OF_MONTH)
            book.refresh_gold = lambda force=False, now=None: {"ok": True, "mocked": True}
            result = book.tick(now=FIRST_OF_MONTH)
            self.assertEqual(result, {"ok": True, "mocked": True})

    def test_early_morning_no_pull(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls = []

            def fetcher():
                calls.append(1)
                return basket_rows()

            book = make_book(tmp, fetcher=fetcher, clock=lambda: datetime(2026, 12, 2, 5, 0))
            book.tick(now=datetime(2026, 12, 2, 5, 0))
            self.assertEqual(len(calls), 0)  # 06:30 前不拉


if __name__ == "__main__":
    unittest.main()