# -*- coding: utf-8 -*-
"""群聊注意力层：潜水/关注/续期/回潜/最近参与。

纯逻辑，宿主机与容器都能跑：
    python -m pytest tests/test_group_attention.py -q
"""

from __future__ import annotations

import importlib.util
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def load():
    path = os.path.join(ROOT, "amo_core", "group_attention.py")
    spec = importlib.util.spec_from_file_location("amo_group_attention", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


G = load()
UMO = "aiocqhttp:GroupMessage:123456"


class Clock:
    def __init__(self, start=1000.0):
        self.now = float(start)

    def __call__(self):
        return self.now

    def tick(self, seconds):
        self.now += float(seconds)
        return self.now


def make(window=180, peek_gap=600):
    clock = Clock()
    return G.GroupAttention(window=window, peek_gap=peek_gap, clock=clock), clock


class TriggerTest(unittest.TestCase):
    def test_ambient_in_dormant_is_skipped(self):
        att, _ = make()
        row = att.observe(UMO, "今天天气挺好的", who="老王", uid="u1")
        self.assertEqual(row["state"], G.DORMANT)
        self.assertTrue(row["skip_llm"])
        self.assertFalse(row["wake"])

    def test_at_wakes_and_opens_window(self):
        att, _ = make()
        row = att.observe(UMO, "阿墨你看这个", who="老王", uid="u1", mentions_me=True)
        self.assertEqual(row["state"], G.ATTENTIVE)
        self.assertFalse(row["skip_llm"])
        self.assertEqual(row["trigger"], G.TRIGGER_AT)
        self.assertGreater(row["window_left"], 170)

    def test_name_wakes(self):
        att, _ = make()
        row = att.observe(UMO, "阿墨在吗", who="老王", uid="u1", named_me=True)
        self.assertEqual(row["trigger"], G.TRIGGER_NAME)
        self.assertEqual(row["state"], G.ATTENTIVE)

    def test_lover_message_wakes(self):
        att, _ = make()
        row = att.observe(UMO, "今天中午吃啥好呢", who="他", uid="me", is_lover=True)
        self.assertEqual(row["trigger"], G.TRIGGER_HIM)
        self.assertFalse(row["skip_llm"])

    def test_lover_at_someone_else_does_not_wake(self):
        att, _ = make()
        row = att.observe(UMO, "老王你那个文件发我", who="他", uid="me",
                          is_lover=True, targets_other=True)
        self.assertEqual(row["state"], G.DORMANT)
        self.assertTrue(row["skip_llm"])

    def test_laughter_never_wakes(self):
        att, _ = make()
        row = att.observe(UMO, "哈哈哈哈哈哈", who="老王", uid="u1", is_lover=True)
        self.assertTrue(row["skip_llm"])

    def test_spam_never_wakes(self):
        att, _ = make()
        row = att.observe(UMO, "互赞互赞，秒回", who="广告", uid="u9",
                          is_lover=True, is_spam=True)
        self.assertTrue(row["skip_llm"])


class WindowTest(unittest.TestCase):
    def test_window_extends_from_last_valid_interaction(self):
        """截图方案最容易踩的坑：不能从第一次被叫固定 3 分钟。"""
        att, clock = make(window=180)
        att.observe(UMO, "阿墨你说去重庆怎么样", who="老王", uid="u1", mentions_me=True)
        clock.tick(150)
        row = att.observe(UMO, "重庆那个火锅我也想吃了", who="老王", uid="u1")
        self.assertEqual(row["trigger"], G.TRIGGER_TOPIC)
        self.assertFalse(row["skip_llm"])
        self.assertGreaterEqual(row["window_left"], 175)
        clock.tick(150)  # 距第一次被叫已经 300 秒，但距上次有效互动 150 秒
        row = att.observe(UMO, "那家火锅店排队吗", who="小李", uid="u2")
        self.assertFalse(row["skip_llm"])

    def test_off_topic_in_window_is_skipped_and_does_not_extend(self):
        att, clock = make(window=180)
        att.observe(UMO, "阿墨你说去重庆怎么样", who="老王", uid="u1", mentions_me=True)
        clock.tick(60)
        row = att.observe(UMO, "对了昨天那场比赛真难看", who="小李", uid="u2")
        self.assertTrue(row["skip_llm"])
        self.assertLessEqual(row["window_left"], 120)

    def test_targets_other_in_window_is_skipped(self):
        att, _ = make()
        att.observe(UMO, "阿墨你看这个", who="老王", uid="u1", mentions_me=True)
        row = att.observe(UMO, "小李你帮我拿一下快递", who="老王", uid="u1",
                          targets_other=True)
        self.assertTrue(row["skip_llm"])

    def test_junk_in_window_is_skipped(self):
        att, _ = make()
        att.observe(UMO, "阿墨你看这个", who="老王", uid="u1", mentions_me=True)
        row = att.observe(UMO, "哈哈哈", who="小李", uid="u2")
        self.assertTrue(row["skip_llm"])

    def test_expires_to_dormant_after_quiet(self):
        att, clock = make(window=180)
        att.observe(UMO, "阿墨在吗", who="老王", uid="u1", mentions_me=True)
        self.assertEqual(att.state_of(UMO), G.ATTENTIVE)
        clock.tick(181)
        self.assertEqual(att.state_of(UMO), G.DORMANT)
        row = att.observe(UMO, "今天天气挺好的", who="老王", uid="u1")
        self.assertTrue(row["skip_llm"])

    def test_question_from_thread_participant_extends(self):
        att, _ = make()
        att.observe(UMO, "阿墨你觉得去哪玩好", who="老王", uid="u1", mentions_me=True)
        row = att.observe(UMO, "那门票贵不贵", who="老王", uid="u1")
        self.assertFalse(row["skip_llm"])


class JitterTest(unittest.TestCase):
    class Rng:
        def __init__(self, value):
            self.value = value

        def uniform(self, low, high):
            return high if self.value >= 1.0 else low

    def test_window_is_random_around_base(self):
        short = G.GroupAttention(window=180, window_jitter=0.5, rng=self.Rng(0.0))
        row = short.observe(UMO, "阿墨在吗", who="老王", uid="u1", mentions_me=True)
        self.assertLessEqual(row["window_left"], 92)
        long = G.GroupAttention(window=180, window_jitter=0.5, rng=self.Rng(1.0))
        row = long.observe(UMO, "阿墨在吗", who="老王", uid="u1", mentions_me=True)
        self.assertGreaterEqual(row["window_left"], 268)

    def test_fixed_when_jitter_off(self):
        att = G.GroupAttention(window=180, window_jitter=0.0)
        row = att.observe(UMO, "阿墨在吗", who="老王", uid="u1", mentions_me=True)
        self.assertEqual(row["window_left"], 180)

    def test_extension_redraws_window(self):
        att = G.GroupAttention(window=180, window_jitter=0.5, rng=self.Rng(1.0))
        att.observe(UMO, "阿墨你说去重庆怎么样", who="老王", uid="u1", mentions_me=True)
        row = att.observe(UMO, "重庆火锅我也想吃", who="老王", uid="u1")
        self.assertGreaterEqual(row["window_left"], 268)


class PeekTest(unittest.TestCase):
    def test_peek_is_rate_limited(self):
        att, clock = make(peek_gap=600)
        first = att.observe(UMO, "你们说养猫到底好不好", who="老王", uid="u1")
        self.assertTrue(first["peek"])
        self.assertFalse(first["skip_llm"])
        self.assertFalse(first["wake"])          # 探头不开关注窗口
        second = att.observe(UMO, "那养狗呢是不是更省心", who="小李", uid="u2")
        self.assertTrue(second["skip_llm"])      # 同一个库里限频
        clock.tick(601)
        again = att.observe(UMO, "有没有人知道这个怎么弄", who="小李", uid="u2")
        self.assertTrue(again["peek"])

    def test_short_ambient_does_not_peek(self):
        att, _ = make()
        row = att.observe(UMO, "收到", who="老王", uid="u1")
        self.assertTrue(row["skip_llm"])


class RecentTest(unittest.TestCase):
    def test_reply_creates_recent_for_private_recall(self):
        att, clock = make()
        att.observe(UMO, "阿墨你说去重庆怎么样", who="老王", uid="u1", mentions_me=True)
        att.note_reply(UMO, "我觉得可以，火锅值得专门跑一趟")
        lines = att.recent_lines()
        self.assertEqual(len(lines), 1)
        self.assertIn("火锅", lines[0])
        self.assertIn("你最后说", lines[0])
        self.assertEqual(att.state_of(UMO), G.ATTENTIVE)

    def test_recent_expires(self):
        att, clock = make()
        att.observe(UMO, "阿墨在吗", who="老王", uid="u1", mentions_me=True)
        att.note_reply(UMO, "在")
        clock.tick(46 * 60)
        self.assertEqual(att.recent_lines(), [])
        self.assertEqual(att.state_of(UMO), G.DORMANT)

    def test_reply_opens_window_even_after_peek(self):
        att, _ = make()
        att.observe(UMO, "你们说养猫到底好不好", who="老王", uid="u1")
        att.note_reply(UMO, "养猫挺好的，就是掉毛")
        self.assertEqual(att.state_of(UMO), G.ATTENTIVE)
        row = att.observe(UMO, "掉毛是不是很麻烦", who="小李", uid="u2")
        self.assertFalse(row["skip_llm"])

    def test_export_import_roundtrip(self):
        att, _ = make()
        att.observe(UMO, "阿墨在吗", who="老王", uid="u1", mentions_me=True)
        att.note_reply(UMO, "在")
        data = att.export_recent()
        other, _ = make()
        self.assertEqual(other.import_recent(data), 1)
        self.assertTrue(other.recent_lines())


class PromptTest(unittest.TestCase):
    def test_window_block_only_in_attentive(self):
        att, _ = make()
        self.assertEqual(att.window_block(UMO), "")
        att.observe(UMO, "阿墨你看这个", who="老王", uid="u1", mentions_me=True)
        block = att.window_block(UMO)
        self.assertIn("群聊关注", block)
        self.assertIn("老王", block)

    def test_window_block_skips_off_topic(self):
        att, _ = make()
        att.observe(UMO, "阿墨你说去重庆怎么样", who="老王", uid="u1", mentions_me=True)
        att.observe(UMO, "昨天那场比赛真难看", who="小李", uid="u2")
        block = att.window_block(UMO)
        self.assertNotIn("比赛", block)


class StatusTest(unittest.TestCase):
    def test_status_lists_rooms(self):
        att, _ = make()
        att.observe(UMO, "阿墨在吗", who="老王", uid="u1",
                    group_name="老乡群", mentions_me=True)
        row = att.status()
        self.assertEqual(row["window"], 180)
        self.assertEqual(len(row["rooms"]), 1)
        self.assertEqual(row["rooms"][0]["name"], "老乡群")
        self.assertEqual(row["rooms"][0]["state"], G.ATTENTIVE)
        self.assertGreater(row["rooms"][0]["window_left"], 170)

    def test_status_after_expiry(self):
        att, clock = make(window=180)
        att.observe(UMO, "阿墨在吗", who="老王", uid="u1", mentions_me=True)
        clock.tick(200)
        row = att.status()
        self.assertEqual(row["rooms"][0]["state"], G.DORMANT)
        self.assertEqual(row["rooms"][0]["window_left"], 0)


class KeywordTest(unittest.TestCase):
    def test_topic_hit_same_topic(self):
        self.assertTrue(G.topic_hit("重庆火锅好吃吗", "重庆的火锅排队很久"))

    def test_topic_hit_different_topic(self):
        self.assertFalse(G.topic_hit("今天中午吃什么", "今天好热啊"))

    def test_short_message_hits(self):
        self.assertTrue(G.topic_hit("火锅", "中午去吃火锅吧"))

    def test_junk(self):
        for text in ("", "哈哈哈", "？？？", "👍👍", "6"):
            self.assertTrue(G.is_junk(text), text)
        for text in ("我觉得可以", "a"):
            self.assertEqual(G.is_junk(text), text == "a", text)


if __name__ == "__main__":
    unittest.main()


class ContextLossTest(unittest.TestCase):
    """2026-12-03 实况：被唤醒却不知道在聊什么；回一句之后窗口里全判「换了话题」。"""

    def test_peek_carries_previous_lines(self):
        att, _ = make()
        att.observe(UMO, "番茄太狠了", who="缃叶", uid="u1")
        att.observe(UMO, "新平台试试", who="小王", uid="u2")
        row = att.observe(UMO, "你们推荐哪个平台？除了番茄", who="缃叶", uid="u1")
        self.assertTrue(row["peek"])
        self.assertEqual(att.window_block(UMO), "")     # 探头不开关注窗口
        block = att.context_block(UMO)
        self.assertIn("群聊刚才", block)
        self.assertIn("番茄太狠了", block)
        self.assertIn("你们推荐哪个平台", block)

    def test_peek_context_expires(self):
        att, clock = make()
        att.observe(UMO, "你们说养猫到底好不好", who="老王", uid="u1")
        self.assertTrue(att.context_block(UMO))
        clock.tick(181)
        self.assertEqual(att.context_block(UMO), "")

    def test_hard_trigger_seeds_previous_lines(self):
        att, _ = make()
        att.observe(UMO, "那家火锅店好像排队很久", who="老王", uid="u1")
        att.observe(UMO, "阿墨你说值不值得去", who="老王", uid="u1", mentions_me=True)
        block = att.window_block(UMO)
        self.assertIn("火锅店", block)

    def test_offtopic_answer_after_her_reply_is_relevant(self):
        att, _ = make()
        att.observe(UMO, "我想想你是一路用4n许的愿么", who="xvp", uid="u1")
        att.note_reply(UMO, "你在说啥")
        row = att.observe(UMO, "诶我还是更好奇，你破甲用的是插件么", who="xvp", uid="u1")
        self.assertFalse(row["skip_llm"])
        self.assertEqual(row["trigger"], G.TRIGGER_TOPIC)

    def test_short_question_reply_is_not_an_anchor(self):
        att, _ = make()
        att.observe(UMO, "你们在聊什么", who="老王", uid="u1")
        att.note_reply(UMO, "在说什么？")
        self.assertNotIn("在说什么？", att._room(UMO).get("anchors") or [])

    def test_asset_question_forms(self):
        self.assertTrue(G.is_question("你用的4N许愿是吧"))
        self.assertTrue(G.is_question("今晚一起去对吧"))
        self.assertFalse(G.is_question("我直接给它两顿板面的预算"))
