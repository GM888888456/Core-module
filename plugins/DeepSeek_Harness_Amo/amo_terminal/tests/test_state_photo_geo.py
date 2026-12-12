# -*- coding: utf-8 -*-
"""状态-表达-照片一致性（睡觉拍照矛盾）＋ 地理距离推理的测试。

2026-12-06 用户实测两个 bug：
① 说「等我睡醒午觉再说」/「我刚睡醒」却发睡着的照片；
② 知道用户在金华、自己在贵阳，还喊「你过来热一下」。
"""

from __future__ import annotations

import importlib.util
import os
import sys
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


class _StubModule(types.ModuleType):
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


class _StubFinder:
    """只补 sys.modules 里缺的 astrbot 子模块；创建的模块记在 state 里。"""

    def __init__(self, state):
        self.state = state

    def find_module(self, fullname, path=None):
        if (fullname == "astrbot" or fullname.startswith("astrbot.")) \
                and fullname not in sys.modules:
            return self
        return None

    def load_module(self, fullname):
        if fullname in sys.modules:
            return sys.modules[fullname]
        mod = _StubModule(fullname)
        mod.__path__ = []
        sys.modules[fullname] = mod
        self.state["created"].append(fullname)
        return mod


# 桩状态：finder 与创建过的桩模块名，tearDownModule 时逐一清理，
# 避免泄漏到全量并跑里的其它测试模块（单跑过/并跑挂的污染根因）。
_STUB_STATE = {"finder": None, "created": []}


def setUpModule():
    """本测试模块装桩：finder 只在本模块测试期间生效。"""
    finder = _StubFinder(_STUB_STATE)
    sys.meta_path.insert(0, finder)
    _STUB_STATE["finder"] = finder


def tearDownModule():
    """卸桩：摘 finder、清掉本模块期间创建的桩模块，还原全局状态。"""
    finder = _STUB_STATE.get("finder")
    if finder is not None:
        try:
            sys.meta_path.remove(finder)
        except ValueError:
            pass
        _STUB_STATE["finder"] = None
    for name in _STUB_STATE.get("created") or []:
        mod = sys.modules.get(name)
        # 只清自己建的桩；真实模块（或别的测试装的）不动
        if isinstance(mod, _StubModule):
            sys.modules.pop(name, None)
    _STUB_STATE["created"] = []


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, path))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


TC = load("amo_text_clean_geo", "text_clean.py")
PG = load("amo_photo_gate", "amo_core/photo_gate.py")


class FakeDB:
    def __init__(self, kv=None):
        self.kv = dict(kv or {})

    def kv_get(self, key, default=None):
        return self.kv.get(key, default)

    def kv_set(self, key, value):
        self.kv[key] = value


# ---------------------------------------------------------------------------
# Bug ①：睡觉拍照矛盾
# ---------------------------------------------------------------------------

