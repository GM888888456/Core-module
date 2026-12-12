# -*- coding: utf-8 -*-
"""金额底座（F002/F004）：十进制、按分收口、nan/inf 进不了账本。

纯逻辑，宿主机就能跑：
    python3 -m pytest tests/test_money.py -q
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


M = load("amo_fin_money", "money.py")
L = load("amo_fin_ledger", "ledger.py")


class ParseTest(unittest.TestCase):
    def test_accepts_numbers_and_strings(self):
        self.assertEqual(str(M.to_decimal(12.5)), "12.5")
        self.assertEqual(str(M.to_decimal("12.5")), "12.5")
        self.assertEqual(str(M.to_decimal("1,200.50")), "1200.50")
        self.assertEqual(str(M.to_decimal("¥88")), "88")
        self.assertEqual(str(M.to_decimal(7)), "7")

    def test_rejects_junk(self):
        for bad in (None, "", "   ", "abc", "NaN", "Infinity", float("nan"),
                    float("inf"), float("-inf"), True, False, [], {}, "1e13"):
            self.assertIsNone(M.to_decimal(bad), "不该接受 %r" % (bad,))

    def test_rejects_absurd_magnitude(self):
        self.assertIsNone(M.to_decimal(10 ** 13))
        self.assertIsNotNone(M.to_decimal(10 ** 11))

    def test_rounding_is_half_up(self):
        # 浮点上是 2.67499999…，记账要的是 2.68
        self.assertEqual(M.q2f(2.675), 2.68)
        self.assertEqual(M.q2f(1.005), 1.01)
        self.assertEqual(M.q2f(0.004), 0.0)
        self.assertEqual(M.q2f(-0.004), 0.0)
        self.assertEqual(str(M.q2(-0.0)), "0.00")

    def test_money_text(self):
        self.assertEqual(M.money_text(500.0), "500")
        self.assertEqual(M.money_text(124.5), "124.5")
        self.assertEqual(M.money_text("abc"), "0")

    def test_add_sub_are_exact_to_the_cent(self):
        self.assertEqual(M.add(0.1, 0.2), 0.3)
        self.assertEqual(M.sub(0.3, 0.1), 0.2)
        self.assertEqual(M.add("nan", 1), 1.0)


class LedgerGuardTest(unittest.TestCase):
    def test_nan_cannot_poison_the_account(self):
        ledger = L.Ledger(balance=1000.0)
        for bad in (float("nan"), float("inf"), "abc", None):
            result = ledger.apply(bad, "expense", reason="坏的")
            self.assertFalse(result.get("ok"), "%.1f 元不该被接受" % 1000.0)
            self.assertEqual(result.get("reason"), "金额不对")
            self.assertEqual(ledger.balance, 1000.0)

    def test_nan_cannot_poison_income(self):
        ledger = L.Ledger(balance=10.0, owed_to_user=5.0)
        self.assertFalse(ledger.apply(float("nan"), "transfer_in").get("ok"))
        self.assertEqual(ledger.balance, 10.0)
        self.assertEqual(ledger.owed_to_user, 5.0)

    def test_interest_and_repay_reject_junk(self):
        ledger = L.Ledger(balance=100.0, savings=50.0, owed_to_user=20.0)
        self.assertFalse(ledger.credit_interest(float("inf")).get("ok"))
        self.assertEqual(ledger.savings, 50.0)
        self.assertFalse(ledger.repay_user(float("nan")).get("ok"))
        self.assertEqual(ledger.balance, 100.0)
        self.assertEqual(ledger.owed_to_user, 20.0)

    def test_amounts_still_round_to_cents(self):
        ledger = L.Ledger(balance=100.0)
        result = ledger.apply(0.004, "expense")
        self.assertFalse(result.get("ok"))            # 不足一分，不算一笔
        result = ledger.apply(0.005, "expense")
        self.assertTrue(result.get("ok"))
        self.assertEqual(result.get("amount"), 0.01)

    def test_repeated_cents_stay_clean(self):
        ledger = L.Ledger(balance=1.0)
        for _ in range(3):
            ledger.apply(0.1, "expense")
        self.assertEqual(ledger.balance, 0.7)
        for _ in range(7):
            ledger.apply(0.1, "expense")
        self.assertEqual(ledger.balance, 0.0)

    def test_income_and_expense_round_trip(self):
        ledger = L.Ledger(balance=0.0)
        ledger.apply(0.1, "income")
        ledger.apply(0.2, "income")
        self.assertEqual(ledger.balance, 0.3)
        ledger.apply(0.3, "expense")
        self.assertEqual(ledger.balance, 0.0)


if __name__ == "__main__":
    unittest.main()
