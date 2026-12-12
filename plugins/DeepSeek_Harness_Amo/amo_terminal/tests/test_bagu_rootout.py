# -*- coding: utf-8 -*-
"""八股根治验收测试（2026-12-07 bagu2：用户口径「唯独八股不可接受」）。

bagu-ellipsis（2026-12-06）修的是「门没接线」：style_scan/safe_clip 没写进
reply_gate.py，import 抛 ImportError 被 try/except 吞掉，整道门静默失效。
bagu2 在此基础上查出的残留漏拦路径并全部堵上：

① 主动/后台消息（ticker→media._send_to_umo）不走 on_decorating_result，
   原来完全没有八股门 → media.py 发送前补 style_scan/safe_clip；
② 八股门在流水线中段，后面的病句闸门（LLM 重写）可能又带进八股
   → main.py 最终发送前（REPLY_GATE mark_sent 之前）加出口末检；
③ 规则缺口：总之单用 / 值得注意的是 / 一方面…另一方面 / 作为体 /
   同词排比 / 着字排比 / 客套转折腔·书面腔·客套收尾升 HARD；
④ 门失败只留 debug 日志（bagu-ellipsis 根因就是失败被吞）
   → 失败日志升 WARNING；重生成句验不干净一律不信（fail-closed）。

本测试守住：
- 用户实例「这么大庭广众的，你再说一遍我也要当没听见，……不过嘛，
  我晓得，就先不戳穿你了。」必须 hard 拦下，且 safe_clip 裁无可裁
  （门据此整条不发）；
- 正常口语（「当没听见就是了」「我倒要看看」等）不得误杀；
- 门真在跑：reply_gate 可 import、main.py/media.py 接线在位、
  失败日志是 WARNING、出口末检位于 sanitizer 之后 REPLY_GATE 之前。

    cd /data/astrbot/plugins/DeepSeek_Harness_Amo_Terminal
    python3 tests/test_bagu_rootout.py
"""

from __future__ import annotations

import os
import re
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

USER_SENTENCE = ("这么大庭广众的，你再说一遍我也要当没听见，……不过嘛，"
                 "我晓得，就先不戳穿你了。")


def _gate_decision(text):
    """复刻 main.py 八股门的判定流：脏→裁→裁无可裁且 hard→不发。"""
    r = style_scan(text)
    if r["passed"]:
        return "send"
    clip = safe_clip(text)
    if clip:
        return "clip"
    return "drop" if r["hard"] else "send_soft"


class Bagu2HardRuleTest(unittest.TestCase):
    """bagu2 新增/升级的 HARD 规则。"""

    HARD_CASES = (
        # 用户实例的每个模板片段
        "这么大庭广众的",
        "光天化日之下你也敢",
        "众目睽睽呢",
        "你再说一遍我也要当没听见",
        "不过嘛，我晓得",
        "就先不戳穿你了",
        # 枚举/总结（含「总之」单用）
        "首先这事不行，其次你也别去了",
        "首先这事不行其次你也别去了",
        "一方面他要来，另一方面我也得出门",
        "综上所述，这事儿就这么定了",
        "总而言之，别想了",
        "总之，你先吃饭吧",
        "总之呢，我也不造",
        "总之就是，我不想去了",
        # AI 腔
        "值得注意的是，他今天不对劲",
        "作为一名AI，我觉得你说得对",
        "作为一个女生，我懂",
        # 排比/对仗/工整
        "你是我的光，是我的全部，是我的一切",
        "爱你，宝贝，爱你",
        "说着，笑着，闹着",
        # 客套转折腔（bagu2 升 HARD）
        "不过嘛，你自己看着办吧",
        "话说回来，你也不早说",
        # 书面腔（bagu2 升 HARD）
        "此事颇为蹊跷",
        "堪称一绝",
        # 客套收尾（bagu2 升 HARD）
        "希望对你有帮助",
    )

    def test_hard_cases_blocked(self):
        for text in self.HARD_CASES:
            r = style_scan(text)
            self.assertFalse(r["passed"], "漏拦: %r" % text)
            self.assertTrue(r["hard"], "应为 HARD: %r → %s" % (text, r["hint"]))

    def test_user_sentence_hard_and_unclipable(self):
        r = style_scan(USER_SENTENCE)
        self.assertFalse(r["passed"])
        self.assertTrue(r["hard"], "用户实例必须命中 HARD")
        self.assertEqual(safe_clip(USER_SENTENCE), "",
                         "整句模板腔必须裁无可裁（门据此整条不发）")
        self.assertEqual(_gate_decision(USER_SENTENCE), "drop",
                         "用户实例的门的判定必须是整条不发")


class Bagu2NaturalPassTest(unittest.TestCase):
    """正常口语不得误杀——HARD 误杀会整条扣消息，比漏拦更伤。"""

    NATURAL = (
        "当没听见就是了",
        "我倒要看看",
        "行吧行吧，当没听见就是了",
        "那你再说一遍嘛，我倒要看看",
        "你再说一遍我也不信",
        "不过我晓得你忙",
        "不过这事你得给我个说法",
        "看破不说破，才是修行",
        "说实话我也不想动",
        "今天天气不错，出去走走？",
        "我想吃火锅，吃烧烤，吃寿司",
        "你听我说，真的，真的很好玩",
        "这么晚了，你睡不睡，我先睡了啊",
        "他来了，他说，他说",
        "走走停停的，挺自在",
        "哈哈哈哈哈笑死",
        "真的？！你等着",
        "钱我收了。腿没有",
        "",
        "……",
    )

    def test_natural_chat_passes(self):
        for text in self.NATURAL:
            r = style_scan(text)
            self.assertTrue(r["passed"],
                            "误杀正常口语: %r → %s" % (text, r["hint"]))
            self.assertEqual(_gate_decision(text), "send")

    def test_scan_never_raises(self):
        """style_scan 纯函数：输入再怪也不抛（宁可漏拦不误杀）。"""
        for weird in (None, 123, 3.14, [], {}, "字" * 5000,
                      "，。！？、…\n" * 200, b"bytes", "🥹🥹🥹"):
            r = style_scan(weird)
            self.assertIsInstance(r, dict)
            self.assertIn("passed", r)
            self.assertIn("hint", r)
            self.assertIn("hard", r)


