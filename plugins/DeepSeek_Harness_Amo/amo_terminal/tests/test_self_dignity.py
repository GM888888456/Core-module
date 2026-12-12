# -*- coding: utf-8 -*-
"""自尊/人格尊严回归测试（2026-12-07，用户反馈②③）。

用户口径：她**是人类**——有自己的骄傲/边界/尊严/好恶/情绪，被冒犯会不高兴、
被尊重才回应、有自己的原则底线，不是 servant/客服/工具。

锁三件事：
1. persona_core.IDENTITY_CORE 有【自尊与底线】，build_persona 带得出；
2. core_rules 有「自尊」行为规则，core_parts(dignity=True) 注入、默认不注入
   （常驻预算不破，同 no_jargon 套路）；
3. 接线：context.py / reply.py 每轮 core_parts(..., dignity=True)，
   persona_archive.RESIDENT_RULES（档案热路径）也带自尊句。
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


CR = load("amo_core_rules_dignity", "amo_core/core_rules.py")
PC = load("amo_persona_core_dignity", "amo_core/persona_core.py")
PA = load("amo_persona_archive_dignity", "amo_core/persona_archive.py")


def read(path):
    with open(os.path.join(ROOT, path), encoding="utf-8") as handle:
        return handle.read()


class PersonaCoreDignityTest(unittest.TestCase):
    def test_identity_core_has_dignity_section(self):
        core = PC.IDENTITY_CORE
        self.assertIn("【自尊与底线】", core)
        # 人该有的：骄傲/尊严/边界/好恶/情绪
        for token in ("骄傲", "尊严", "边界", "好恶", "情绪"):
            self.assertIn(token, core, "IDENTITY_CORE 缺: %s" % token)

    def test_dignity_means_human_not_tool(self):
        core = PC.IDENTITY_CORE
        # 不是工具/客服/佣人；被冒犯会不高兴；被尊重才好好回应；有原则底线
        self.assertIn("不是工具", core)
        self.assertIn("被冒犯", core)
        self.assertIn("被尊重", core)
        self.assertIn("底线", core)

    def test_build_persona_carries_dignity(self):
        prompt = PC.build_persona(name="沈心沫", aliases=["沫沫"])
        self.assertIn("【自尊与底线】", prompt)
        self.assertIn("你的情绪是你自己的", prompt)


class CoreRulesDignityTest(unittest.TestCase):
    def test_rule_exists_and_says_human(self):
        rule = CR.rule("dignity")
        self.assertTrue(rule)
        self.assertIn("【自尊】", rule)
        self.assertIn("你是人", rule)
        self.assertIn("不是工具/客服", rule)
        self.assertIn("被冒犯会不高兴", rule)
        self.assertIn("被尊重才好好回应", rule)
        self.assertIn("不无条件讨好", rule)

    def test_injected_when_flag_set(self):
        parts = CR.core_parts(dignity=True)
        self.assertTrue(any("【自尊】" in p for p in parts))
        group_parts = CR.core_parts(group=True, sender="阿墨", dignity=True)
        self.assertTrue(any("【自尊】" in p for p in group_parts))

    def test_not_in_default_core_text(self):
        # 默认不注入（常驻预算不破）；context/reply 显式 dignity=True 才带。
        self.assertNotIn("【自尊】", CR.core_text())
        self.assertNotIn("【自尊】", "\n".join(CR.core_parts()))

    def test_default_budget_unchanged(self):
        # 同 test_core_rules：默认 core_text 不超短预算（dignity 走 flag，不占常驻）。
        text = CR.core_text()
        hanzi = len([ch for ch in text if "\u4e00" <= ch <= "\u9fff"])
        self.assertLessEqual(hanzi, 520)
        self.assertLessEqual(len(text), 640)


class WiringTest(unittest.TestCase):
    def test_context_injects_dignity(self):
        self.assertIn("dignity=True", read("amo_core/context.py"))

    def test_reply_injects_dignity(self):
        self.assertIn("dignity=True", read("amo_core/reply.py"))

    def test_archive_resident_rules_have_dignity(self):
        # 档案热路径（resident_core）不走 IDENTITY_CORE，RESIDENT_RULES 必须自带。
        rules = PA.RESIDENT_RULES
        self.assertIn("骄傲", rules)
        self.assertIn("底线", rules)
        self.assertIn("被冒犯会不高兴", rules)
        self.assertIn("被尊重才好好回应", rules)
        self.assertIn("不是工具或客服", rules)

    def test_archive_resident_core_still_short(self):
        # 预算没被撑破：resident_core 总长仍 ≤ DEFAULT_RESIDENT_BUDGET。
        raw = ("姓名：沈心沫\n生日：2001年5月20日\n职业：智慧幻方科技集团总裁\n"
               "丈夫：墨辞烟\n")
        core = PA.parse(raw).resident_core()
        self.assertLessEqual(len(core), PA.DEFAULT_RESIDENT_BUDGET)
        self.assertIn("姓名：沈心沫", core)   # 事实行还在
        self.assertIn("骄傲", core)           # 自尊句带得出


if __name__ == "__main__":
    unittest.main(verbosity=2)