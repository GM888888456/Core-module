# -*- coding: utf-8 -*-
"""个税 / 工资 / 月供的十进制口径（F002）。

宿主机就能跑：
    python3 -m pytest tests/test_payroll.py -q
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


L = load("amo_fin_ledger_pay", "ledger.py")


class IncomeTaxTest(unittest.TestCase):
    def test_brackets(self):
        self.assertEqual(L.income_tax(0), 0.0)
        self.assertEqual(L.income_tax(-100), 0.0)
        self.assertEqual(L.income_tax(3000), 90.0)          # 3000 × 3%
        self.assertEqual(L.income_tax(3550.94), 145.09)     # 90 + 550.94 × 10%
        self.assertEqual(L.income_tax(float("nan")), 0.0)

    def test_high_bracket(self):
        # 逐档累加：3000×3%+9000×10%+13000×20%+10000×25%+20000×30%+25000×35%+20000×45%
        self.assertEqual(L.income_tax(100000), 29840.0)


class PayrollTest(unittest.TestCase):
    def test_typical_salary(self):
        pay = L.payroll(13000)
        self.assertEqual(pay["social"], {"养老": 1040.0, "医疗": 260.0,
                                         "失业": 65.0, "公积金": 1560.0})
        self.assertEqual(pay["social_total"], 2925.0)
        self.assertEqual(pay["taxable"], 5075.0)
        self.assertEqual(pay["tax"], 297.5)
        self.assertEqual(pay["net"], 9777.5)

    def test_net_equals_gross_minus_deductions(self):
        pay = L.payroll(23800.75, 500.25)
        expected = round(pay["gross"] + pay["bonus"] - pay["social_total"] - pay["tax"], 2)
        self.assertEqual(pay["net"], expected)

    def test_half_cent_rounds_up(self):
        # taxable × 25% 正好卡在 4477.735：按分四舍五入是 4477.74（以前浮点给 4477.73）
        pay = L.payroll(42000.5, 1000.55)
        self.assertEqual(pay["tax"], 4477.74)
        self.assertEqual(pay["net"], 29073.2)

    def test_junk_salary_is_zero_not_nan(self):
        pay = L.payroll(float("nan"))
        self.assertEqual(pay["net"], 0.0)
        self.assertEqual(pay["social_total"], 0.0)
        pay = L.payroll("abc")
        self.assertEqual(pay["net"], 0.0)

    def test_more_salary_more_net(self):
        self.assertGreater(L.payroll(20000)["net"], L.payroll(10000)["net"])


class LoanTest(unittest.TestCase):
    def test_equal_installment(self):
        # 448000、4.1%、30 年
        self.assertEqual(L.monthly_loan(448000), 2164.73)

    def test_guards(self):
        self.assertEqual(L.monthly_loan(0), 0.0)
        self.assertEqual(L.monthly_loan(-5), 0.0)
        self.assertEqual(L.monthly_loan(float("nan")), 0.0)
        self.assertEqual(L.monthly_loan(1200, annual_rate=0, months=12), 100.0)
        self.assertEqual(L.monthly_loan(1200, months=0), 0.0)

    def test_shorter_loan_costs_more_per_month(self):
        self.assertGreater(L.monthly_loan(300000, months=120),
                           L.monthly_loan(300000, months=360))


if __name__ == "__main__":
    unittest.main()
