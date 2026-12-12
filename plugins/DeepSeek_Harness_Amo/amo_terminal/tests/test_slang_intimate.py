# -*- coding: utf-8 -*-
"""网络黑话/梗库＋亲密语境笑骂回归测试（2026-12-07）。

背景（用户反馈）：bot 回复偏正式八股（「再闹就没了」），正常人（男女朋友聊
成人话题）会说「滚一边去」＋笑骂「一天天的，脑袋被黄色废料填满了」；persona
原来只有贵州话（晓得/要得）＋QQ 聊天，网络黑话/梗一个没配。

守住五件事：
1. 黑话/梗库配齐：笑骂梗、网络用语（6/yyds/绝绝子/笑死/我裂开了/绷不住了/
   退退退）、梗（awsl 这类）都在，且人格正文写了「自然带、别堆砌、别每句塞」；
2. slang_hint() 语境触发：好笑/夸/嫌弃离谱才给示范，中性句不给（不每句都梗）；
3. 不堆砌：每轮最多 1 条示范（小模型照抄示范，给多了她一句里堆三个梗）；
4. intimate_tease_hint() 命中恋人骚话/暧昧 → 笑骂/调侃/傲娇示范，且明确禁
   「再闹就没了」式正式威胁腔；中性句不触发；
5. wiring 落点：main.on_llm_request（<amo_state> 直投，task 层常年打满会被
   预算裁掉——反击授权同教训）与 reply._compose_reply 都接了；context.py 不
   留第二份（一处规则一处写）。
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


def read(path):
    with open(os.path.join(ROOT, path), encoding="utf-8") as handle:
        return handle.read()


HOST = load("amo_hostility_slang_test", "amo_core/hostility.py")
PC = load("amo_persona_core_slang_test", "amo_core/persona_core.py")


class FixedRng:
    """固定返回同一项的 rng，测试示范可预期。"""

    def __init__(self, item):
        self._item = item

    def choice(self, seq):
        return self._item


class SlangLibraryTest(unittest.TestCase):
    def test_library_has_required_items(self):
        flat = set()
        for pool in PC.SLANG_MEMES.values():
            flat.update(pool)
        for item in ("一天天的，脑袋被黄色废料填满了。", "你咋这么坏。",
                     "6", "yyds", "绝绝子", "笑死", "我裂开了", "绷不住了",
                     "退退退", "awsl"):
            self.assertIn(item, flat, "黑话/梗库缺：%s" % item)

    def test_persona_body_has_usage_rules(self):
        core = PC.IDENTITY_CORE
        self.assertIn("网络用语和梗", core)
        # 自然带、语境触发、别每句都梗、别堆砌——四条约束都得在
        for rule in ("一句最多一个", "不堆砌", "不是每句话都硬塞"):
            self.assertIn(rule, core)

    def test_build_persona_contains_slang_line(self):
        prompt = PC.build_persona(name="沈心沫", aliases=["沫沫"])
        self.assertIn("网络用语和梗", prompt)
        self.assertIn("退退退", prompt)


class SlangHintTest(unittest.TestCase):
    def test_funny_context_gets_sample(self):
        hint = PC.slang_hint("哈哈哈哈这也太好笑了", rng=FixedRng("笑死"))
        self.assertIn("【可以带个梗】", hint)
        self.assertIn("「笑死」", hint)

    def test_praise_context_gets_sample(self):
        hint = PC.slang_hint("你也太厉害了吧我的哥", rng=FixedRng("yyds"))
        self.assertIn("「yyds」", hint)

    def test_disgust_context_gets_sample(self):
        hint = PC.slang_hint("离谱，这你都下得去口", rng=FixedRng("绝绝子"))
        self.assertIn("「绝绝子」", hint)

    def test_neutral_text_gets_nothing(self):
        # 不每句都梗：中性/日常句不注入
        for text in ("今天吃了什么饭", "在吗", "明天几点开会", "早点睡"):
            self.assertEqual(PC.slang_hint(text), "", text)

    def test_no_piling_one_sample_per_turn(self):
        # 不堆砌：一次只给 1 条示范（「」只包示范那一条）
        hint = PC.slang_hint("哈哈哈哈哈", rng=FixedRng("我裂开了"))
        self.assertEqual(hint.count("「"), 1, hint)
        self.assertEqual(hint.count("」"), 1, hint)
        self.assertLess(len(hint), 160, "示范提示必须短，别占预算")

    def test_rule_text_forbids_piling(self):
        hint = PC.slang_hint("笑死我了", rng=FixedRng("6"))
        self.assertIn("最多一个", hint)
        self.assertIn("不堆砌", hint)


class IntimateTeaseTest(unittest.TestCase):
    def test_adult_topic_gets_tease_authorization(self):
        hint = HOST.intimate_tease_hint("晚上睡不着，想抱着你睡", rng=FixedRng("滚一边去。"))
        self.assertIn("「滚一边去。」", hint)
        # 笑骂/调侃/傲娇授权 + 禁八股威胁腔
        self.assertIn("笑骂", hint)
        self.assertIn("再闹就没了", hint)
        self.assertIn("威胁腔", hint)

    def test_yellow_waste_phrase_is_a_sample(self):
        hint = HOST.intimate_tease_hint(
            "你脑子里天天在想什么黄色废料呢", rng=FixedRng("一天天的，脑袋被黄色废料填满了。"))
        self.assertIn("脑袋被黄色废料填满了", hint)

    def test_flirt_gets_tsundere_sample(self):
        hint = HOST.intimate_tease_hint("有没有想我？", rng=FixedRng("哼，想得美。"))
        self.assertIn("「哼，想得美。」", hint)

    def test_neutral_text_gets_nothing(self):
        for text in ("今天上班好累啊", "你吃了吗", "晚安，早点睡", "周末去看电影吗"):
            self.assertEqual(HOST.intimate_tease_hint(text), "", text)

    def test_one_sample_per_turn_and_compact(self):
        hint = HOST.intimate_tease_hint("想亲你", rng=FixedRng("你咋这么坏。"))
        self.assertEqual(hint.count("「你咋这么坏。」"), 1, hint)
        self.assertLess(len(hint), 240, "亲密笑骂提示必须短")

    def test_stranger_dirty_joke_still_goes_through_old_path(self):
        # 外人的黄腔仍走 assess/build_hint 的「黄腔」类，亲密笑骂只管恋人
        taunt = HOST.assess("睡你吧，开房去", is_lover=False, is_group=True, directed=True)
        self.assertEqual(taunt.get("kind"), "黄腔")
        self.assertIn("黄色废料", "".join(HOST._SAMPLES["黄腔"]))


class WiringTest(unittest.TestCase):
    def _func_source(self, source, header, next_headers):
        start = source.index(header)
        end = len(source)
        for nxt in next_headers:
            pos = source.find(nxt, start + len(header))
            if pos != -1:
                end = min(end, pos)
        return source[start:end]

    def test_main_request_path_injects_both(self):
        main = read("main.py")
        body = self._func_source(main, "async def on_llm_request",
                                 ("\n    async def ", "\n    def ", "\n    @"))
        self.assertIn("intimate_tease_hint", body,
                      "on_llm_request 没接亲密笑骂——task 层会被预算裁掉，等于没配")
        self.assertIn("slang_hint", body, "on_llm_request 没接黑话/梗注入")
        self.assertIn("amo_sender_is_lover", body, "亲密笑骂必须只给恋人")

    def test_reply_path_injects_tease(self):
        reply = read("amo_core/reply.py")
        body = self._func_source(reply, "async def _compose_reply",
                                 ("\n    async def ", "\n    def ", "\n    @"))
        self.assertIn("intimate_tease_hint", body, "_compose_reply 没接亲密笑骂")

    def test_context_has_no_second_copy(self):
        ctx = read("amo_core/context.py")
        self.assertNotIn("intimate_tease_hint", ctx,
                         "动态上下文里别再放一份（task 层常年打满，一份就够）")
        self.assertNotIn("slang_hint", ctx)


if __name__ == "__main__":
    unittest.main()