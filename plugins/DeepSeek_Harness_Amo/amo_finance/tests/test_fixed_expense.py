# -*- coding: utf-8 -*-
"""固定支出：失败留 pending、按间隔重试、全部缴清才算完成（F001）。

ledger.py 不依赖 astrbot，宿主机就能跑：
    python3 -m pytest tests/test_fixed_expense.py -q
"""

from __future__ import annotations

import importlib.util
import os
import sys
import unittest
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def load():
    spec = importlib.util.spec_from_file_location("amo_fin_ledger", os.path.join(ROOT, "ledger.py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


L = load()


class FixedExpenseTest(unittest.TestCase):
    ITEMS = [{"name": "房租", "amount": 3000.0}, {"name": "网费", "amount": 100.0}]

    def _state(self, month="2026-12"):
        return {"month": month, "items": {}, "completed": False}

    def test_all_paid_marks_complete_and_never_charges_twice(self):
        ledger = L.Ledger(balance=5000.0)
        state = self._state()
        paid, failed, changed = L.run_fixed_expense(
            ledger, self.ITEMS, state, datetime(2026, 12, 1, 9, 0))
        self.assertEqual(paid, ["房租", "网费"])
        self.assertEqual(failed, [])
        self.assertTrue(changed)
        self.assertTrue(state["completed"])
        self.assertEqual(ledger.balance, 1900.0)

        paid2, failed2, changed2 = L.run_fixed_expense(
            ledger, self.ITEMS, state, datetime(2026, 12, 1, 10, 0))
        self.assertEqual((paid2, failed2), ([], []))
        self.assertFalse(changed2)                     # 没有任何变化，不该写盘
        self.assertEqual(ledger.balance, 1900.0)       # 一分钱都不许重复扣

    def test_partial_failure_stays_pending_then_completes_after_topup(self):
        ledger = L.Ledger(balance=3050.0)              # 房租付完只剩 50，网费付不出
        state = self._state()
        paid, failed, _ = L.run_fixed_expense(
            ledger, self.ITEMS, state, datetime(2026, 12, 1, 9, 0))
        self.assertEqual(paid, ["房租"])
        self.assertEqual(failed, ["网费"])
        self.assertFalse(state["completed"])
        self.assertEqual(state["items"]["网费"]["status"], "pending")
        self.assertEqual(state["items"]["网费"]["retry_count"], 1)
        self.assertEqual(ledger.balance, 50.0)

        # 重试间隔没到：不重复试、不重复扣
        paid2, failed2, changed2 = L.run_fixed_expense(
            ledger, self.ITEMS, state, datetime(2026, 12, 1, 9, 5))
        self.assertEqual((paid2, failed2), ([], []))
        self.assertFalse(changed2)

        # 补了钱 + 过了 6 小时：把欠的那项补上，整月完成
        ledger.balance = 500.0
        paid3, failed3, _ = L.run_fixed_expense(
            ledger, self.ITEMS, state, datetime(2026, 12, 1, 16, 0))
        self.assertEqual(paid3, ["网费"])
        self.assertEqual(failed3, [])
        self.assertTrue(state["completed"])
        self.assertEqual(ledger.balance, 400.0)

    def test_attempts_are_capped(self):
        ledger = L.Ledger(balance=0.0)
        state = self._state()
        stamp = datetime(2026, 12, 1, 0, 0)
        for _ in range(5):
            L.run_fixed_expense(ledger, self.ITEMS, state, stamp)
            stamp = stamp.replace(hour=(stamp.hour + 7) % 24)
        self.assertLessEqual(state["items"]["房租"]["retry_count"], 3)
        self.assertEqual(state["items"]["房租"]["status"], "pending")
        self.assertFalse(state["completed"])

    def test_amount_is_frozen_at_first_attempt(self):
        ledger = L.Ledger(balance=0.0)
        state = self._state()
        L.run_fixed_expense(ledger, self.ITEMS, state, datetime(2026, 12, 1, 0, 0))
        self.assertEqual(state["items"]["房租"]["amount"], 3000.0)
        # 价格表变了也不改这个月的账单
        pricier = [{"name": "房租", "amount": 9999.0}, {"name": "网费", "amount": 100.0}]
        ledger.balance = 4000.0
        L.run_fixed_expense(ledger, pricier, state, datetime(2026, 12, 1, 8, 0))
        self.assertEqual(state["items"]["房租"]["amount"], 3000.0)
        self.assertEqual(ledger.balance, 900.0)        # 4000 - 3000(冻结价) - 100

    def test_bot_offline_on_the_first_still_pays_later(self):
        # 老逻辑只在 day==1 跑，1 号整天离线就整月不缴；现在只要没完成就继续
        ledger = L.Ledger(balance=5000.0)
        state = self._state()
        paid, _, _ = L.run_fixed_expense(ledger, self.ITEMS, state, datetime(2026, 12, 15, 9, 0))
        self.assertEqual(paid, ["房租", "网费"])
        self.assertTrue(state["completed"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
