# -*- coding: utf-8 -*-
"""气泡断句不留尾随逗号/分号的回归测试（2026-12-06 Agent8）。

用户截图：bot 答历史题，气泡「中国，全称中华人民共和国；行政主体这块，」
每条以逗号/分号结尾，像句子被拦腰切断。根因：segment_text 按标点硬切
且 keep_punc 留住尾随标点。修法：strip_tail=True 模式——
「；;」升强断句点、弱切 min_keep 放宽、每条去掉尾随 ，、；;：:。

    cd /data/astrbot/plugins/DeepSeek_Harness_Amo_Terminal
    python3 tests/test_split_tail.py
"""

from __future__ import annotations

import importlib.util
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def load():
    path = os.path.join(ROOT, "amo_core", "text_split.py")
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    name = "amo_text_split_tail_under_test"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


TOOLS = load()

# 气泡发送时的真实调用参数（main.py _split_multiline_reply 私聊档）
LIVE = dict(keep_punc=True, min_len=1, max_len=38, max_segments=6,
            mode="punct", strip_tail=True)

TAIL_CHARS = "，,、；;：:"


class StripTailTest(unittest.TestCase):
    def test_screenshot_history_answer(self):
        """用户截图原句：切完每条气泡都不得以 ，、；;：: 结尾。"""
        text = ("中国，全称中华人民共和国；行政主体这块，主要讲武昌起义打响，"
                "各省响应，推翻了清朝统治，近代史一般就这么讲。")
        segs = TOOLS.segment_text(text, **LIVE)
        self.assertTrue(segs)
        for seg in segs:
            self.assertFalse(seg.endswith(tuple(TAIL_CHARS)),
                             "气泡仍以书面标点结尾: %r" % seg)
            self.assertTrue(seg.strip(), "出现空气泡")

    def test_semicolon_splits_and_drops(self):
        segs = TOOLS.segment_text("说法一成立；说法二也成立", **LIVE)
        self.assertEqual(segs, ["说法一成立", "说法二也成立"])

    def test_long_clause_splits_naturally(self):
        """长句按逗号兜底切：宁可几条完整小句，不拖一条带逗号的中段。"""
        text = "行政主体这块，主要讲武昌起义打响，各省响应，推翻了清朝统治，" * 2
        segs = TOOLS.segment_text(text, **LIVE)
        for seg in segs:
            self.assertFalse(seg.endswith(tuple(TAIL_CHARS)), seg)

    def test_sentence_end_punct_kept(self):
        segs = TOOLS.segment_text("好吧？真的！那算了……", **LIVE)
        joined = "".join(segs)
        self.assertTrue(any(s.endswith(("？", "！", "…")) for s in segs),
                        "句末语气标点被误删: %r" % segs)
        self.assertNotIn("？", joined.replace("好吧？", ""))

    def test_wave_kept(self):
        segs = TOOLS.segment_text("好吧～今天不想动～", **LIVE)
        self.assertTrue(any(s.endswith("～") for s in segs), segs)

    def test_repeated_tails_stripped(self):
        self.assertEqual(TOOLS.strip_tail_weak("好吧，，、"), "好吧")
        self.assertEqual(TOOLS.strip_tail_weak("好，。"), "好，。")  # 句号不是尾随弱标点
        self.assertEqual(TOOLS.strip_tail_weak(""), "")

    def test_pure_punct_dropped(self):
        segs = TOOLS.segment_text("，，、；；", **LIVE)
        self.assertEqual(segs, [])

    def test_default_behavior_unchanged(self):
        """不传 strip_tail 时旧行为逐字不变（golden 基线靠这个）。"""
        text = "今天在公司开了一上午会，下午去贵安机房看线缆，回来路上买了杯冰水。"
        old = TOOLS.segment_text(text, min_len=2, max_len=12)
        self.assertEqual(old[0], "今天在公司开了一上午会，")  # 尾随逗号仍在
        new = TOOLS.segment_text(text, min_len=2, max_len=12, strip_tail=True)
        self.assertFalse(new[0].endswith(tuple(TAIL_CHARS)))

    def test_no_text_invented(self):
        text = "他说明天下午三点在观山湖公园门口等我，别迟到；带上伞。"
        joined = "".join(TOOLS.segment_text(text, **LIVE)).replace("\u200b", "")
        for ch in set(joined):
            self.assertIn(ch, text, "切出来出现了原文没有的字符：%r" % ch)

    def test_exported(self):
        self.assertIn("strip_tail_weak", TOOLS.__all__)
        self.assertTrue(callable(TOOLS.strip_tail_weak))


if __name__ == "__main__":
    unittest.main(verbosity=2)