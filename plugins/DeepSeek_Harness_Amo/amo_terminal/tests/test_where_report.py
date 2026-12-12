# -*- coding: utf-8 -*-
"""「别主动汇报行踪」硬规则回归测试（2026-12-06）。

用户实例：问「你吃的啥今天」，她开篇答「我在车上头，刚上车，快到家了」——
没被问的行踪照样主动播报。守住四件事：
1. 硬规则在 core_rules 一份：不主动报/他问才说/问啥答啥/别开篇汇报；
2. 检出侧 asks_about_activity：「回家没/到家了吗」算被问，「你吃的啥今天」不算；
3. 出口侧 strip_unasked_where_broadcast：只剥开篇纯播报分句，不许把正文剥碎；
4. reply.py / context.py 的接线还在（词表不许在别处再写一份）。

    python -m pytest tests/test_where_report.py -q
"""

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


CR = load("amo_core_rules_where", "amo_core/core_rules.py")


def read(path):
    with open(os.path.join(ROOT, path), encoding="utf-8") as handle:
        return handle.read()


class RuleTextTest(unittest.TestCase):
    """【别报日程】硬规则：三条都在、且常驻预算没被撑爆。"""

    def test_rule_has_three_clauses(self):
        rule = CR.RULES["no_schedule"]
        # ① 不主动报行踪/位置/在做什么，他问才说
        self.assertIn("行踪/位置/在干嘛不主动报", rule)
        self.assertIn("他问才说", rule)
        # ② 回答用户问题直接答，别附加未问的行踪/状态播报
        self.assertIn("问啥答啥", rule)
        self.assertIn("别附加没问的行踪/状态播报", rule)
        # ③ 世界状态（位置/日程）被问才说或自然带一句，别开篇汇报
        self.assertIn("位置日程被问才说或自然带一句", rule)
        self.assertIn("别开篇汇报", rule)

    def test_rule_injected_every_turn(self):
        joined = "\n".join(CR.core_parts(call_name="阿墨", pet_names="老婆"))
        self.assertIn("【别报日程】", joined)
        self.assertIn("别开篇汇报", joined)

    def test_core_budget_not_blowed(self):
        text = CR.core_text()
        self.assertLessEqual(len(text), 640, text)
        self.assertLessEqual(
            len([ch for ch in text if "\u4e00" <= ch <= "\u9fff"]), 520, text)


class AsksAboutActivityTest(unittest.TestCase):
    """「被问才说」的检出侧：行踪问法命中，普通问题不命中。"""

    ASK = ("你在干嘛", "在干嘛", "干嘛呢", "你在哪", "在哪呢",
           "回家没", "回家了吗", "到家没", "到家了吗", "回来了吗",
           "忙吗", "吃了吗", "下班了吗", "在吗")

    NOT_ASK = ("你吃的啥今天", "今天吃什么", "具身智能最终受益者",
               "今天天气怎么样", "这个电影好看吗", "你看的什么书")

    def test_where_questions_detected(self):
        for s in self.ASK:
            self.assertTrue(CR.asks_about_activity(s), "没检出: %s" % s)

    def test_plain_questions_not_flagged(self):
        for s in self.NOT_ASK:
            self.assertFalse(CR.asks_about_activity(s), "误检出: %s" % s)

    def test_empty_safe(self):
        self.assertFalse(CR.asks_about_activity(""))
        self.assertFalse(CR.asks_about_activity(None))


class StripWhereBroadcastTest(unittest.TestCase):
    """出口剥离：开篇纯行踪播报剥掉，正文留住；剥剩没正文就不剥。"""

    def test_user_example_stripped_to_answer(self):
        got = CR.strip_unasked_where_broadcast(
            "我在车上头，刚上车，快到家了。吃的外卖。")
        self.assertEqual(got, "吃的外卖。")

    def test_multi_clause_head_stripped(self):
        got = CR.strip_unasked_where_broadcast("刚下班，在回家路上，快到家了。累死了。")
        self.assertEqual(got, "累死了。")

    def test_busy_head_stripped(self):
        got = CR.strip_unasked_where_broadcast("我在忙，等下回你。")
        self.assertEqual(got, "等下回你。")

    def test_substantive_clause_untouched(self):
        # 「在家吃的泡面」——「在家」后面接着就是答案，不是纯播报，不许动
        for s in ("在家吃的泡面。", "刚吃完饭就躺着，啥也没干。"):
            self.assertEqual(CR.strip_unasked_where_broadcast(s), s)

    def test_no_body_keeps_original(self):
        # 剥完没正文：整句就是行踪播报时保留原句（宁多留不剥碎）
        for s in ("我在家呢。", "我在车上。", "快到家了。"):
            self.assertEqual(CR.strip_unasked_where_broadcast(s), s)

    def test_empty_safe(self):
        self.assertEqual(CR.strip_unasked_where_broadcast(""), "")
        self.assertEqual(CR.strip_unasked_where_broadcast(None), "")


class WiringTest(unittest.TestCase):
    """reply.py / context.py 接线还在；词表不许在别处再写一份。"""

    def test_reply_wires_detector_and_strip(self):
        src = read("amo_core/reply.py")
        self.assertIn("asks_about_activity", src)
        self.assertIn("strip_unasked_where_broadcast", src)
        self.assertIn("if not asked_activity:", src)
        # 行踪问法词表只在 core_rules 一份，reply.py 里不许再抄一份
        self.assertNotIn("回家没|到家没", src)

    def test_context_marks_world_state(self):
        src = read("amo_core/context.py")
        self.assertIn("被问才说，别主动汇报行踪", src)

    def test_core_rules_holds_word_list(self):
        src = read("amo_core/core_rules.py")
        self.assertIn("ACTIVITY_ASK_RE", src)
        self.assertIn("回家没", src)
        self.assertIn("到家了吗", src)


if __name__ == "__main__":
    unittest.main(verbosity=2)