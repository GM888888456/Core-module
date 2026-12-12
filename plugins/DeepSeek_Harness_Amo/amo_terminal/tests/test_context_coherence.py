# -*- coding: utf-8 -*-
"""上下文连贯 / 短句自然接 回归（2026-12-07 用户反馈，私聊 07:01 实例）。

病象（live DB 原话）：
    06:58:58 用户「昨晚上睡得早嘛」 / 06:59:07「大早上不给我看看腿？」
    06:59:18 bot「难得哟，那你昨晚睡得还可以嘛」  ← 「难得哟」接不上话头
    06:59:40 用户「好嘛，」
    06:59:49 bot「这才像话嘛，那我再睡回笼觉了，晚安哪门子早上哦」  ← 接歪＋大白天说晚安
    07:00:08 用户「嗯呢」
    07:00:17 bot「嗯呢是啥意思，你就嗯一下，话都不多说是吧」  ← 质问＋抱怨话少

守住四件事：
1. 上下文连贯：注入最前头有「他这轮原话」锚（_grounding_line），复述用户原话
   ＋命令「只接这句、别从下面状态墙里另挑话题」；core_rules 有【跟着他走】
   （问啥答啥别跳题、接住话头别接歪、时间按【时间】早上别道晚安）。
2. 短句自然接：「好嘛，」「嗯呢」「哦」「行」这类短回话，锚点＋规则都要求
   「顺着语气应一句」。
3. 不抱怨：规则和锚点都明写「别追问『啥意思』、别抱怨他话少」——短句≠没话说。
4. 常驻规则预算不回涨：core_text 仍 ≤640 字 / ≤520 汉字。
"""

from __future__ import annotations

import importlib.util
import os
import sys
import types
import unittest


HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def _stub_astrbot():
    """桩 astrbot：只补 sys.modules 里缺的子模块（同 test_action_consent）。"""

    class StubModule(types.ModuleType):
        def __getattr__(self, name):
            if name.startswith("__"):
                raise AttributeError(name)
            if name == "logger":
                import logging
                obj = logging.getLogger("amo_stub")
            else:
                obj = type(name, (), {})
            setattr(self, name, obj)
            return obj

    class Finder:
        def find_module(self, fullname, path=None):
            if fullname == "astrbot" or fullname.startswith("astrbot."):
                if fullname not in sys.modules:
                    return self
            return None

        def load_module(self, fullname):
            if fullname in sys.modules:
                return sys.modules[fullname]
            mod = StubModule(fullname)
            mod.__path__ = []
            sys.modules[fullname] = mod
            return mod

    sys.meta_path.insert(0, Finder())


_stub_astrbot()

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from amo_core import context as CTX  # noqa: E402
from amo_core import misc as MISC  # noqa: E402


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, path))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


CR = load("amo_core_rules_under_test_coherence", "amo_core/core_rules.py")


class FakeEvent:
    def __init__(self, message_str):
        self.message_str = message_str


class FakeDB:
    """recent_messages 返回她刚说过的一句（锚点要把它带出来）。"""

    def __init__(self, bot_said="你再赖一会儿觉去"):
        self._bot_said = bot_said

    def recent_messages(self, umo, limit=10):
        return [{"role": "bot", "content": self._bot_said}]


def _grounding(message_str):
    obj = object.__new__(CTX.ContextMixin)
    return obj._grounding_line(FakeEvent(message_str))


def _anchor(text, bot_said="你再赖一会儿觉去"):
    obj = object.__new__(MISC.MiscMixin)
    obj.SHORT_REPLY_WORDS = ("好", "嗯", "哦", "行", "好吧", "行吧", "可以",
                             "好的", "嗯嗯", "噢", "额", "啊", "是", "对")
    obj.db = FakeDB(bot_said)
    return obj._private_answer_anchor("aiocqhttp:FriendMessage:1", text)


# ---------------------------------------------------------------------------
# ① 上下文连贯：注入最前头钉住「他这轮的原话」
# ---------------------------------------------------------------------------

class GroundingLineTest(unittest.TestCase):
    def test_restates_user_raw_words(self):
        line = _grounding("昨晚上睡得早嘛")
        self.assertIn("昨晚上睡得早嘛", line)
        self.assertIn("【先接这句】", line)

    def test_orders_answer_this_line_not_state_wall(self):
        line = _grounding("大早上不给我看看腿？")
        # 只接这句、接住话头
        self.assertIn("就答这句", line)
        self.assertIn("接住他的话头", line)
        # 下面的状态是参考、不是话题，别另挑话头（精简注入的核心：别让状态墙带跑）
        self.assertIn("不是话题", line)
        self.assertIn("别从里面另挑话头", line)

    def test_empty_message_no_line(self):
        self.assertEqual(_grounding(""), "")
        self.assertEqual(_grounding("   "), "")

    def test_long_message_truncated(self):
        line = _grounding("字" * 80)
        self.assertIn("…", line)
        self.assertLess(len(line), 120)

    def test_newlines_flattened(self):
        line = _grounding("好嘛，\n嗯呢")
        self.assertNotIn("\n", line.split("【先接这句】")[1].split("」")[0])


