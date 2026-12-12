# -*- coding: utf-8 -*-
"""季节/生态一致性单测（2026-12-07 用户反馈：冬天照片冒桃花）。

    cd /data/astrbot/plugins/DeepSeek_Harness_Amo_Terminal
    python3 -m unittest tests.test_season_consistency -v

用户指正：图像模型不吃负向词 → 主锁靠 season_clause 的正向景物词
（按季节＋weather_band 选死），negative 只 best-effort。
"""

from __future__ import annotations

import importlib.util
import os
import sys
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
MEDIA = os.path.join(ROOT, "amo_core", "media_image")


def load(alias: str, fname: str):
    spec = importlib.util.spec_from_file_location(alias, os.path.join(MEDIA, fname))
    module = importlib.util.module_from_spec(spec)
    sys.modules[alias] = module
    spec.loader.exec_module(module)
    return module


C = load("sc_consistency", "consistency.py")


class SeasonMappingTest(unittest.TestCase):
    def test_season_of_months(self):
        self.assertEqual(C.season_of(3), "春")
        self.assertEqual(C.season_of(5), "春")
        self.assertEqual(C.season_of(7), "夏")
        self.assertEqual(C.season_of(10), "秋")
        self.assertEqual(C.season_of(12), "冬")
        self.assertEqual(C.season_of(1), "冬")
        self.assertEqual(C.season_of(2), "冬")
        self.assertEqual(C.season_of(None), "")


class SeasonPositiveTest(unittest.TestCase):
    def test_winter_clause_has_evergreen_grey_green(self):
        clause = C.season_clause("贵阳", month=12, band="cold")
        # 正向词写死：贵阳冬天＝常绿/湿冷/灰绿（中英都写，模型吃正向 token）
        for word in ("winter", "evergreen vegetation", "cold damp evergreen forest",
                     "grey-green tones", "冬景", "常绿", "湿冷", "贵阳"):
            self.assertIn(word, clause, word)
        # 冬天正向词里不许出现应季不符植物（桃花/樱花/荷花/油菜花）
        for word in ("桃花", "樱花", "荷花", "油菜花"):
            self.assertNotIn(word, clause)

    def test_other_seasons_positive_words(self):
        self.assertIn("桃花", C.season_clause("贵阳", month=4))
        self.assertIn("lotus", C.season_clause("贵阳", month=7))
        self.assertIn("ginkgo", C.season_clause("贵阳", month=10))

    def test_band_tone_appended(self):
        # 分带色调短语只在带 band 时出现（冬景基础句自带「湿冷石阶」，
        # 不能用裸「湿冷」做判据）
        self.assertIn("气候湿冷偏凉", C.season_clause("贵阳", month=12, band="cold"))
        self.assertIn("湿热", C.season_clause("贵阳", month=7, band="hot"))
        self.assertNotIn("气候湿冷偏凉", C.season_clause("贵阳", month=12, band=""))

    def test_no_month_no_clause(self):
        self.assertEqual(C.season_clause("贵阳", month=None), "")


class SeasonNegativeTest(unittest.TestCase):
    def test_winter_negative_bans_spring_flowers(self):
        neg = C.season_negative(month=12)
        for word in ("桃花", "樱花", "荷花", "油菜花", "blossom", "tropical"):
            self.assertIn(word, neg)

    def test_spring_negative_does_not_ban_peach(self):
        # 春天桃花是正向词，negative 不许禁它
        self.assertNotIn("桃花", C.season_negative(month=4))

    def test_negative_is_best_effort_only(self):
        # 用户指正：模型不吃负向词——negative 可留可删，主锁在正向句；
        # 这里只守「negative 存在且当季不符项在里面」，不守它生效
        self.assertTrue(C.season_negative(month=12))


class EngineSeasonHookTest(unittest.TestCase):
    """_final_prompt 真拼装：季节正向句进提示词（stub astrbot 跑真引擎）。"""

    @classmethod
    def setUpClass(cls):
        class _Any:
            def __init__(self, n="*"):
                self.n = n

            def __call__(self, *a, **k):
                return _Any()

            def __getattr__(self, n):
                if n.startswith("__"):
                    raise AttributeError(n)
                return _Any(n)

        def mod(name):
            m = types.ModuleType(name)
            m.__getattr__ = lambda n: _Any(n)
            return m

        for nm in ("astrbot", "astrbot.api", "astrbot.api.star",
                   "astrbot.api.message_components", "astrbot.api.web",
                   "astrbot.core", "astrbot.core.utils"):
            sys.modules.setdefault(nm, mod(nm))
        pm = mod("astrbot.core.utils.astrbot_path")
        pm.get_astrbot_data_path = lambda: "/data/astrbot"
        sys.modules["astrbot.core.utils.astrbot_path"] = pm
        sys.path.insert(0, MEDIA)
        cls.ENG = load("sc_engine", "engine.py")

    def test_final_prompt_carries_season_clause(self):
        import time as _t
        ctx = types.SimpleNamespace(get_registered_star=lambda name: None)
        eng = self.ENG.AmoImageEngine(ctx, {})
        eng._companion = lambda: None
        text = eng._final_prompt("自拍一张", place="贵阳")
        month = int(eng._now_for_place("贵阳")[0].month)
        if month in (12, 1, 2):
            self.assertIn("季节一致性", text)
            self.assertIn("evergreen", text)
            self.assertNotIn("桃花", text.split("季节一致性")[0] or "")
        neg = eng._negative("自拍")
        if month in (12, 1, 2):
            self.assertIn("桃花", neg)  # best-effort 负面词也在

    def test_weather_band_reads_state(self):
        class _State:
            weather = {"temp": 4}

        class _Companion:
            state = _State()

        ctx = types.SimpleNamespace(get_registered_star=lambda name: None)
        eng = self.ENG.AmoImageEngine(ctx, {})
        eng._companion = lambda: _Companion()
        self.assertEqual(eng._weather_band(), "cold")


if __name__ == "__main__":
    unittest.main(verbosity=2)