# -*- coding: utf-8 -*-
"""内部机制词黑话回归测试（2026-12-06）。

用户看群聊反馈：bot 把内部检索机制说出口了——「abstain 闸门该开就开」「库里压根就
没这条」「不是检索拉不到，是根本没存过」「这不算漂移，算你考我考错库了」。真人不说
「检索/召回/abstain/闸门/库/证据包/漂移/RRF/FTS/向量/索引」这些黑话。

锁三件事：
1. 硬规则（core_rules.no_jargon）含禁词清单＋转人话映射，且 core_parts(no_jargon=) 注入；
2. find_internal_jargon 能把每条实例里的内部词都揪出来（被拦）；
3. de_jargon 把内部词转成人话（转完无残留、出现对应人话）。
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


CR = load("amo_core_rules_jargon", "amo_core/core_rules.py")


def read(path):
    with open(os.path.join(ROOT, path), encoding="utf-8") as handle:
        return handle.read()


#: 用户给的四条群聊实例。
EXAMPLES = [
    "abstain 闸门该开就开",
    "库里压根就没这条",
    "不是检索拉不到，是根本没存过",
    "这不算漂移，算你考我考错库了",
]

#: 2026-12-07（用户反馈·机器腔）：私聊实例——「没存过」仍是数据库词。
SELF_EXAMPLES = [
    "我都没存过这玩意的介绍",
    "没存过，不骗你",
]


class HardRuleTest(unittest.TestCase):
    def test_rule_lists_forbidden_words(self):
        rule = CR.rule("no_jargon")
        for word in ("检索", "召回", "abstain", "闸门", "库", "证据包", "漂移",
                     "索引", "存过"):
            self.assertIn(word, rule, "硬规则漏了禁词: %s" % word)

    def test_rule_carries_human_mapping(self):
        rule = CR.rule("no_jargon")
        # 转人话映射：想不起来 / 没这事·不记得了（2026-12-07 起不再教「没存过这事」）/ 我想了想
        self.assertIn("想不起来", rule)
        self.assertIn("没这事", rule)
        self.assertIn("不记得了", rule)
        self.assertIn("我想了想", rule)

    def test_rule_injected_when_flag_set(self):
        parts = CR.core_parts(no_jargon=True)
        self.assertTrue(any("别飙黑话" in p for p in parts))

    def test_not_in_default_core_text(self):
        # 默认不注入（常驻预算不被撑爆）；context/reply 显式 no_jargon=True 才带。
        self.assertNotIn("别飙黑话", CR.core_text())

    def test_internal_jargon_covers_rule_words(self):
        # 出口 scrub 的词表与硬规则同一份来源，禁词必须都在。
        for word in ("检索", "召回", "abstain", "闸门", "库", "证据包", "漂移",
                     "RRF", "FTS", "向量", "索引",
                     "没存过", "存过", "库里没", "检索拉不到"):
            self.assertIn(word, CR.INTERNAL_JARGON)


class DetectTest(unittest.TestCase):
    def test_every_example_is_flagged(self):
        for sentence in EXAMPLES + SELF_EXAMPLES:
            with self.subTest(sentence=sentence):
                self.assertTrue(CR.find_internal_jargon(sentence),
                                "实例没被检出内部词: %s" % sentence)

    def test_each_term_detected(self):
        for term in CR.INTERNAL_JARGON:
            with self.subTest(term=term):
                self.assertIn(term, CR.find_internal_jargon("这里有个%s" % term))

    def test_clean_text_passes(self):
        # 2026-12-07：「没存过这事」本身也是机器腔，挪去实例；干净的是人话版本。
        for clean in ("想不起来了", "没这事", "没印象", "不记得了",
                      "我想了想，翻了下记忆", "记不清咯"):
            self.assertEqual(CR.find_internal_jargon(clean), [], clean)


class DeJargonTest(unittest.TestCase):
    def test_retrieval_to_human(self):
        out = CR.de_jargon("不是检索拉不到，是根本没存过")
        self.assertIn("想不起来了", out)
        self.assertNotIn("检索", out)

    def test_abstain_gate_to_human(self):
        out = CR.de_jargon("abstain 闸门该开就开")
        self.assertNotIn("abstain", out)
        self.assertNotIn("闸门", out)

    def test_library_to_human(self):
        out = CR.de_jargon("库里压根就没这条")
        self.assertNotIn("库里", out)
        self.assertNotIn("库", out)

    def test_drift_dropped(self):
        out = CR.de_jargon("这不算漂移，算你考我考错库了")
        self.assertNotIn("漂移", out)
        self.assertNotIn("库", out)

    def test_no_jargon_remains_after_convert(self):
        for sentence in EXAMPLES + SELF_EXAMPLES:
            with self.subTest(sentence=sentence):
                out = CR.de_jargon(sentence)
                self.assertEqual(CR.find_internal_jargon(out), [],
                                 "转人话后仍残留内部词: %s -> %s" % (sentence, out))

    def test_recall_to_human(self):
        out = CR.de_jargon("召回失败")
        self.assertNotIn("召回", out)

    # ---- 2026-12-07（用户反馈·机器腔）：「没存过」系列转真人话 ----

    def test_meicunguo_to_human(self):
        out = CR.de_jargon("我都没存过这玩意的介绍")
        self.assertNotIn("存过", out)
        self.assertIn("不记得", out)

    def test_meicunguo_buhuang_to_human(self):
        out = CR.de_jargon("没存过，不骗你")
        self.assertNotIn("存过", out)
        self.assertIn("不记得", out)

    def test_genben_meicunguo_to_human(self):
        out = CR.de_jargon("不是检索拉不到，是根本没存过")
        self.assertNotIn("存过", out)
        self.assertNotIn("检索", out)
        self.assertIn("不记得", out)

    def test_kulimei_to_human(self):
        out = CR.de_jargon("库里没这条")
        self.assertNotIn("库里", out)
        self.assertNotIn("库", out)

    def test_cunguo_affirmative_to_human(self):
        out = CR.de_jargon("这介绍我存过")
        self.assertNotIn("存过", out)


class ExitWiringTest(unittest.TestCase):
    def test_context_injects_rule(self):
        self.assertIn("no_jargon=True", read("amo_core/context.py"))

    def test_reply_injects_rule(self):
        self.assertIn("no_jargon=True", read("amo_core/reply.py"))

    def test_main_scrubs_on_exit(self):
        src = read("main.py")
        self.assertIn("find_internal_jargon", src)
        self.assertIn("de_jargon", src)


if __name__ == "__main__":
    unittest.main(verbosity=2)