# -*- coding: utf-8 -*-
"""打字延迟（SIiOC 抄件）回归（2026-12-06）。

抄自 SIiOC humanizer_core/typing.py 的逐字/延迟模型分两条线：

1. **首条**：compute_delay（阅读+犹豫+按字打字+对数正态+时段+长尾）→
   settle_delay（目标总延迟 − 已自然耗时）→ first_wait（扣预算 cap）。
   这条早已抄进 amo_core/typing_rhythm.py 并接在 main.py 首条上。
2. **段间**：segment_gap 的「边想边打」长尾（20% 概率 4~8 秒）——本轮
   补抄 apply_rhythm_delay 并把 main.py 里原本导入未用的 _seg_gap 接上，
   接在 typing_gap_seconds（agent007 的 1~3 秒气泡级兜底）**之前**：
   先 max 抬高、再被 typing_gap 兜底 max——typing_gap 保底不丢，只增不减。

口径与 test_typing_gap.py 一致：纯函数直接跑；发送循环接线用源码扫描锁。
"""

from __future__ import annotations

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


TR = load("amo_typing_rhythm_sioc", "amo_core/typing_rhythm.py")
TS = load("amo_text_split_typing_sioc", "amo_core/text_split.py")


def read(path):
    with open(os.path.join(ROOT, path), encoding="utf-8") as handle:
        return handle.read()


class ComputeDelayTest(unittest.TestCase):
    def test_bounds_and_zero_floor(self):
        rng = random.Random(3)
        for _ in range(300):
            d = TR.compute_delay("随便一句回复。", inbound_len=rng.randint(0, 200),
                                 hour=rng.randint(0, 23), rng=rng)
            self.assertGreaterEqual(d, 0.0)
            self.assertLessEqual(d, TR.TOTAL_DELAY_CAP)

    def test_longer_reply_takes_longer_on_average(self):
        """逐字模型的核心：打字耗时与回复字数成正比。"""
        short, long = [], []
        for seed in range(60):
            rng = random.Random(seed)
            short.append(TR.compute_delay("嗯。", inbound_len=5, rng=rng))
            rng2 = random.Random(seed)
            long.append(TR.compute_delay("很" * 80, inbound_len=5, rng=rng2))
        self.assertGreater(sum(long) / len(long), sum(short) / len(short))

    def test_night_slowdown(self):
        self.assertGreater(TR.time_factor(3), TR.time_factor(14))
        self.assertGreater(TR.time_factor(23), TR.time_factor(14))
        self.assertEqual(TR.time_factor(None), TR.DAY_FACTOR)


class SettleAndFirstWaitTest(unittest.TestCase):
    def test_settle_subtracts_elapsed(self):
        self.assertAlmostEqual(TR.settle_delay(10.0, 4.0), 6.0)
        self.assertEqual(TR.settle_delay(5.0, 99.0), 0.0)   # 链路已够慢→不补
        self.assertEqual(TR.settle_delay(float("nan"), 0.0), 0.0)

    def test_first_wait_respects_cap_and_elapsed(self):
        w = TR.first_wait("很长的回复" * 10, "对方消息" * 20, hour=3, elapsed=999.0)
        self.assertEqual(w, 0.0)
        w2 = TR.first_wait("x" * 50, cap=0.5)
        self.assertLessEqual(w2, 0.5)
        self.assertGreaterEqual(w2, 0.0)


