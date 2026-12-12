# -*- coding: utf-8 -*-
"""持仓估值 / 期货保证金与盈亏的金额口径（F002 收尾）。

纯逻辑，宿主机就能跑：
    python3 -m pytest tests/test_invest_money.py -q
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


def load(module_name: str, filename: str):
    spec = importlib.util.spec_from_file_location(module_name, os.path.join(ROOT, filename))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


P = load("amo_portfolio", "portfolio.py")
F = load("amo_futures", "futures.py")


class FeeTest(unittest.TestCase):
    def test_cn_commission_floor(self):
        self.assertEqual(P.fee_for("cn", 10000, "buy"), 5.1)      # 万三=3 → 最低 5，加过户费 0.1
        self.assertEqual(P.fee_for("cn", 10000, "sell"), 10.1)    # 加 0.05% 印花税 5

    def test_hk_and_us(self):
        self.assertEqual(P.fee_for("hk", 10000, "buy"), 10.0)
        self.assertEqual(P.fee_for("hk", 10000, "sell"), 20.0)
        self.assertEqual(P.fee_for("us", 99999, "sell"), 0.0)

    def test_junk_amounts_are_free_not_nan(self):
        for bad in (float("nan"), float("inf"), None, "abc", -5):
            self.assertEqual(P.fee_for("cn", bad, "buy"), 0.0)


class TradeTest(unittest.TestCase):
    def test_buy_cost_includes_fee(self):
        row = P.can_buy(100, 10.0, 1010.0, "cn")
        self.assertTrue(row["ok"])
        self.assertEqual(row["amount"], 1000.0)
        self.assertEqual(row["cost"], 1005.01)      # 佣金 5 + 过户费 0.01

    def test_short_of_cash(self):
        row = P.can_buy(100, 10.0, 1004.0, "cn")
        self.assertFalse(row["ok"])
        self.assertEqual(row["need"], 1005.01)
        self.assertEqual(row["short"], 1.01)

    def test_nan_price_cannot_buy(self):
        row = P.can_buy(100, float("nan"), 10000.0, "cn")
        self.assertFalse(row["ok"])
        self.assertEqual(row["reason"], "没有行情")

    def test_sell_proceeds(self):
        row = P.can_sell(100, 100, 10.0, "cn")
        self.assertTrue(row["ok"])
        self.assertEqual(row["amount"], 1000.0)
        self.assertEqual(row["proceeds"], 994.49)


class PositionTest(unittest.TestCase):
    def test_position_value(self):
        row = P.position_value({"qty": 100, "last": 10.555, "cost": 1000.0,
                                "currency": "CNY"}, {"CNY": 1.0})
        self.assertEqual(row["market_value"], 1055.5)
        self.assertEqual(row["pnl"], 55.5)
        self.assertEqual(row["pnl_pct"], 5.55)

    def test_fx_rate_applies(self):
        row = P.position_value({"qty": 10, "last": 100.0, "cost": 7000.0,
                                "currency": "USD"}, {"USD": 7.15})
        self.assertEqual(row["market_value"], 7150.0)
        self.assertEqual(row["pnl"], 150.0)

    def test_missing_price_does_not_crash(self):
        row = P.position_value({"qty": 100, "last": float("nan"), "cost": 1000.0,
                                "currency": "CNY"}, {"CNY": 1.0})
        self.assertEqual(row["market_value"], 0.0)

    def test_summarize_totals(self):
        positions = {
            "A": {"qty": 100, "last": 12.0, "cost": 1000.0, "prev_close": 11.0, "currency": "CNY"},
            "B": {"qty": 200, "last": 5.0, "cost": 1200.0, "prev_close": float("nan"), "currency": "CNY"},
        }
        row = P.summarize(positions, {"CNY": 1.0})
        self.assertEqual(row["count"], 2)
        self.assertEqual(row["total_value"], 2200.0)
        self.assertEqual(row["total_cost"], 2200.0)
        self.assertEqual(row["total_pnl"], 0.0)
        self.assertEqual(row["day_pnl"], 100.0)      # 只有 A 有昨收

    def test_empty_book(self):
        row = P.summarize({}, {})
        self.assertEqual(row["count"], 0)
        self.assertEqual(row["total_value"], 0.0)
        self.assertEqual(row["total_pnl_pct"], 0.0)


class FuturesTest(unittest.TestCase):
    def test_notional_and_margin(self):
        self.assertEqual(F.notional(3500.0, 2, "RB"), 70000.0)   # 10 倍乘数
        self.assertEqual(F.margin_for(3500.0, 2, "RB"), 7000.0)  # 10% 保证金

    def test_pnl_long_and_short(self):
        long_pos = {"code": "RB", "entry": 3400.0, "contracts": 1, "side": "long"}
        short_pos = {"code": "RB", "entry": 3400.0, "contracts": 1, "side": "short"}
        self.assertEqual(F.pnl_for(long_pos, 3500.0), 1000.0)
        self.assertEqual(F.pnl_for(short_pos, 3500.0), -1000.0)

    def test_junk_inputs_are_zero(self):
        self.assertEqual(F.notional(float("nan"), 1, "RB"), 0.0)
        self.assertEqual(F.pnl_for({"code": "RB", "entry": float("nan"),
                                    "contracts": 1, "side": "long"}, 3500.0), 0.0)

    def test_summarize_equity(self):
        positions = {"RB-long": {"code": "RB", "entry": 3400.0, "contracts": 1,
                                 "side": "long", "margin": 3500.0, "last": 3500.0}}
        row = F.summarize(positions, {})
        self.assertEqual(row["count"], 1)
        self.assertEqual(row["margin"], 3500.0)
        self.assertEqual(row["pnl"], 1000.0)
        self.assertEqual(row["equity"], 4500.0)


if __name__ == "__main__":
    unittest.main()
