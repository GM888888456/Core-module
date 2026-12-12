# -*- coding: utf-8 -*-
"""八股根治门 style_scan / safe_clip 回归测试（2026-12-06 用户反馈：八股漏拦）。

用户实测：bot 回「这么大庭广众的，你再说一遍我也要当没听见，……不过嘛，
我晓得，就先不戳穿你了。」——标准转折模板腔，但 reply_gate.style_scan 没拦住。
根因：main.py 的八股门是 2026-12-06 新接的线，style_scan / safe_clip 却从未
写进 amo_core/reply_gate.py——import 抛 ImportError 被外层 try/except 吞掉，
整道门静默失效。本次把「公开场合否认＋不过嘛我晓得」转折模板收进 HARD、
客套转折腔收进 SOFT（2026-12-07 bagu2 起客套转折腔/书面腔已升 HARD），
本测试守住：

- 用户原句及四个模板片段必须判脏（hard=True）；
- 正常口语变体（「当没听见就是了」「我倒要看看」）不得误杀；
- safe_clip：整句模板腔裁无可裁返回 ""（门据此整条不发）；
  有干净分句时裁干净的那一句；
- 返回结构必须含 passed / hint / hard 三个键（main.py 依赖）。

    cd /data/astrbot/plugins/DeepSeek_Harness_Amo_Terminal
    python3 tests/test_style_scan.py
"""

from __future__ import annotations

import os
import sys
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def _stub_astrbot() -> None:
    if "astrbot" in sys.modules:
        return

    def _mod(name: str) -> types.ModuleType:
        return types.ModuleType(name)

    ab = _mod("astrbot")
    api = _mod("astrbot.api")
    import logging
    api.logger = logging.getLogger("amo_terminal_test")
    ev = _mod("astrbot.api.event")

    class _Any:
        def __init__(self, *a, **k):
            pass

        def __call__(self, *a, **k):
            return _Any()

    ev.AstrMessageEvent = _Any
    ev.filter = lambda *a, **k: (lambda f: f)
    ev.MessageChain = _Any
    st = _mod("astrbot.api.star")
    st.Context = _Any
    st.Star = _Any
    ab.api = api
    api.event = ev
    api.star = st
    sys.modules["astrbot"] = ab
    sys.modules["astrbot.api"] = api
    sys.modules["astrbot.api.event"] = ev
    sys.modules["astrbot.api.star"] = st


_stub_astrbot()
from amo_core.reply_gate import safe_clip, style_scan  # noqa: E402

# 用户原句（2026-12-06 群聊实测）：标准转折模板腔
USER_SENTENCE = ("这么大庭广众的，你再说一遍我也要当没听见，……不过嘛，"
                 "我晓得，就先不戳穿你了。")


class StyleScanHardTest(unittest.TestCase):
    def test_user_sentence_is_hard(self):
        r = style_scan(USER_SENTENCE)
        self.assertFalse(r["passed"])
        self.assertTrue(r["hard"], "用户原句必须命中 HARD 规则")

    def test_public_place_template(self):
        self.assertTrue(style_scan("这么大庭广众的，你再说一遍我也要当没听见")["hard"])
        self.assertTrue(style_scan("光天化日的，你也敢")["hard"])
        self.assertTrue(style_scan("众目睽睽之下你也有胆量")["hard"])

    def test_say_again_template(self):
        self.assertTrue(style_scan("你再说一遍我也要当没听见")["hard"])
        self.assertTrue(style_scan("你又说一遍，我也照样装没听见")["hard"])

    def test_but_well_i_know_template(self):
        self.assertTrue(style_scan("不过嘛，我晓得，就先不戳穿你了")["hard"])
        self.assertTrue(style_scan("不过嘛我知道你是故意的")["hard"])

    def test_not_expose_template(self):
        self.assertTrue(style_scan("就先不戳穿你了")["hard"])
        self.assertTrue(style_scan("我不戳穿你，给你留个面子")["hard"])

    def test_enumeration_and_summary(self):
        self.assertTrue(style_scan("首先这事不行，其次你也别去了")["hard"])
        self.assertTrue(style_scan("综上所述，这事儿就这么定了")["hard"])

    def test_ai_self_reference(self):
        self.assertTrue(style_scan("作为一个AI，我觉得你说得对")["hard"])


class StyleScanSoftTest(unittest.TestCase):
    def test_soft_polite_pivot(self):
        # 2026-12-07（bagu2）：用户口径「唯独八股不可接受」，客套转折腔
        # （光杆「不过嘛」）从 SOFT 升进 HARD；裁无可裁时整条不发。
        r = style_scan("不过嘛，你自己看着办吧")
        self.assertFalse(r["passed"])
        self.assertTrue(r["hard"], "客套转折腔 bagu2 起是 HARD")

    def test_soft_written_tone(self):
        # 2026-12-07（bagu2）：书面腔（颇为/极为…）升进 HARD；
        # 单字「亦」可能是人名用字，仍留 SOFT（裁无可裁按原文发，不扣整条）。
        r = style_scan("此事颇为蹊跷，亦是少见")
        self.assertFalse(r["passed"])
        self.assertTrue(r["hard"], "书面腔 bagu2 起是 HARD")
        r2 = style_scan("亦是少见")
        self.assertFalse(r2["passed"])
        self.assertFalse(r2["hard"], "单字「亦」仍是 SOFT，防人名误杀")


class StyleScanPassTest(unittest.TestCase):
    """正常口语不得误杀——HARD 规则误杀会整条扣消息，比漏拦更伤。"""

    NATURAL = (
        "行吧行吧，当没听见就是了",
        "那你再说一遍嘛，我倒要看看",
        "不过我知道你肯定是故意的",
        "不过这事你得给我个说法",
        "哈哈哈哈哈笑死",
        "真的？！你等着",
        "看破不说破，才是修行",
        "说实话我也不想动",
        "今天天气不错，出去走走？",
        "钱我收了。腿没有",
        "",
        "……",
    )

    def test_natural_chat_passes(self):
        for text in self.NATURAL:
            r = style_scan(text)
            self.assertTrue(r["passed"], "误杀正常口语: %r → %s" % (text, r["hint"]))

    def test_contract_keys(self):
        for text in (USER_SENTENCE, "你好呀", ""):
            r = style_scan(text)
            self.assertIn("passed", r)
            self.assertIn("hint", r)
            self.assertIn("hard", r)
            self.assertIsInstance(r["passed"], bool)
            self.assertIsInstance(r["hard"], bool)


class SafeClipTest(unittest.TestCase):
    def test_all_template_clips_nothing(self):
        # 整句都是模板腔 → 裁无可裁（""），main.py 据此对 hard 整条不发
        self.assertEqual(safe_clip(USER_SENTENCE), "")

    def test_clips_clean_clause(self):
        text = "今天天气不错。不过嘛，我晓得，就先不戳穿你了。"
        clipped = safe_clip(text)
        self.assertEqual(clipped, "今天天气不错")
        self.assertTrue(style_scan(clipped)["passed"])

    def test_empty_input(self):
        self.assertEqual(safe_clip(""), "")
        self.assertEqual(safe_clip(None), "")


if __name__ == "__main__":
    unittest.main(verbosity=2)