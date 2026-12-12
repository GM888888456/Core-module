# -*- coding: utf-8 -*-
"""银行：月供/信贷/存取款都不许被 nan 写坏（F002 收尾）。

    python3 -m pytest tests/test_bank_money.py -q
"""

from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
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


B = load("amo_bank", "bank.py")
LIVE = load("amo_bank_live", "bank_live.py")


class AnnuityTest(unittest.TestCase):
    def test_plan_is_consistent(self):
        plan = B.annuity(120000, 4.35, 12)
        self.assertEqual(plan["principal"], 120000.0)
        self.assertGreater(plan["monthly"], 0)
        self.assertAlmostEqual(plan["total"], plan["monthly"] * 12, places=2)
        self.assertAlmostEqual(plan["interest"], plan["total"] - plan["principal"], places=2)

    def test_junk_principal_is_zero(self):
        for bad in (float("nan"), float("inf"), None, "abc", -5):
            plan = B.annuity(bad, 4.35, 12)
            self.assertEqual(plan["principal"], 0.0)
            self.assertEqual(plan["monthly"], 0.0)

    def test_months_and_rate_are_clamped(self):
        self.assertEqual(B.annuity(100000, 5, 0)["months"], 1)
        self.assertEqual(B.annuity(100000, 5, 99999)["months"], 600)
        self.assertEqual(B.annuity(100000, 999, 12)["rate"], 100.0)

    def test_zero_rate_divides_evenly(self):
        plan = B.annuity(1200, 0, 12)
        self.assertEqual(plan["monthly"], 100.0)
        self.assertEqual(plan["interest"], 0.0)


class CreditApplyTest(unittest.TestCase):
    def test_junk_amount_is_rejected(self):
        for bad in (float("nan"), float("inf"), None, "abc", -100, 0):
            row = B.credit_apply(bad)
            self.assertFalse(row["ok"], "%.1f 万不该批" % 0)
            self.assertEqual(row.get("reason"), "金额不对")

    def test_normal_case_still_approves(self):
        row = B.credit_apply(100, months=12)
        self.assertTrue(row["ok"])
        self.assertEqual(row["amount"], 100.0)
        self.assertGreater(row["plan"]["monthly"], 0)


class LiveBankTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_deposit_rejects_nan_and_keeps_cash_clean(self):
        state = LIVE.load(self.dir)
        before = float((state.get("cash") or {}).get("clearing") or 0)
        row = LIVE.deposit(self.dir, "阿墨", float("nan"))
        self.assertFalse(row["ok"])
        after = LIVE.load(self.dir)
        self.assertEqual(float(after["cash"]["clearing"]), before)
        self.assertEqual(after["deposits"], [])

    def test_deposit_works(self):
        before = float(LIVE.load(self.dir)["cash"]["clearing"] or 0)
        row = LIVE.deposit(self.dir, "阿墨", 1000)
        self.assertTrue(row["ok"])
        self.assertEqual(float(LIVE.load(self.dir)["cash"]["clearing"]), before + 1000)

    def test_loan_rejects_nan(self):
        row = LIVE.apply_loan(self.dir, "智慧幻方科技集团", float("nan"))
        self.assertFalse(row["ok"])
        self.assertIn("金额", str(row.get("reason") or ""))
        self.assertEqual(LIVE.load(self.dir)["loans"], [])


if __name__ == "__main__":
    unittest.main()
