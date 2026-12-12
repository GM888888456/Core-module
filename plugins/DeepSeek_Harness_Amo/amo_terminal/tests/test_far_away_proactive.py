# -*- coding: utf-8 -*-
"""主动消息距离门回归（2026-12-06 Agent8）。

病句「你来一趟吧，云顶山庄这沙发我给你留一半」无视金华(用户)↔贵阳(她)
直接发出：聊天回复在 _trim_reply 有 far_away_fix，主动路径（ticker→
media._send_to_umo）漏了。修法：
① text_clean.FAR_AWAY_EXACT 补「你来一趟/来我这/到我这边来」等来访邀请；
② media._send_to_umo 发出前过 far_away_fix(_far_away_now())；
③ llm_service 主动决策 prompt 异地时提示别生成当面邀请（生成侧减事后改写）。

    cd /data/astrbot/plugins/DeepSeek_Harness_Amo_Terminal
    python3 tests/test_far_away_proactive.py
"""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from text_clean import far_away_fix  # noqa: E402


def read(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
        return fh.read()


class FarAwayFixTest(unittest.TestCase):
    def test_visit_invites_fixed(self):
        """用户实测原句：「你来一趟」类邀请远距时改「等我回去」。"""
        out = far_away_fix("你来一趟吧，云顶山庄这沙发我给你留一半", True)
        self.assertIn("等我回去", out)
        self.assertNotIn("你来一趟", out)

    def test_visit_phrase_variants(self):
        for text in ("来我这坐坐", "到我这边来", "过来一趟", "到我这儿来"):
            out = far_away_fix(text, True)
            self.assertNotIn("来我这", out, text)
            self.assertIn("等我回去", out, "%s -> %s" % (text, out))

    def test_longer_phrase_not_eaten(self):
        """「来我这儿」不能被「来我这」先替换出「等我回去儿」。"""
        out = far_away_fix("来我这儿", True)
        self.assertEqual(out, "等我回去")
        self.assertNotIn("儿", out)

    def test_not_far_unchanged(self):
        for text in ("你来一趟吧", "来我这", "你过来热一下"):
            self.assertEqual(far_away_fix(text, False), text)

    def test_legacy_entries_intact(self):
        self.assertEqual(far_away_fix("你过来热一下", True), "你那边热一下")
        self.assertEqual(far_away_fix("你过来陪我", True), "视频里陪我")
        self.assertEqual(far_away_fix("你那边热一下", True), "你那边热一下")


class ProactiveWiringTest(unittest.TestCase):
    def test_send_to_umo_has_distance_gate(self):
        src = read("amo_core/media.py")
        i = src.index("async def _send_to_umo")
        block = src[i:i + 1600]
        self.assertIn("far_away_fix", block)
        self.assertIn("_far_away_now", block)

    def test_proactive_prompt_has_far_hint(self):
        src = read("amo_core/llm_service.py")
        self.assertIn("你俩异地：别发「你来一趟/来我这」这类当面邀请", src)
        self.assertIn("_far_away_now", src)


if __name__ == "__main__":
    unittest.main(verbosity=2)