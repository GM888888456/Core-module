# -*- coding: utf-8 -*-
"""2026-12-03：「@名字」不能被出口清洗吃掉。

实测：模型输出「发广告还@我，烦死了。」，用户收到「发广告还我，烦死了」。
根因是 text.CHAT_FORMAT_NOISE 的裸 @ 分支把「@」一起吞了，顺带让
出口的「@名字 → 真艾特」（misc._chain_from_text）永远是空转。
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from amo_core.text import strip_chat_format, clean_reply  # noqa: E402


class AtKeepTest(unittest.TestCase):
    def test_bare_at_kept(self):
        self.assertEqual(strip_chat_format("发广告还@我，烦死了。"),
                         "发广告还@我，烦死了。")

    def test_at_member_kept_for_real_mention(self):
        self.assertEqual(strip_chat_format("@老王 你看这个"), "@老王 你看这个")

    def test_copied_qq_format_still_cleaned(self):
        self.assertEqual(strip_chat_format("@老王(QQ:123456) 在吗"), "老王 在吗")
        self.assertEqual(strip_chat_format("（QQ：123456）在吗"), "在吗")

    def test_bare_qq_number_cleaned(self):
        self.assertEqual(strip_chat_format("加我 QQ:12345678"), "加我")

    def test_clean_reply_keeps_at(self):
        self.assertEqual(clean_reply("行啊@小李，你来"), "行啊@小李，你来")


if __name__ == "__main__":
    unittest.main()
