# -*- coding: utf-8 -*-
"""生成后病句校验的回归测试（2026-12-06）。

守住两件事：
1. 病句校验单测——错乱句被拦、通顺句放行（含用户反馈的那条原句）；
2. 接线——core_rules 有「先定主干再扩句」硬规则、context/reply/main 都接了闸门。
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


GG = load("amo_grammar_guard", "amo_core/grammar_guard.py")
CR = load("amo_core_rules_grammar", "amo_core/core_rules.py")


def read(path):
    with open(os.path.join(ROOT, path), encoding="utf-8") as handle:
        return handle.read()


#: 用户反馈的原句 + 各拆出来的病句：都必须被拦。
BAD_SENTENCES = [
    "那当然是先富起来做机器人的，打工人领个你回家？",
    "领个你回家",
    "打工人领个你回家？",
    "那当然是先富起来做机器人的。",
    "先富起来做机器人的",
    "带个他回家",
]

#: 日常口语/表情/短语气/正确语序：都必须放行。
GOOD_SENTENCES = [
    "群里一百多人呢，你嘴上没个把门的 (￣▽￣)~*",
    "腿有啥好看的嘛",
    "我都投完了，你再催我币就没了",
    "嗯",
    "就这？",
    "要得，我记下了",
    "多你一个不多，少你一个不少",
    "我这就去贵安看机房，路上得半小时",
    "所以我就不去了",
    "不过你也别太当真",
    "然后呢",
    "站起来做运动",
    "那当然是开玩笑的",
    "那当然是骗人的",
    "那当然是好事",
    "那当然是他干的",
    "忙不过来",
    "接过来看看",
    "把你领回家",
    "我给你个机会",
    "买个你爱吃的",
    "具身智能最终受益的应该是头部厂商",
    "那当然是先富起来的那批人",
    "我先富起来再说",
    "这就是用来做的",
    "那当然是我做的",
]


class CheckGrammarTest(unittest.TestCase):
    def test_bad_sentences_blocked(self):
        for sentence in BAD_SENTENCES:
            with self.subTest(sentence=sentence):
                self.assertTrue(GG.check_grammar(sentence),
                                "病句没被拦: %s" % sentence)

    def test_good_sentences_pass(self):
        for sentence in GOOD_SENTENCES:
            with self.subTest(sentence=sentence):
                self.assertEqual(GG.check_grammar(sentence), [],
                                 "通顺句被误拦: %s" % sentence)

    def test_reports_each_defect_class(self):
        reasons = GG.check_grammar("那当然是先富起来做机器人的，打工人领个你回家？")
        joined = "；".join(reasons)
        self.assertIn("宾语错位", joined)      # 领个你回家
        self.assertIn("动词杂糅", joined)      # 富起来做
        self.assertIn("缺主干", joined)        # 判断句无名词中心语

    def test_short_and_empty_pass(self):
        for sentence in ("", "   ", "嗯", "好嘞", "？"):
            self.assertEqual(GG.check_grammar(sentence), [], sentence)


class SafeShortTest(unittest.TestCase):
    def test_falls_back_to_neutral_when_all_broken(self):
        out = GG.safe_short("那当然是先富起来做机器人的，领个你回家", "",
                            group=True, rng=_FixedRng("这个我得想想。"))
        self.assertEqual(out, "这个我得想想。")

    def test_reuses_a_fluent_clause_when_available(self):
        out = GG.safe_short("那当然是先富起来做机器人的，我回去再想想", "",
                            group=False, rng=_FixedRng("嗯？"))
        self.assertIn("我回去再想想", out)


class GuardReplyTest(unittest.TestCase):
    def test_clean_text_untouched(self):
        import asyncio
        text, info = asyncio.run(
            GG.guard_reply("我把你领回家", "具身智能最终受益者"))
        self.assertEqual(info["action"], "pass")
        self.assertEqual(text, "我把你领回家")

    def test_rewrite_used_when_it_fixes(self):
        import asyncio

        async def rewrite(_text, _reasons, _incoming):
            return "最终受益的应该是头部厂商"

        text, info = asyncio.run(
            GG.guard_reply("那当然是先富起来做机器人的，领个你回家",
                           "具身智能最终受益者", rewrite=rewrite))
        self.assertEqual(info["action"], "rewritten")
        self.assertEqual(text, "最终受益的应该是头部厂商")

    def test_degrade_when_rewrite_still_broken(self):
        import asyncio

        async def rewrite(_text, _reasons, _incoming):
            return "那当然是先富起来做机器人的，领个你回家"   # 重写后还是病句

        # safe_short 用 random.choice；这里直接验证降级动作与结果非空。
        text, info = asyncio.run(
            GG.guard_reply("那当然是先富起来做机器人的，领个你回家",
                           "具身智能最终受益者", rewrite=rewrite, group=True))
        self.assertEqual(info["action"], "degraded")
        self.assertTrue(str(text).strip())
        self.assertEqual(GG.check_grammar(text), [])

    def test_rewrite_exception_does_not_block(self):
        import asyncio

        async def boom(_text, _reasons, _incoming):
            raise RuntimeError("模型挂了")

        text, info = asyncio.run(
            GG.guard_reply("领个你回家", "x", rewrite=boom))
        self.assertEqual(info["action"], "degraded")
        self.assertTrue(str(text).strip())


class RewritingPromptTest(unittest.TestCase):
    def test_prompt_carries_trunk_constraint(self):
        prompt = GG.rewrite_prompt("领个你回家", ["宾语错位"], "具身智能最终受益者")
        self.assertIn("先定主干", prompt)
        self.assertIn("主谓宾", prompt)
        self.assertIn("宾语错位", prompt)


class HardRuleWiringTest(unittest.TestCase):
    def test_core_rules_has_trunk_rule(self):
        self.assertIn("先定主干", CR.RULES["manner"])
        self.assertIn("宾语别错位", CR.RULES["manner"])
        self.assertIn("抽象话题", CR.GROUP_RULES["abstract_topic"])
        self.assertIn("先在心里定主干", CR.GROUP_RULES["abstract_topic"])

    def test_looks_abstract_detects_topic(self):
        self.assertTrue(CR.looks_abstract("具身智能最终受益者是谁"))
        self.assertTrue(CR.looks_abstract("你怎么看内卷"))
        self.assertFalse(CR.looks_abstract("吃了吗"))

    def test_group_core_includes_abstract_rule(self):
        joined = "\n".join(CR.core_parts(group=True, sender="x"))
        self.assertIn("抽象话题", joined)
        private = "\n".join(CR.core_parts())
        self.assertNotIn("抽象话题", private)

    def test_private_core_stays_in_budget(self):
        text = CR.core_text()
        # 预算口径以主工作区单一来源为准：汉字≤520 且 总字符≤640。
        # 2026-12-06 新增的硬规则里，对象边界/角色本人/开场去重这三条与
        # persona_core.py 的【隐私与边界】/身份/说话方式重复，已从常驻规则
        # 移除（保义压缩），核心回到 462 汉字 / 635 总字符。
        self.assertLessEqual(len([c for c in text if "\u4e00" <= c <= "\u9fff"]), 520)
        self.assertLessEqual(len(text), 640)


class ExitWiringTest(unittest.TestCase):
    def test_main_wires_guard(self):
        src = read("main.py")
        self.assertIn("grammar_guard", src)
        self.assertIn("guard_reply", src)
        self.assertIn("rewrite_grammar", src)

    def test_reply_wires_guard(self):
        src = read("amo_core/reply.py")
        self.assertIn("guard_reply", src)
        self.assertIn("rewrite_grammar", src)

    def test_llm_service_has_rewrite(self):
        src = read("amo_core/llm_service.py")
        self.assertIn("def rewrite_grammar", src)

    def test_context_gates_finance_on_abstract_topic(self):
        src = read("amo_core/context.py")
        # 钱/投资/欠账行按本轮消息关键词门控（economy._MONEY_KEYS）：抽象话题
        # （如「具身智能最终受益者」）不沾钱词 → 钱包/持仓/欠账不注入，免得模型
        # 把上下文里的钱当话题原料答出病句。抽象话题「先定主干」规则在 core_rules
        # （GROUP_RULES.abstract_topic），群聊默认带。
        self.assertIn("self._money_line(event.message_str", src)
        self.assertIn("self._invest_line(event.message_str", src)
        self.assertIn("_MONEY_KEYS", src)


class _FixedRng:
    """safe_short 的 rng 替身：永远返回同一个值，方便断言。"""

    def __init__(self, value):
        self._value = value

    def choice(self, pool):
        return self._value


if __name__ == "__main__":
    unittest.main(verbosity=2)