class Bagu2ClipSalvageTest(unittest.TestCase):
    """裁得出干净分句时救一句，不整条扣。"""

    def test_clip_salvages_clean_clause(self):
        text = "今天天气不错。不过嘛，我晓得，就先不戳穿你了。"
        clipped = safe_clip(text)
        self.assertEqual(clipped, "今天天气不错")
        self.assertTrue(style_scan(clipped)["passed"])
        self.assertEqual(_gate_decision(text), "clip")


class Bagu2WiringTest(unittest.TestCase):
    """门真在跑：bagu-ellipsis 的根因是门静默缺失，接线必须可静态验证。"""

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(ROOT, "main.py"), encoding="utf-8") as f:
            cls.main_src = f.read()
        with open(os.path.join(ROOT, "amo_core", "media.py"),
                  encoding="utf-8") as f:
            cls.media_src = f.read()
        with open(os.path.join(ROOT, "amo_core", "reply_gate.py"),
                  encoding="utf-8") as f:
            cls.gate_src = f.read()

    def test_reply_gate_exports(self):
        self.assertIn('"style_scan"', self.gate_src)
        self.assertIn('"safe_clip"', self.gate_src)
        self.assertIn("def style_scan", self.gate_src)
        self.assertIn("def safe_clip", self.gate_src)

    def test_main_gate_inside_on_decorating_result(self):
        src = self.main_src
        start = src.index("async def on_decorating_result")
        # on_decorating_result 体内必须调用 style_scan（主门）
        gate_pos = src.index("_st8 = style_scan(text)", start)
        # 且它确实落在该函数体内（函数体结束前没有下一个同级 def/decorator）
        body_end_candidates = [
            m.start() for m in re.finditer(
                r"\n    (?:async def |def |@filter)", src[start + 10:])
        ]
        body_end = (start + 10 + body_end_candidates[0]
                    if body_end_candidates else len(src))
        self.assertLess(gate_pos, body_end,
                        "style_scan 主门不在 on_decorating_result 函数体内")

    def test_main_gate_failure_logged_as_warning(self):
        # bagu-ellipsis 根因：失败被 debug 级日志吞掉。主门与末检的异常
        # 日志必须是 WARNING（在正常日志级别下看得见）。
        self.assertIn('logger.warning("[amo] 🚨八股根治门异常', self.main_src)
        self.assertIn('logger.warning("[amo] 🚨八股出口末检异常', self.main_src)
        self.assertNotIn('logger.debug("[amo] 八股根治门失败', self.main_src)

    def test_main_regenerate_check_fail_closed(self):
        # 重生成句验不干净一律不信（fail-open 的 `_ok8 = True` 已删）。
        self.assertNotIn("_ok8 = True", self.main_src)

    def test_final_check_between_sanitizer_and_reply_gate(self):
        src = self.main_src
        san_pos = src.index("_san_last_exc")
        final_pos = src.index("八股出口末检", san_pos)
        rgate_pos = src.index("REPLY_GATE 2026-11-23", final_pos)
        self.assertLess(san_pos, final_pos)
        self.assertLess(final_pos, rgate_pos,
                        "出口末检必须在最终发送闸门之后、REPLY_GATE 之前"
                        "（否则没发出去也算 mark_sent）")
        # 末检必须有整条不发的出口
        final_block = src[final_pos:rgate_pos]
        self.assertIn("整条不发", final_block)
        self.assertIn("result.chain = []", final_block)

    def test_proactive_path_gated_in_media(self):
        # 主动消息路径（ticker→_send_to_umo）不走 on_decorating_result，
        # media._send_to_umo 发送前必须有自己的八股门。
        src = self.media_src
        send_pos = src.index("async def _send_to_umo")
        gate_pos = src.index("style_scan as _ss_pa", send_pos)
        body_end_candidates = [
            m.start() for m in re.finditer(
                r"\n    (?:async def |def )", src[send_pos + 10:])
        ]
        body_end = (send_pos + 10 + body_end_candidates[0]
                    if body_end_candidates else len(src))
        self.assertLess(gate_pos, body_end,
                        "主动消息八股门不在 _send_to_umo 函数体内")
        self.assertIn("整条不发", src[gate_pos:body_end])

    def test_proactive_prompt_has_anti_bag(self):
        with open(os.path.join(ROOT, "amo_core", "llm_service.py"),
                  encoding="utf-8") as f:
            llm_src = f.read()
        gen_pos = llm_src.index("async def gen_proactive")
        seg = llm_src[gen_pos:gen_pos + 3000]
        self.assertIn("【回复硬规则】", seg,
                      "gen_proactive 提示词必须带禁八股规则")


if __name__ == "__main__":
    unittest.main(verbosity=2)