# -*- coding: utf-8 -*-
"""上下文预算器测试：唯一总预算、硬约束、分层裁剪、审计。"""

from __future__ import annotations

import importlib.util
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, path))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


CB = load("amo_context_budget", "amo_core/context_budget.py")


class BudgetTest(unittest.TestCase):
    def test_single_total_source(self):
        budget = CB.ContextBudget()
        self.assertEqual(budget.total, CB.MAX_CONTEXT_TOKENS)
        self.assertLessEqual(sum(budget.allocations.values()), budget.total)
        self.assertTrue(budget.check())

    def test_adjust_budget_never_exceeds_total(self):
        budget = CB.ContextBudget()
        for intent in ("你还记得上次吗", "这个怎么做", "今天吃什么"):
            budget.adjust_budget(intent)
            self.assertLessEqual(sum(budget.allocations.values()), budget.total, intent)
            self.assertTrue(budget.check())

    def test_check_raises_on_overflow(self):
        budget = CB.ContextBudget()
        budget.allocations["core"] = budget.total + 1
        with self.assertRaises(CB.BudgetExceeded):
            budget.check()

    def test_layer_classification(self):
        self.assertEqual(CB.ContextBudget.layer_of("姓名：沈心沫"), "core")
        self.assertEqual(CB.ContextBudget.layer_of("【心情】心情：平静。"), "state")
        self.assertEqual(CB.ContextBudget.layer_of("【当前状态】\n工作：已入职"), "state")
        self.assertEqual(CB.ContextBudget.layer_of("[CURRENT_STATE]\n工作状态：employed"), "state")
        self.assertEqual(CB.ContextBudget.layer_of("【关于阿墨的记忆】\n他喜欢…"), "memory")
        self.assertEqual(CB.ContextBudget.layer_of("【群聊】这是群聊"), "core")
        self.assertEqual(CB.ContextBudget.layer_of("【调试】内部日志"), "drop")

    def test_fit_keeps_core_and_drops_debug(self):
        budget = CB.ContextBudget()
        kept, audit = budget.fit(["【调试】不许进模型", "【心情】心情：平静。"])
        self.assertEqual(kept, ["【心情】心情：平静。"])
        self.assertIn("context=", audit)
        self.assertIn("trimmed=", audit)

    def test_fit_truncates_oversized_layer(self):
        budget = CB.ContextBudget(total_budget=200)
        # core 只占 26% ≈ 52 token ≈ 34 汉字
        huge = "【你是谁】" + "很" * 400
        kept, audit = budget.fit([huge])
        self.assertEqual(len(kept), 1)
        self.assertLess(CB.count_tokens(kept[0]), 120)
        self.assertIn("core", audit)

    def test_fit_only_allowed_layers(self):
        budget = CB.ContextBudget()
        kept, _ = budget.fit(
            ["【你是谁】身份规则", "【心情】心情：平静。"],
            allow_layers=("state",),
        )
        self.assertEqual(kept, ["【心情】心情：平静。"])

    def test_trim_text_respects_dialogue_budget(self):
        budget = CB.ContextBudget(total_budget=200)
        text = "他" * 500
        cut = budget.trim_text(text, "dialogue")
        self.assertLessEqual(CB.count_tokens(cut), budget.allocations["dialogue"])
        self.assertTrue(cut.endswith("…"))

    def test_audit_reports_each_layer(self):
        budget = CB.ContextBudget()
        budget.fit(["【心情】心情：平静。", "【群聊】这是群聊。"])
        audit = budget.audit()
        for name in ("context=", "core=", "state=", "task="):
            self.assertIn(name, audit)

    def test_total_spent_never_exceeds_total(self):
        budget = CB.ContextBudget(total_budget=300)
        parts = ["【心情】" + "平" * 200, "【群聊】" + "群" * 200, "姓名：" + "沫" * 400]
        budget.fit(parts)
        self.assertLessEqual(budget.total_spent(), budget.total)


if __name__ == "__main__":
    unittest.main()
