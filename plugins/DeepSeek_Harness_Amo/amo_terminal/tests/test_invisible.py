# -*- coding: utf-8 -*-
"""2026-12-02：零宽字符造成的空白气泡（群里 11:58、私聊 11:41 各有一次）。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from amo_core.text import strip_invisible, clean_reply  # noqa: E402

JUNK = "\u200d\u200c\u200b\u2060\u200b\u200d\u200b\u200c\u200d"


class StripInvisibleTest(unittest.TestCase):
    def test_only_zero_width_becomes_empty(self):
        self.assertEqual(strip_invisible(JUNK), "")
        self.assertEqual(strip_invisible(" \n" + JUNK + "  ").strip(), "")

    def test_text_kept_but_tail_cleaned(self):
        self.assertEqual(strip_invisible("在批文件呢，就这样" + JUNK), "在批文件呢，就这样")

    def test_clean_reply_drops_blank_bubble(self):
        self.assertEqual(clean_reply(JUNK), "")
        self.assertEqual(clean_reply("知道啦" + JUNK), "知道啦")


if __name__ == "__main__":
    unittest.main()
