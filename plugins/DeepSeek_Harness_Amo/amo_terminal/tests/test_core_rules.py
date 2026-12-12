# -*- coding: utf-8 -*-
"""规则唯一化回归测试（2026-12-01）。

守住三件事：
1. 行为规则只在 core_rules.py 写一份，别的模块不许再写第二份；
2. 常驻规则块足够短（普通私聊 core ≤ 600 token 的量级）；
3. 账本能数出「重复规则」，且分层口径可用。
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


CR = load("amo_core_rules_under_test", "amo_core/core_rules.py")


def read(path):
    with open(os.path.join(ROOT, path), encoding="utf-8") as handle:
        return handle.read()


class CoreRulesTest(unittest.TestCase):
    def test_private_core_is_short(self):
        text = CR.core_text()
        # 汉字 ~1.5 token 的保守估算下也要 ≤ 600 token（≈400 字）
        self.assertLessEqual(len([ch for ch in text if "\u4e00" <= ch <= "\u9fff"]), 520, text)
        self.assertLessEqual(len(text), 640, text)

    def test_each_rule_appears_once(self):
        text = CR.core_text()
        for key in CR.RULES:
            rule = CR.RULES[key]
            if "{" in rule:      # 带占位符的只查标签出现一次（正文按参数填）
                rule = rule.split("】")[0] + "】"
            if len(rule) < 6:
                continue
            self.assertEqual(text.count(rule), 1, "规则重复注入: %s" % key)

    def test_no_duplicate_sentences(self):
        parts = CR.core_parts(name="沈心沫", call_name="阿墨", pet_names="老婆")
        seen = set()
        for part in parts:
            for sentence in part.replace("。", "\n").split("\n"):
                sentence = sentence.strip()
                if len(sentence) < 12:
                    continue
                self.assertNotIn(sentence, seen, "同一句话注入了两次: %s" % sentence)
                seen.add(sentence)

    def test_address_never_reversed(self):
        parts = CR.core_parts(call_name="阿墨", pet_names="老婆")
        joined = "\n".join(parts)
        self.assertIn("喊他「阿墨」", joined)
        self.assertIn("不许反过来叫他", joined)
        # 没定过称呼时不能凭空编一个
        plain = "\n".join(CR.core_parts(call_name="", pet_names=""))
        self.assertNotIn("【称呼】", plain)

    def test_group_rule_only_in_group(self):
        private = "\n".join(CR.core_parts(group=False))
        self.assertNotIn("【群聊】", private)
        group = "\n".join(CR.core_parts(group=True, sender="阿墨"))
        self.assertIn("【群聊】", group)
        self.assertIn("阿墨", group)


class SingleSourceTest(unittest.TestCase):
    """context.py / reply.py 里不许再出现被合并掉的那批规则文案。"""

    BANNED = ("一句话一个主语", "先辨三件事", "身体和情绪是你的", "气质基线",
              "后台不外泄", "设定不外泄", "经历归属", "引用归属", "事实来源",
              "他打字的样子", "怎么说】", "怎么叫他")

    def test_context_has_no_local_rules(self):
        text = read("amo_core/context.py")
        for word in self.BANNED:
            self.assertNotIn(word, text, "context.py 又写了一份规则: %s" % word)
        self.assertIn("_core_parts(", text)

    def test_reply_has_no_local_rules(self):
        text = read("amo_core/reply.py")
        for word in self.BANNED + ("身份优先级", "【规则】你就是沈心沫"):
            self.assertNotIn(word, text, "reply.py 又写了一份规则: %s" % word)
        self.assertIn("core_parts(", text)

    def test_behaviour_core_comes_from_registry(self):
        budget = read("amo_core/context_budget.py")
        self.assertIn("core_text", budget)
        self.assertNotIn("你就是角色本人", budget)


class LedgerLayersTest(unittest.TestCase):
    def setUp(self):
        # 让 turn_ledger 的绝对导入兜底能找到 context_budget（线上是包内相对导入）
        load("context_budget", "amo_core/context_budget.py")
        self.TL = load("amo_turn_ledger_under_test2", "amo_core/turn_ledger.py")

    def test_layers_classify(self):
        ledger = self.TL.TurnLedger()
        ledger.add_layers([
            "【时间】22:01",
            "【关于阿墨的记忆】他喜欢喝茶",
            "【归属】他说的我是他",
        ])
        self.assertGreater(ledger.sections.get("state", 0), 0)
        self.assertGreater(ledger.sections.get("memory", 0), 0)
        self.assertGreater(ledger.sections.get("core", 0), 0)

    def test_duplicates_reported(self):
        ledger = self.TL.TurnLedger()
        parts = [
            "【说话】一条说一件事，说完就停，不写旁白",
            "【说话】一条说一件事，说完就停，不写旁白",
        ]
        self.assertEqual(ledger.duplicate_extra(parts)["dup_rules"], 1)
        self.assertGreater(ledger.duplicate_extra(parts)["dup_chars"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