class ReplySleepGateTest(unittest.TestCase):
    def test_nap_talk_blocked(self):
        self.assertTrue(PG.reply_sleep_blocked("等我睡醒午觉再说"))
        self.assertTrue(PG.reply_sleep_blocked("我刚睡醒"))
        self.assertTrue(PG.reply_sleep_blocked("在午睡呢，别吵"))
        self.assertTrue(PG.reply_sleep_blocked("刚睡着就被你吵醒"))
        self.assertTrue(PG.reply_sleep_blocked("躺下了，明天再说"))

    def test_normal_talk_not_blocked(self):
        self.assertFalse(PG.reply_sleep_blocked("穿着睡衣刷手机"))
        self.assertFalse(PG.reply_sleep_blocked("在上班，晚点说"))
        self.assertFalse(PG.reply_sleep_blocked("刚下班，好累"))
        self.assertFalse(PG.reply_sleep_blocked(""))

    def test_activity_sleep_blocks_photo(self):
        why = PG.sleep_photo_blocked("", sleeping=False,
                                     activity_text="睡午觉、捂汗")
        self.assertEqual(why, "日程在睡觉")
        why2 = PG.sleep_photo_blocked("拍张照看看", sleeping=True)
        self.assertEqual(why2, "她已经睡下了")
        # 他非要拍 → 放行（原有口径不变）
        self.assertEqual(PG.sleep_photo_blocked("就拍一张嘛", sleeping=True), "")

    def test_draw_engine_gate_wired(self):
        # decide() 里的接线存在性校验（不实例化引擎，源码级）
        with open(os.path.join(ROOT, "draw_engine.py"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn("reply_sleep_blocked", src)
        self.assertIn("她说在睡/刚醒，不配照片", src)

    def test_media_share_gate_wired(self):
        with open(os.path.join(ROOT, "amo_core/media.py"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn("主动分享跳过", src)

    def test_share_skip_words_cover_nap(self):
        with open(os.path.join(ROOT, "main.py"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn('"午觉"', src)
        self.assertIn('"睡醒"', src)


# ---------------------------------------------------------------------------
# Bug ②：地理距离推理
# ---------------------------------------------------------------------------

class FarAwayFixTest(unittest.TestCase):
    def test_exact_phrases(self):
        self.assertEqual(TC.far_away_fix("你过来热一下", True), "你那边热一下")
        self.assertEqual(TC.far_away_fix("你过来帮我看看", True), "视频里帮我看看")
        self.assertEqual(TC.far_away_fix("你过来陪我", True), "视频里陪我")
        self.assertEqual(TC.far_away_fix("你过来接我", True), "你那边等我消息")

    def test_pattern_variants(self):
        self.assertEqual(TC.far_away_fix("你过来看看", True), "视频里看看")
        self.assertIn("你那边", TC.far_away_fix("你过来弄一下", True))

    def test_transfer_verbs_untouched(self):
        # 「递过来/拿过来」是把东西递过来，不是喊人过来 → 不改
        self.assertEqual(TC.far_away_fix("把杯子递过来", True), "把杯子递过来")
        self.assertEqual(TC.far_away_fix("书拿过来", True), "书拿过来")

    def test_far_false_untouched(self):
        src = "你过来热一下，快点"
        self.assertEqual(TC.far_away_fix(src, False), src)

    def test_idempotent(self):
        once = TC.far_away_fix("你过来热一下", True)
        twice = TC.far_away_fix(once, True)
        self.assertEqual(once, twice)

    def test_full_sentence_keeps_grammar(self):
        got = TC.far_away_fix("东西在我这儿，你过来热一下再端过来", True)
        self.assertIn("你那边热一下", got)
        # 「端过来」是递送动作，保留
        self.assertIn("端过来", got)


class FarAwayNowTest(unittest.TestCase):
    def test_pure_function(self):
        self.assertTrue(TC.far_away_now("金华", "贵阳"))
        self.assertFalse(TC.far_away_now("贵阳", "贵阳"))
        self.assertFalse(TC.far_away_now("", "贵阳"))   # 未知 fail-open
        self.assertFalse(TC.far_away_now("金华", ""))
        # 常驻城市兜底：his_city 空 → 用 profile 城市
        self.assertTrue(TC.far_away_now("金华", "", "贵阳"))
        self.assertFalse(TC.far_away_now("金华", "", "金华"))

    def test_mixin_reads_kv(self):
        from amo_core.misc import MiscMixin

        class FakeSelf:
            def __init__(self, kv):
                self.db = FakeDB(kv)

        # 用户金华 + 她常驻贵阳 → 异地
        s1 = FakeSelf({"he_city": "金华",
                       "schedule_profile": {"city": "贵阳"}})
        self.assertTrue(MiscMixin._far_away_now(s1))
        # 同城 → 不远
        s2 = FakeSelf({"he_city": "贵阳",
                       "schedule_profile": {"city": "贵阳"}})
        self.assertFalse(MiscMixin._far_away_now(s2))
        # 城市未知 → fail-open
        s3 = FakeSelf({})
        self.assertFalse(MiscMixin._far_away_now(s3))
        # his_city（旅行中）优先于常驻城市
        s4 = FakeSelf({"he_city": "金华", "his_city": "东莞",
                       "schedule_profile": {"city": "贵阳"}})
        self.assertTrue(MiscMixin._far_away_now(s4))

    def test_trim_reply_applies_guard(self):
        # _trim_reply 出口接线存在性（源码级）
        with open(os.path.join(ROOT, "amo_core/misc.py"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn("far_away_fix", src)
        self.assertIn("_far_away_now", src)

    def test_spatial_fact_line(self):
        line = TC.spatial_fact_line("金华", "贵阳")
        self.assertIn("金华", line)
        self.assertIn("贵阳", line)
        self.assertIn("你过来", line)      # 反例
        self.assertIn("视频里", line)      # 正例替代
        same = TC.spatial_fact_line("贵阳", "贵阳")
        self.assertIn("同城", same)
        self.assertEqual(TC.spatial_fact_line("", "贵阳"), "")

    def test_context_wired(self):
        with open(os.path.join(ROOT, "amo_core/context.py"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn("spatial_fact_line", src)
        self.assertIn("schedule_profile", src)  # role_city 兜底


if __name__ == "__main__":
    unittest.main()