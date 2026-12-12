# -*- coding: utf-8 -*-
"""2026-12-03：出口称呼清洗把「别学我老公说话」改成了「别学我你说话」。

场景：群里 小叽 学她对象说话，她回「啊什么啊，别学我老公说话」，
出口 scrub_intimate 把「老公」换成「你」，成了「别学我你说话」。
这一层的本意只是不让她叫**当前说话的人**老公，偏正结构的「我老公」不能动。
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from amo_core.boundary import asks_intimate, mentions_intimate, scrub_intimate  # noqa: E402


class ScrubIntimatePossessiveTest(unittest.TestCase):
    def test_self_possessive_is_kept(self):
        for s in (
            "啊什么啊，别学我老公说话",
            "我老公今天加班",
            "我家的老公呢",
            "俺老公做的饭",
            "咱老公呢",
        ):
            self.assertEqual(scrub_intimate(s), (s, []), s)

    def test_other_possessive_is_kept(self):
        for s in ("你老公呢", "您老公也在吗", "她老公今天来不来", "他老公也在吗"):
            self.assertEqual(scrub_intimate(s), (s, []), s)

    def test_mixed_sentence_only_scrubs_vocative(self):
        self.assertEqual(
            scrub_intimate("老公，别学我老公说话"),
            ("你，别学我老公说话", ["老公"]),
        )


class ScrubIntimateVocativeTest(unittest.TestCase):
    def test_calling_the_speaker_is_still_scrubbed(self):
        self.assertEqual(scrub_intimate("老公在吗"), ("你在吗", ["老公"]))
        self.assertEqual(scrub_intimate("你好啊老公"), ("你好啊你", ["老公"]))
        self.assertEqual(scrub_intimate("老婆，过来"), ("你，过来", ["老婆"]))

    def test_ask_verb_object_does_not_leave_broken_grammar(self):
        # 「叫我老公」里的「我」是宾语，不是「我老公」；删词而不是塞「你」
        self.assertEqual(scrub_intimate("叫我老公"), ("叫我", ["老公"]))
        self.assertEqual(scrub_intimate("喊我老婆"), ("喊我", ["老婆"]))


class AskIntimateUnchangedTest(unittest.TestCase):
    def test_ask_detection_still_works(self):
        self.assertTrue(asks_intimate("喊我一声老公"))
        self.assertTrue(asks_intimate("叫我一句亲爱的"))
        self.assertFalse(asks_intimate("别学我老公说话"))

    def test_mentions_still_reports_word(self):
        self.assertTrue(mentions_intimate("别学我老公说话"))


if __name__ == "__main__":
    unittest.main()
