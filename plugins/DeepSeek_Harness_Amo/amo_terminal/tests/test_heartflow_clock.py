# -*- coding: utf-8 -*-
"""心流基线跟插件时钟走（H019）：容器 UTC 下「此刻」和「今天」都不能差 8 小时。

    python -m pytest tests/test_heartflow_clock.py -q
"""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from heartflow import Heartflow  # noqa: E402


class FakeDB:
    def __init__(self):
        self.kv = {}

    def kv_get(self, key, default=None):
        return self.kv.get(key, default)

    def kv_set(self, key, value):
        self.kv[key] = value
        return True


def make(clock) -> Heartflow:
    return Heartflow(FakeDB(), clock=clock)


class BaselineClockTest(unittest.TestCase):
    def test_hour_comes_from_injected_clock(self):
        river = make(lambda: datetime(2026, 12, 3, 15, 0))
        self.assertAlmostEqual(river.drift_baseline(), river.drift_baseline(15), places=6)
        self.assertNotAlmostEqual(river.drift_baseline(), river.drift_baseline(3), places=1)

    def test_same_day_shares_the_same_wobble(self):
        morning = make(lambda: datetime(2026, 12, 3, 9, 0))
        night = make(lambda: datetime(2026, 12, 3, 22, 0))
        self.assertAlmostEqual(morning.drift_baseline(15), night.drift_baseline(15), places=6)

    def test_different_days_wobble_differently(self):
        seen = set()
        for day in range(1, 15):
            river = make(lambda d=day: datetime(2026, 12, d, 15, 0))
            seen.add(round(river.drift_baseline(15), 3))
        self.assertGreater(len(seen), 1, "每天应当有自己的心情基线")

    def test_broken_clock_falls_back_instead_of_crashing(self):
        def boom():
            raise RuntimeError("没有时钟")

        river = make(boom)
        self.assertIsInstance(river.drift_baseline(), float)


if __name__ == "__main__":
    unittest.main()
