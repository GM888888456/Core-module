# -*- coding: utf-8 -*-
"""注入侧预算修复回归（2026-12-06 Agent8）：
① 多行块按行边界截断（不再注入"半条记忆"）；单行退句读边界；
② memory 配额 0.10→0.13（dialogue 0.25→0.22 让份额）；
③ adjust_budget 接线后各意图配额正确且不超总预算。

    cd /data/astrbot/plugins/DeepSeek_Harness_Amo_Terminal
    python3 tests/test_budget_linecut.py
"""

from __future__ import annotations

import importlib.util
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def load_cb():
    # context_budget 顶部会 import core_rules（纯标准库），直接按文件加载
    path = os.path.join(ROOT, "amo_core", "context_budget.py")
    if os.path.join(ROOT, "amo_core") not in sys.path:
        sys.path.insert(0, os.path.join(ROOT, "amo_core"))
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    spec = importlib.util.spec_from_file_location("amo_cb_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["amo_cb_under_test"] = mod
    spec.loader.exec_module(mod)
    return mod


CB = load_cb()


class LineBoundaryCutTest(unittest.TestCase):
    def test_multiline_block_keeps_complete_lines(self):
        """多行记忆块超配额：截断点必须落在行边界，不留半行。"""
        lines = ["他喜欢喝茶", "她怕打雷", "他说过年回家", "她养了一只猫",
                 "他记得她的生日", "她喜欢贵州的酸汤鱼"]
        block = "【关于对方的记忆】\n" + "\n".join("· " + x for x in lines)
        budget = CB.ContextBudget(total_budget=600)
        cut = budget._cut_to_tokens(block, 60)
        self.assertTrue(cut)
        body = cut.rstrip("…").split("\n")
        # 除首行（标题）外，其余每行都应是完整的「· xxx」行
        for line in body[1:]:
            if line.strip():
                self.assertTrue(line.startswith("· "), "半行泄漏: %r" % line)
        # 且截断后的内容确实是原块的前缀（没造字）
        self.assertTrue(block.startswith(cut.rstrip("…")))

    def test_multiline_drops_partial_line_entirely(self):
        """一行都放不下时返回空（fit 按 drop 处理），不输出半行。"""
        block = "【关于对方的记忆】\n" + "· " + "很长很长的一条记忆" * 20
        budget = CB.ContextBudget(total_budget=600)
        cut = budget._cut_to_tokens(block, 10)
        self.assertEqual(cut, "")

    def test_single_line_falls_back_to_sentence_boundary(self):
        """单行长记忆：截断点后半段有句读就退到句末，不切半句。"""
        text = "他第一次见面就说她像酸汤鱼。后来每次聊到吃的她都多问一句。再后来他记住了她的口味。"
        budget = CB.ContextBudget(total_budget=600)
        cut = budget._cut_to_tokens(text, 40)
        self.assertTrue(cut)
        core = cut.rstrip("…")
        self.assertTrue(core.endswith(("。", "！", "？", "…")),
                        "单行截断没退到句读: %r" % core)

    def test_fit_memory_layer_no_half_lines(self):
        """走 fit 全链路：memory 层超配额时注入的也是完整行。"""
        parts = ["【核心规则】要短句",
                 "【关于对方的记忆】\n" + "\n".join("· 记忆条目%d" % i for i in range(30))]
        budget = CB.ContextBudget(total_budget=800)
        kept, _audit = budget.fit(parts)
        mem = [p for p in kept if p.startswith("【关于")]
        self.assertTrue(mem)
        for line in mem[0].rstrip("…").split("\n")[1:]:
            if line.strip():
                self.assertTrue(line.startswith("· "), "半行泄漏: %r" % line)


class RatioTest(unittest.TestCase):
    def test_ratios_sum_to_one(self):
        self.assertAlmostEqual(sum(CB.LAYER_RATIOS.values()), 1.0, places=6)

    def test_memory_ratio_raised(self):
        self.assertEqual(CB.LAYER_RATIOS["memory"], 0.13)
        self.assertEqual(CB.LAYER_RATIOS["dialogue"], 0.22)

    def test_memory_allocation_bigger_than_before(self):
        b = CB.ContextBudget(total_budget=4000)
        self.assertGreaterEqual(b.allocations["memory"], 520)  # 0.13*4000


class AdjustBudgetTest(unittest.TestCase):
    def test_memory_intent_gets_more(self):
        b = CB.ContextBudget(total_budget=4000)
        b.adjust_budget("你还记得我以前说过什么吗")
        self.assertGreaterEqual(b.allocations["memory"], int(4000 * 0.18))

    def test_howto_intent_memory_smaller(self):
        b = CB.ContextBudget(total_budget=4000)
        b.adjust_budget("这个步骤怎么做")
        self.assertLess(b.allocations["memory"], int(4000 * 0.13))

    def test_default_intent_uses_ratios(self):
        b = CB.ContextBudget(total_budget=4000)
        b.adjust_budget("今天天气不错")
        self.assertEqual(b.allocations["memory"], int(4000 * 0.13))

    def test_never_exceeds_total(self):
        for intent in ("记得", "上次", "怎么", "你好", "", None):
            b = CB.ContextBudget(total_budget=4000)
            b.adjust_budget(intent)
            self.assertLessEqual(sum(b.allocations.values()), 4000)


class ReplyDeadCodeTest(unittest.TestCase):
    def test_reply_system_memory_block_removed(self):
        """reply.py 系统侧记忆块死代码已删（唯一调用方恒传空）。"""
        src = open(os.path.join(ROOT, "amo_core", "reply.py"), encoding="utf-8").read()
        self.assertNotIn('system_parts.append("【关于" + name + "的记忆】', src)


if __name__ == "__main__":
    unittest.main(verbosity=2)