class GroundingWiringTest(unittest.TestCase):
    """_dynamic_context 真的把锚点拼进 parts、且只放私聊。"""

    def setUp(self):
        with open(os.path.join(ROOT, "amo_core", "context.py"), encoding="utf-8") as h:
            self.src = h.read()

    def test_grounding_is_first_part_private_only(self):
        self.assertIn("_grounding = \"\" if is_group else self._grounding_line(event)",
                      self.src)
        # 锚点排在 parts 最前（世界状态之前）——模型先看到「他刚说了啥」
        self.assertIn("*([_grounding] if _grounding else []),\n            *([_world_state]",
                      self.src)


# ---------------------------------------------------------------------------
# ② core_rules【跟着他走】：别跳题 / 接住话头 / 短句顺着应 / 时间认知
# ---------------------------------------------------------------------------

class FollowRuleTest(unittest.TestCase):
    def setUp(self):
        self.rule = CR.rule("follow")

    def test_rule_exists_and_is_injected(self):
        self.assertTrue(self.rule)
        self.assertIn("【跟着他走】", self.rule)
        # 常驻注入（私聊每轮都带）
        self.assertIn("【跟着他走】", "\n".join(CR.core_parts()))

    def test_answer_what_asked_no_topic_jump(self):
        self.assertIn("他问啥答啥", self.rule)
        self.assertIn("别跳题", self.rule)

    def test_catch_the_thread_not_warp_it(self):
        # 「好嘛，」是撒娇答应 → 顺着接，别「这才像话嘛」接歪
        self.assertIn("接住话头", self.rule)
        self.assertIn("别接歪", self.rule)

    def test_short_reply_natural_no_complaint(self):
        # 短句≠没话说：顺着应一句，别追问、别抱怨话少
        self.assertIn("回得短", self.rule)
        self.assertIn("顺着应", self.rule)
        self.assertIn("别追问", self.rule)
        self.assertIn("别抱怨话少", self.rule)

    def test_time_awareness_no_goodnight_in_morning(self):
        # 「晚安哪门子早上哦」→ 时间跟着【时间】，早上别道晚安
        self.assertIn("时间按【时间】", self.rule)
        self.assertIn("早上别道晚安", self.rule)


# ---------------------------------------------------------------------------
# ③ 短句锚点：顺着语气应一句、别追问、别抱怨话少
# ---------------------------------------------------------------------------

class ShortReplyAnchorTest(unittest.TestCase):
    SHORTS = ("好嘛，", "嗯呢", "哦", "行", "好吧", "嗯嗯")

    def test_short_replies_trigger_anchor(self):
        for text in self.SHORTS:
            got = _anchor(text)
            self.assertTrue(got, "短回话没出锚点: %r" % text)

    def test_anchor_carries_her_last_line(self):
        got = _anchor("好嘛，", bot_said="你再赖一会儿觉去")
        self.assertIn("你再赖一会儿觉去", got)
        self.assertIn("好嘛，", got)

    def test_anchor_says_dont_switch_topic(self):
        got = _anchor("嗯呢")
        self.assertIn("别换成别的话题", got)

    def test_anchor_no_interrogate_no_complain(self):
        # ② 的直接病灶：「嗯呢是啥意思…话都不多说是吧」
        got = _anchor("嗯呢")
        self.assertIn("顺着他的语气应一句", got)
        self.assertIn("别追问", got)
        self.assertIn("别抱怨他话少", got)

    def test_long_message_no_anchor(self):
        # 超过短回话范围、又不是短词开头 → 不出锚点（避免每轮都塞）
        self.assertEqual(_anchor("我今天上班累死了，晚上不想动"), "")


# ---------------------------------------------------------------------------
# ④ 预算不回涨
# ---------------------------------------------------------------------------

class BudgetTest(unittest.TestCase):
    def test_core_text_within_budget(self):
        text = CR.core_text()
        han = len([c for c in text if "\u4e00" <= c <= "\u9fff"])
        self.assertLessEqual(len(text), 640, text)
        self.assertLessEqual(han, 520, text)

    def test_follow_appears_once(self):
        self.assertEqual(CR.core_text().count("【跟着他走】"), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)