# -*- coding: utf-8 -*-
"""省略号单独气泡的回归测试（2026-12-06 用户反馈）。

真人打字「……」「…」是单独一个气泡（打字顿一下再发），bot 以前把「……」
跟在句末（「当没听见，……」）。根因：segment_text 的「纯标点碎片挂回上一句」
规则把强断句切出来的省略号碎片粘回了前一条。修法后：

- 纯省略号段（「……」「…」）独立成一条，不再被挂回；
- 句末省略号单列：「他走了……」→「他走了」+「……」；
  「当没听见，……不过嘛」→「当没听见，」+「……」+「不过嘛」；
- 句中打顿的省略号（「我……我不知道」）保持旧行为，跟前一截粘着；
- 「真的？！」里被切出来的「！」等纯标点碎片仍挂回上一句（旧行为不变）；
- golden 基线（tests/golden_text_split.json）不受影响。

    cd /data/astrbot/plugins/DeepSeek_Harness_Amo_Terminal
    python3 tests/test_ellipsis_bubble.py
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
    if ROOT not in sys.path:  # text_clean / numutil 在插件根上
        sys.path.insert(0, ROOT)
    name = "amo_text_split_ellipsis_under_test"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


TOOLS = load()

# main.py _split_multiline_reply 的真实调用参数（私聊档/群聊档）
LIVE = dict(keep_punc=True, min_len=1, max_len=38, max_segments=6,
            mode="punct", strip_tail=True)
GROUP = dict(LIVE, max_segments=3)

USER_SENTENCE = ("这么大庭广众的，你再说一遍我也要当没听见，……不过嘛，"
                 "我晓得，就先不戳穿你了。")


class PureEllipsisTest(unittest.TestCase):
    def test_double_ellipsis_alone(self):
        self.assertEqual(TOOLS.segment_text("……", **LIVE), ["……"])

    def test_single_ellipsis_alone(self):
        self.assertEqual(TOOLS.segment_text("…", **LIVE), ["…"])

    def test_triple_ellipsis_alone(self):
        self.assertEqual(TOOLS.segment_text("………", **LIVE), ["………"])

    def test_default_params_keep_golden_behaviour(self):
        # golden 基线：纯省略号默认参数下仍是单独一条
        self.assertEqual(TOOLS.segment_text("……"), ["……"])
        self.assertEqual(TOOLS.segment_text("……", keep_punc=False), [])


class SentenceFinalEllipsisTest(unittest.TestCase):
    def test_tail_ellipsis_split_off(self):
        self.assertEqual(TOOLS.segment_text("他走了……", **LIVE),
                         ["他走了", "……"])

    def test_tail_ellipsis_after_comma_split_off(self):
        self.assertEqual(TOOLS.segment_text("好吧，……", **LIVE),
                         ["好吧", "……"])

    def test_user_sentence_ellipsis_own_bubble(self):
        """用户原句：省略号必须独立成一条，不再跟在前一句尾巴上。"""
        segs = TOOLS.segment_text(USER_SENTENCE, **GROUP)
        self.assertEqual(segs, [
            "这么大庭广众的，你再说一遍我也要当没听见",
            "……",
            "不过嘛，我晓得，就先不戳穿你了。",
        ])
        for seg in segs:
            self.assertFalse(seg.endswith("……") and seg != "……",
                             "省略号仍跟在句末: %r" % seg)

    def test_ellipsis_before_clause_split_off(self):
        segs = TOOLS.segment_text("你再说一遍我也要当没听见，……不过嘛，我晓得", **LIVE)
        self.assertIn("……", segs)
        self.assertEqual(segs[1], "……")
        self.assertFalse(segs[0].endswith("…"))

    def test_leading_ellipsis_stands_alone(self):
        self.assertEqual(TOOLS.segment_text("……你好", **LIVE),
                         ["……", "你好"])


class MidSentenceEllipsisTest(unittest.TestCase):
    """句中打顿（「我……我不知道」）不是停顿气泡，保持旧行为不拆。"""

    def test_stutter_ellipsis_stays_attached(self):
        self.assertEqual(TOOLS.segment_text("我……我不知道", **LIVE),
                         ["我……", "我不知道"])

    def test_stutter_with_followup_clause(self):
        self.assertEqual(TOOLS.segment_text("我不知道……然后呢？", **LIVE),
                         ["我不知道……", "然后呢？"])


class GlueRegressionTest(unittest.TestCase):
    def test_pure_punct_fragment_still_glued(self):
        # 「真的？！」里被切出来的「！」仍挂回上一句（旧行为不变）
        self.assertEqual(TOOLS.segment_text("真的？！", **LIVE), ["真的？！"])

    def test_plain_split_unchanged(self):
        text = "今天在公司开了一上午会，下午去机房看线缆，晚上想吃辣的。"
        segs = TOOLS.segment_text(text, **LIVE)
        self.assertEqual(len(segs), 1)
        self.assertEqual(segs[0], text)


class MaxSegmentsTest(unittest.TestCase):
    def test_ellipsis_survives_segment_cap(self):
        # 群聊上限 3 条：省略号气泡优先保留，并段优先并不含省略号的相邻对
        segs = TOOLS.segment_text("行吧。……不过嘛。我晓得。就先不戳穿你了。",
                                  **GROUP)
        self.assertLessEqual(len(segs), 3)
        self.assertIn("……", segs)

    def test_cap_still_reduces_when_all_pairs_touch_ellipsis(self):
        # 极端情况：所有相邻对都含省略号时也要能减到上限，不能死循环
        segs = TOOLS.segment_text("……好。……行。……吧。", **GROUP)
        self.assertLessEqual(len(segs), 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)