class SegmentGapTest(unittest.TestCase):
    def test_first_segment_no_gap(self):
        self.assertEqual(TR.segment_gap(0), 0.0)
        self.assertEqual(TR.segment_gap(-1), 0.0)

    def test_gap_within_two_windows(self):
        rng = random.Random(17)
        for _ in range(500):
            g = TR.segment_gap(1, rng=rng)
            ok = (0.5 <= g <= 3.0) or (4.0 <= g <= 8.0)
            self.assertTrue(ok, g)

    def test_long_tail_exists(self):
        """「边想边打」长尾（SIiOC 比 typing_gap 1~3s 硬钳多出来的部分）。"""
        rng = random.Random(23)
        longs = [TR.segment_gap(1, rng=rng) for _ in range(500)]
        self.assertTrue(any(g > 3.0 for g in longs), "500 次采样没出现长尾")

    def test_prob_extremes(self):
        rng = random.Random(29)
        for _ in range(100):
            self.assertLess(TR.segment_gap(1, rng=rng, long_prob=0.0), 3.0 + 1e-9)
            g = TR.segment_gap(1, rng=rng, long_prob=1.0)
            self.assertGreaterEqual(g, 4.0)
            self.assertLessEqual(g, 8.0)

    def test_swapped_window_normalized(self):
        rng = random.Random(31)
        for _ in range(100):
            g = TR.segment_gap(1, rng=rng, gap_range=(3.0, 1.0), long_prob=0.0)
            self.assertGreaterEqual(g, 1.0)
            self.assertLessEqual(g, 3.0)


class ApplyRhythmDelayTest(unittest.TestCase):
    """本轮补抄的 SIiOC v3.5.0 节奏引擎（hot/cold 融合）。"""

    def test_hot_overrides_and_ignores_delay_min(self):
        rng = random.Random(37)
        for _ in range(200):
            r = TR.apply_rhythm_delay(30.0, "hot", n_chars=20, delay_min=50.0,
                                      delay_max=0.0, rng=rng)
            # hot_window(1.5,4.0) + 20 * 0.06 = [2.7, 5.2]，忽略 delay_min=50
            self.assertGreaterEqual(r, 1.5 + 20 * TR.RHYTHM_HOT_TYPE_SPEED - 1e-9)
            self.assertLessEqual(r, 4.0 + 20 * TR.RHYTHM_HOT_TYPE_SPEED + 1e-9)

    def test_hot_respects_delay_max(self):
        rng = random.Random(41)
        for _ in range(100):
            r = TR.apply_rhythm_delay(30.0, "hot", n_chars=50, delay_max=2.0, rng=rng)
            self.assertLessEqual(r, 2.0 + 1e-9)

    def test_cold_adds_and_respects_delay_max(self):
        rng = random.Random(43)
        for _ in range(200):
            r = TR.apply_rhythm_delay(5.0, "cold", cold_window=(10.0, 25.0), rng=rng)
            self.assertGreaterEqual(r, 15.0 - 1e-9)
            self.assertLessEqual(r, 30.0 + 1e-9)
            r2 = TR.apply_rhythm_delay(5.0, "cold", delay_max=12.0, rng=rng)
            self.assertLessEqual(r2, 12.0 + 1e-9)

    def test_warm_and_invalid_window_passthrough(self):
        self.assertEqual(TR.apply_rhythm_delay(7.5, "warm"), 7.5)
        self.assertEqual(TR.apply_rhythm_delay(7.5, "hot", hot_window=(0.0, 4.0)), 7.5)
        self.assertEqual(TR.apply_rhythm_delay(7.5, "cold", cold_window=(5.0, -1.0)), 7.5)

    def test_total_cap_clamps(self):
        rng = random.Random(47)
        r = TR.apply_rhythm_delay(5.0, "cold", total_cap=3.0, rng=rng)
        self.assertLessEqual(r, 3.0)
        self.assertGreaterEqual(r, 0.0)


