# -*- coding: utf-8 -*-
"""多条气泡打字间隔回归（2026-12-06）。

用户反馈：bot 回复速度很快蹦出七八条，打字延迟根本没生效。发送路径
``main._split_multiline_reply()`` 段与段之间以前没有可靠停顿（typing_rhythm /
typing_seconds 任一路降级或返回 0 就贴脸连发）。现在每段发出前用
``text_split.typing_gap_seconds`` 兜底，默认钳在 1~3 秒。

锁两件事（沿用 test_quote_reply 的口径：发送循环依赖真实 AstrMessageEvent，
把「段间间隔」抽成纯函数在这里锁，发送循环的接线用源码扫描锁）：
1. ``typing_gap_ms`` / ``typing_gap_seconds`` 的量级与边界；
2. 多条气泡逐段发送时，段与段之间确有 ≥1 秒间隔（用发送循环同款兜底跑一遍）。
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import random
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, path))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


TS = load("amo_text_split_typing", "amo_core/text_split.py")


def read(path):
    with open(os.path.join(ROOT, path), encoding="utf-8") as handle:
        return handle.read()


class GapRangeTest(unittest.TestCase):
    def test_gap_ms_within_one_to_three_seconds(self):
        rng = random.Random(7)
        for _ in range(400):
            n = rng.randint(1, 40)
            text = "".join(rng.choice("abc一二三四五，。！？、") for _ in range(n))
            ms = TS.typing_gap_ms(text)
            self.assertGreaterEqual(ms, 1000, text)
            self.assertLessEqual(ms, 3000, text)

    def test_gap_seconds_within_one_to_three_seconds(self):
        rng = random.Random(11)
        for _ in range(400):
            n = rng.randint(1, 40)
            text = "".join(rng.choice("abc一二三四五，。！？、") for _ in range(n))
            s = TS.typing_gap_seconds(text)
            self.assertGreaterEqual(s, 1.0, text)
            self.assertLessEqual(s, 3.0, text)

    def test_short_bubble_at_least_floor(self):
        for _ in range(50):
            self.assertGreaterEqual(TS.typing_gap_seconds("嗯"), 1.0)

    def test_long_bubble_capped(self):
        long_text = "很*复*杂*的*一*长*段*话*" * 20
        for _ in range(50):
            self.assertLessEqual(TS.typing_gap_seconds(long_text), 3.0)

    def test_simulate_disabled_returns_zero(self):
        self.assertEqual(TS.typing_gap_seconds("随便一句", simulate=False), 0.0)

    def test_empty_text_still_safe(self):
        self.assertGreaterEqual(TS.typing_gap_seconds(""), 1.0)
        self.assertGreaterEqual(TS.typing_gap_ms(""), 1000)


class MultiBubbleIntervalTest(unittest.TestCase):
    """复现 main._split_multiline_reply 的「保底间隔 → sleep → 发送」顺序。"""

    PARTS = ["第一段话呀。", "第二段话呀。", "第三段话呀。", "第四段话呀。",
             "第五段话呀。", "第六段话呀。", "第七段话呀。", "第八段话呀。"]

    def _run_loop(self, parts, base_wait, simulate=True, budget=28.0):
        """与发送循环同款的间隔逻辑：每段先取一个基础等待，再被打字间隔兜底。"""
        sleeps, sends = [], []
        spent = 0.0
        for idx, seg in enumerate(parts):
            wait = float(base_wait)                      # _first_wait/typing_seconds 可能给的小值
            wait = max(wait, TS.typing_gap_seconds(seg, simulate=simulate))  # ← main.py 同款兜底
            if spent + wait > budget:
                wait = max(0.4, (budget - spent) / max(1, len(parts) - idx))
            sleeps.append(wait)                          # 对应 await asyncio.sleep(wait)
            spent += wait
            if idx < len(parts) - 1:
                sends.append(seg)                        # 对应 context.send_message
        return sleeps, sends

    def test_eight_bubbles_all_spaced(self):
        sleeps, sends = self._run_loop(self.PARTS, base_wait=0.05)
        self.assertEqual(len(sends), len(self.PARTS) - 1)   # 前 7 段自己发，末段交框架
        self.assertEqual(len(sleeps), len(self.PARTS))
        # 每一段发出前都等了 ≥1 秒：再也不会瞬间连发
        for w in sleeps:
            self.assertGreaterEqual(w, 1.0, "有气泡之间没有打字间隔: %s" % w)

    def test_intervals_respect_config_off(self):
        sleeps, _ = self._run_loop(self.PARTS, base_wait=0.05, simulate=False)
        # 关掉 typing_simulate 就不再加人工间隔（回到原来的小等待）
        self.assertTrue(all(w <= 0.05 + 1e-9 for w in sleeps))

    def test_total_stays_under_budget(self):
        sleeps, _ = self._run_loop(self.PARTS, base_wait=2.5)
        self.assertLess(sum(sleeps), 28.0)


class SendLoopWiringTest(unittest.TestCase):
    """发送循环确实接上了打字间隔（源码扫描，锁接线不锁文案）。"""

    def setUp(self):
        self.src = read("main.py")
        self.start = self.src.index("async def _split_multiline_reply")
        # 2026-12-06：窗口 9000→12000——SIiOC segment_gap 增强接进了同一循环
        # （typing_gap 兜底行原样保留），把 send_message 行推出了原窗口；
        # 只放窗口，下面所有断言（含兜底行原文）不变。
        self.body = self.src[self.start:self.start + 12000]

    def test_loop_imports_gap_helper(self):
        self.assertIn("typing_gap_seconds", self.body)

    def test_loop_applies_gap_floor(self):
        self.assertIn("wait = max(wait, float(_gap_seconds(seg", self.body)

    def test_loop_respects_typing_simulate(self):
        self.assertIn("typing_simulate", self.body)

    def test_loop_still_sleeps_between_sends(self):
        self.assertIn("await asyncio.sleep(wait)", self.body)
        self.assertIn("await self.context.send_message(umo, mc(_seg_chain))", self.body)

    def test_gap_helpers_exported(self):
        self.assertIn("typing_gap_ms", TS.__all__)
        self.assertIn("typing_gap_seconds", TS.__all__)


class GapIsRealSleepTest(unittest.TestCase):
    """兜底间隔真的是 await 出去的（用假 sleep 记录，不真等）。"""

    def test_fake_sleep_records_interval(self):
        recorded = []

        async def fake_sleep(d):
            recorded.append(d)

        async def scenario():
            for seg in self.PARTS[:4]:
                wait = max(0.05, TS.typing_gap_seconds(seg))
                await fake_sleep(wait)

        old = asyncio.sleep
        asyncio.sleep = fake_sleep
        try:
            asyncio.run(scenario())
        finally:
            asyncio.sleep = old
        self.assertEqual(len(recorded), 4)
        for d in recorded:
            self.assertGreaterEqual(d, 1.0)

    PARTS = MultiBubbleIntervalTest.PARTS


if __name__ == "__main__":
    unittest.main(verbosity=2)