# -*- coding: utf-8 -*-
"""账本写操作幂等层（F005）：同一个号只做一次，号相同、账不同要认出来。

纯逻辑 + 真账本，宿主机就能跑：
    python3 -m pytest tests/test_idempotency.py -q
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


idem = load("amo_fin_idem", "idempotency.py")
L = load("amo_fin_ledger", "ledger.py")


class RunOnceTest(unittest.TestCase):
    def test_same_id_moves_money_once(self):
        state, ledger, calls = {}, L.Ledger(balance=1000.0), []

        def pay():
            calls.append(1)
            return ledger.apply(100.0, "expense", reason="买菜")

        status, first = idem.run_once(state, "charge_ids", "tx-1", pay,
                                      amount=100.0, reason="买菜", payee="菜场")
        status2, again = idem.run_once(state, "charge_ids", "tx-1", pay,
                                       amount=100.0, reason="买菜", payee="菜场")
        self.assertEqual(status, "fresh")
        self.assertEqual(status2, "replay")
        self.assertEqual(len(calls), 1, "重放不能再动钱")
        self.assertEqual(ledger.balance, 900.0)
        self.assertTrue(again.get("repeated"))
        self.assertEqual(again.get("balance"), first.get("balance"))

    def test_income_same_id_credits_once(self):
        state, ledger = {}, L.Ledger(balance=0.0)
        action = lambda: ledger.apply(250.0, "income", reason="工资")  # noqa: E731
        first = idem.run_once(state, "income_ids", "pay-1", action, amount=250.0, reason="工资")
        second = idem.run_once(state, "income_ids", "pay-1", action, amount=250.0, reason="工资")
        self.assertEqual(first[0], "fresh")
        self.assertEqual(second[0], "replay")
        self.assertEqual(ledger.balance, 250.0)

    def test_without_id_is_not_deduplicated(self):
        state, ledger = {}, L.Ledger(balance=1000.0)
        for _ in range(2):
            idem.run_once(state, "charge_ids", "", lambda: ledger.apply(10.0, "expense"),
                          amount=10.0)
        self.assertEqual(ledger.balance, 980.0)
        self.assertFalse(state.get("charge_ids"))

    def test_failed_charge_is_not_recorded_and_can_retry(self):
        state = {}
        ledger = L.Ledger(balance=10.0)
        status, result = idem.run_once(state, "charge_ids", "tx-2",
                                       lambda: ledger.apply(100.0, "expense", reason="房租"),
                                       amount=100.0, reason="房租")
        self.assertEqual(status, "fresh")
        self.assertFalse(result.get("ok"))
        self.assertNotIn("tx-2", state.get("charge_ids") or {})
        self.assertEqual(ledger.balance, 10.0)

        ledger.balance = 500.0              # 补钱了，同一个号还能再来
        status2, result2 = idem.run_once(state, "charge_ids", "tx-2",
                                         lambda: ledger.apply(100.0, "expense", reason="房租"),
                                         amount=100.0, reason="房租")
        self.assertEqual(status2, "fresh")
        self.assertTrue(result2.get("ok"))
        self.assertEqual(ledger.balance, 400.0)
        self.assertIn("tx-2", state.get("charge_ids") or {})


class ConflictTest(unittest.TestCase):
    def setUp(self):
        self.state = {}
        self.ledger = L.Ledger(balance=1000.0)
        idem.run_once(self.state, "charge_ids", "tx-9",
                      lambda: self.ledger.apply(100.0, "expense", reason="旅游", from_savings=False),
                      amount=100.0, reason="旅游", payee="杭州")

    def test_amount_mismatch_is_rejected(self):
        status, payload = idem.check(self.state, "charge_ids", "tx-9",
                                     amount=200.0, reason="旅游", payee="杭州")
        self.assertEqual(status, "conflict")
        self.assertIn("金额", payload["reason"])
        self.assertEqual(self.ledger.balance, 900.0)

    def test_reason_mismatch_is_rejected(self):
        status, payload = idem.check(self.state, "charge_ids", "tx-9",
                                     amount=100.0, reason="医疗", payee="杭州")
        self.assertEqual(status, "conflict")
        self.assertIn("理由", payload["reason"])

    def test_payee_mismatch_is_rejected(self):
        status, payload = idem.check(self.state, "charge_ids", "tx-9",
                                     amount=100.0, reason="旅游", payee="苏州")
        self.assertEqual(status, "conflict")
        self.assertIn("收款方", payload["reason"])

    def test_same_id_same_fingerprint_replays(self):
        status, payload = idem.check(self.state, "charge_ids", "tx-9",
                                     amount=100.004, reason="旅游", payee="杭州")
        self.assertEqual(status, "replay")
        self.assertTrue(payload.get("repeated"))

    def test_buckets_do_not_cross(self):
        # 扣款用掉的号，进账还能用（三个入口各记各的）
        self.assertEqual(idem.check(self.state, "income_ids", "tx-9", amount=100.0)[0], "fresh")
        self.assertEqual(idem.check(self.state, "transfer_ids", "tx-9", amount=100.0)[0], "fresh")


class RecordTest(unittest.TestCase):
    def test_legacy_record_shape_is_honoured(self):
        # 老 book.json 里的一批记录就是这个形状，升级后不能失效
        state = {"charge_ids": {"old-1": {
            "ts": 1.0, "amount": 50.0, "reason": "午饭", "payee": "",
            "result": {"ok": True, "balance": 12.0},
        }}}
        status, payload = idem.check(state, "charge_ids", "old-1", amount=50.0)
        self.assertEqual(status, "replay")
        self.assertEqual(payload.get("balance"), 12.0)

    def test_remember_refuses_unsuccessful_results(self):
        state = {}
        self.assertFalse(idem.remember(state, "charge_ids", "tx-3",
                                       {"ok": False, "reason": "余额不足"}, amount=1.0))
        self.assertFalse(idem.remember(state, "charge_ids", "", {"ok": True}, amount=1.0))
        self.assertFalse(state.get("charge_ids"))

    def test_failed_legacy_record_does_not_lock(self):
        state = {"charge_ids": {"bad-1": {"ts": 1.0, "amount": 5.0,
                                          "result": {"ok": False}}}}
        self.assertEqual(idem.check(state, "charge_ids", "bad-1", amount=5.0)[0], "fresh")

    def test_prune_keeps_newest(self):
        state = {}
        for index in range(5):
            idem.remember(state, "charge_ids", "tx-%d" % index, {"ok": True},
                          amount=1.0, now=1000 + index, max_items=3)
        self.assertEqual(sorted(state["charge_ids"]), ["tx-2", "tx-3", "tx-4"])

    def test_prune_on_missing_bucket_is_noop(self):
        self.assertEqual(idem.prune({}, "charge_ids"), 0)


if __name__ == "__main__":
    unittest.main()