class CoexistenceWithTypingGapTest(unittest.TestCase):
    """与 agent007 的 typing_gap（气泡级 1~3s）并存：只抬高、不弄丢。"""

    PARTS = ["第一段话呀。", "嗯。", "第三段话稍微长一点呀。", "好。"]

    def _run_loop(self, parts, base_wait=0.9, budget=28.0, rng=None):
        """与 main.py 发送循环同款顺序：segment_gap 抬高 → typing_gap 兜底。"""
        rng = rng or random.Random(53)
        waits = []
        spent = 0.0
        for idx, seg in enumerate(parts):
            wait = float(base_wait)
            if idx > 0:                                   # ← main.py: _seg_gap 增强
                wait = max(wait, TR.segment_gap(idx, rng=rng))
            wait = max(wait, TS.typing_gap_seconds(seg, simulate=True))  # ← 兜底在后
            if spent + wait > budget:
                wait = max(0.4, (budget - spent) / max(1, len(parts) - idx))
            waits.append(wait)
            spent += wait
        return waits

    def test_typing_gap_floor_never_lost(self):
        for i in range(50):
            waits = self._run_loop(self.PARTS, rng=random.Random(1000 + i))
            for w in waits:
                self.assertGreaterEqual(w, 1.0, "typing_gap 保底被冲掉了: %s" % w)

    def test_segment_gap_only_raises(self):
        """增强只可能把间隔抬高（≥ 原 base），不可能压低。"""
        rng = random.Random(2024)
        for _ in range(50):
            waits = self._run_loop(self.PARTS, base_wait=0.9, rng=rng)
            # typing_gap 兜底本身 ≥1s，故所有段 ≥1s；且段间模型原值 0.9 不会被跌破
            self.assertTrue(all(w >= 0.9 for w in waits))

    def test_long_tail_can_exceed_three_seconds(self):
        """长尾生效时间隔可以超过 typing_gap 的 3s 上限（增强点）。

        注意 rng 跨轮共享：每轮重新 seed 会让每轮采样完全相同（固定种子
        序列可能整段避开 long_prob 分支），锁不住长尾的真实发生率。
        """
        rng = random.Random(101)
        found = False
        for _ in range(80):
            waits = self._run_loop(self.PARTS, rng=rng)
            if any(w > 3.0 for w in waits[1:]):
                found = True
                break
        self.assertTrue(found, "80 轮里 segment_gap 长尾从未超过 3 秒")

    def test_simulate_off_keeps_base(self):
        """typing_simulate 关：segment_gap 与 typing_gap 都不加（main.py 同款门）。"""
        rng = random.Random(59)
        waits = []
        for idx, seg in enumerate(self.PARTS):
            wait = 0.9
            if idx > 0 and False:            # _typing_on=False → 不加
                wait = max(wait, TR.segment_gap(idx, rng=rng))
            wait = max(wait, TS.typing_gap_seconds(seg, simulate=False))
            waits.append(wait)
        self.assertTrue(all(w <= 0.9 + 1e-9 for w in waits))


class SendLoopWiringTest(unittest.TestCase):
    """发送循环接线（源码扫描，锁接线不锁文案）。"""

    def setUp(self):
        self.src = read("main.py")
        self.start = self.src.index("async def _split_multiline_reply")
        self.body = self.src[self.start:self.start + 12000]

    def test_seg_gap_imported_and_used(self):
        self.assertIn("_seg_gap", self.body)
        self.assertIn("wait = max(wait, float(_seg_gap(idx)))", self.body)

    def test_seg_gap_before_typing_gap_floor(self):
        """顺序锁：segment_gap 抬高在前，typing_gap 兜底在后（兜底永不丢）。"""
        self.assertLess(self.body.index("_seg_gap(idx)"),
                        self.body.index("wait = max(wait, float(_gap_seconds(seg"))

    def test_typing_gap_floor_untouched(self):
        self.assertIn("wait = max(wait, float(_gap_seconds(seg", self.body)
        self.assertIn("typing_gap_seconds", self.body)

    def test_seg_gap_respects_typing_simulate(self):
        self.assertIn("if _seg_gap is not None and _typing_on and idx > 0:", self.body)

    def test_first_wait_still_wired(self):
        self.assertIn("_first_wait(seg, inbound, hour, elapsed, cap=budget)", self.body)

    def test_gap_helpers_still_exported(self):
        self.assertIn("typing_gap_ms", TS.__all__)
        self.assertIn("typing_gap_seconds", TS.__all__)
        self.assertIn("apply_rhythm_delay", TR.__all__)


if __name__ == "__main__":
    unittest.main(verbosity=2)