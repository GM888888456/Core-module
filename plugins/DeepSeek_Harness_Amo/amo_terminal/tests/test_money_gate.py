# -*- coding: utf-8 -*-
"""钱/投资信息关键词门控回归测试（2026-12-06 Agent8）。

背景：money/invest/debt/borrow 行原来每轮全量注入（task 层噪声源，
turn_ledger 实测 task 层每轮 1561~1764 字），闲聊轮把无关的「钱包/持仓/欠账」
塞给模型，淹没对话。修法：economy._MONEY_KEYS 关键词门控——
text 非空且不沾钱/投资/经济关键词 → 不注入；gift/repay 事件驱动不门控。

    cd /data/astrbot/plugins/DeepSeek_Harness_Amo_Terminal
    python3 tests/test_money_gate.py
"""

from __future__ import annotations

import ast
import importlib.util
import os
import sys
import unittest
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
ECONOMY = os.path.join(ROOT, "amo_core", "economy.py")


def load_pieces():
    """从 economy.py 抽出模块级 helper 与四个被门控的方法（不加载整个模块）。"""
    src = open(ECONOMY, encoding="utf-8").read()
    tree = ast.parse(src)
    out = {}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "_money_relevant":
            out["_money_relevant"] = ast.get_source_segment(src, node)
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id == "_MONEY_KEYS":
                    out["_MONEY_KEYS"] = ast.get_source_segment(src, node)
    cls = [n for n in tree.body
           if isinstance(n, ast.ClassDef) and n.name == "EconomyMixin"][0]
    for node in cls.body:
        if isinstance(node, ast.FunctionDef) and node.name in (
                "_money_line", "_invest_line", "_debt_line", "_borrow_line"):
            out[node.name] = ast.get_source_segment(src, node)
    ns = {"_label_bus": None}
    for key in ("_MONEY_KEYS", "_money_relevant",
                "_money_line", "_invest_line", "_debt_line", "_borrow_line"):
        exec(compile(out[key], "<t>", "exec"), ns)
    return ns


NS = load_pieces()


class Stub:
    """最小桩：只给门控后真正会走到的属性。"""

    def __init__(self):
        self.state = SimpleNamespace(invest={})

    def cfg_bool(self, key, default=False):
        return False

    def _money_pool(self):
        return (100.0, 200.0)

    _money_relevant = staticmethod(NS["_money_relevant"])
    _money_line = NS["_money_line"]
    _invest_line = NS["_invest_line"]
    _debt_line = NS["_debt_line"]
    _borrow_line = NS["_borrow_line"]


class MoneyRelevantTest(unittest.TestCase):
    def test_keyword_hits(self):
        for text in ("你有多少钱？", "股票涨了吗", "还钱", "公司项目预算",
                     "这个月开销太大", "买还是卖", "工资发了吗", "理财收益如何"):
            self.assertTrue(NS["_money_relevant"](text), text)

    def test_casual_misses(self):
        for text in ("今天天气真好", "你在干嘛", "嗯嗯", "晚上吃啥", "", None,
                     "三年级那天你干啥了"):
            self.assertFalse(NS["_money_relevant"](text), text)


class GateTest(unittest.TestCase):
    def setUp(self):
        self.s = Stub()

    def test_money_line_gated(self):
        self.assertEqual(self.s._money_line("今天天气真好"), "")
        out = self.s._money_line("你有多少钱？")
        self.assertTrue(out.startswith("【钱】"), out[:20])

    def test_invest_line_gated(self):
        self.assertEqual(self.s._invest_line("你在干嘛"), "")
        out = self.s._invest_line("股票买了什么")
        self.assertIn("【投资】", out)

    def test_debt_borrow_gated(self):
        # 门控在 _finance/_money_pool 之前生效：桩没有 _finance 也能安全返回
        self.assertEqual(self.s._debt_line(True, "在干嘛"), "")
        self.assertEqual(self.s._borrow_line(True, "在干嘛"), "")
        # 谈钱时穿透门控（走到后续逻辑；桩无 _finance → 按无数据返回空，不炸）
        self.s._finance = lambda: None
        self.assertEqual(self.s._debt_line(True, "还钱"), "")
        out = self.s._borrow_line(True, "缺钱")
        self.assertIn("【没钱了】", out)  # 门控穿透，借钱行照常输出

    def test_backward_compatible_no_text(self):
        # text=None（旧调用方式）→ 行为不变，不门控
        self.assertTrue(self.s._money_line().startswith("【钱】"))
        self.assertIn("【投资】", self.s._invest_line())

    def test_can_ask_gate_still_first(self):
        # can_ask=False 时即使谈钱也不注入（原有私聊+相恋门槛不变）
        self.assertEqual(self.s._debt_line(False, "还钱"), "")
        self.assertEqual(self.s._borrow_line(False, "缺钱"), "")


if __name__ == "__main__":
    unittest.main(verbosity=2)