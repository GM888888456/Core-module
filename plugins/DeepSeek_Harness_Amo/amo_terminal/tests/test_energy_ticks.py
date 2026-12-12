# -*- coding: utf-8 -*-
"""精力恢复（H007/H008）：按插件时区算窗口，补成功才记今天。

容器内跑：
    python -m pytest tests/test_energy_ticks.py -q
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

from amo_core import vitals as V  # noqa: E402


class FakeDB:
    def __init__(self):
        self.kv = {}

    def kv_get(self, key, default=None):
        return self.kv.get(key, default)

    def kv_set(self, key, value):
        self.kv[key] = value
        return True


class FakeFeelings:
    def __init__(self, energy=10.0, fail=False):
        self.value = {"energy": energy}
        self.fail = fail
        self.calls = []

    def values(self):
        return dict(self.value)

    def set_physiology(self, **fields):
        if self.fail:
            raise RuntimeError("心流写不进去")
        self.value.update(fields)
        self.calls.append(fields)
        return True


class Stub(V.VitalsMixin):
    def __init__(self, energy=10.0, fail=False):
        self.db = FakeDB()
        self.feelings = FakeFeelings(energy, fail)


class EnergyDayTickTest(unittest.TestCase):
    def setUp(self):
        self.original = V._clock_now

    def tearDown(self):
        V._clock_now = self.original

    def _at(self, hour, minute=0, day=3):
        V._clock_now = lambda: datetime(2026, 12, day, hour, minute)

    def test_noon_window_tops_up_once(self):
        self._at(14, 5)
        stub = Stub(energy=10.0)
        stub._energy_day_tick()
        self.assertEqual(stub.feelings.value["energy"], 66.0)
        self.assertEqual(stub.db.kv_get("energy_noon_date"), "2026-12-03")
        stub._energy_day_tick()                      # 同一窗口再跑一次
        self.assertEqual(len(stub.feelings.calls), 1)

    def test_marker_follows_plugin_clock_not_host_clock(self):
        # 插件时钟被钉在 2026-12-03；如果还用服务器本地时间，这里会写成今天
        self._at(14, 5, day=3)
        stub = Stub(energy=10.0)
        stub._energy_day_tick()
        self.assertEqual(stub.db.kv_get("energy_noon_date"), "2026-12-03")

    def test_no_top_up_needed_still_marks(self):
        self._at(14, 5)
        stub = Stub(energy=80.0)
        stub._energy_day_tick()
        self.assertEqual(stub.feelings.calls, [])
        self.assertEqual(stub.db.kv_get("energy_noon_date"), "2026-12-03")

    def test_failure_does_not_burn_today(self):
        self._at(14, 5)
        stub = Stub(energy=10.0, fail=True)
        stub._energy_day_tick()
        self.assertIsNone(stub.db.kv_get("energy_noon_date"))   # 还能重试
        stub.feelings.fail = False
        stub._energy_day_tick()
        self.assertEqual(stub.feelings.value["energy"], 66.0)

    def test_outside_window_does_nothing(self):
        self._at(3, 0)
        stub = Stub(energy=5.0)
        stub._energy_day_tick()
        self.assertEqual(stub.feelings.calls, [])
        self.assertFalse(stub.db.kv)

    def test_evening_window(self):
        self._at(19, 0)
        stub = Stub(energy=30.0)
        stub._energy_day_tick()
        self.assertEqual(stub.feelings.value["energy"], 52.0)
        self.assertEqual(stub.db.kv_get("energy_evening_date"), "2026-12-03")


class WakeEnergyTickTest(unittest.TestCase):
    def setUp(self):
        self.original = V._clock_now

    def tearDown(self):
        V._clock_now = self.original

    def test_morning_top_up(self):
        V._clock_now = lambda: datetime(2026, 12, 3, 8, 0)
        stub = Stub(energy=20.0)
        stub._wake_energy_tick()
        self.assertEqual(stub.feelings.value["energy"], 88.0)
        self.assertEqual(stub.db.kv_get("energy_wake_date"), "2026-12-03")

    def test_night_does_nothing(self):
        V._clock_now = lambda: datetime(2026, 12, 3, 3, 0)
        stub = Stub(energy=20.0)
        stub._wake_energy_tick()
        self.assertEqual(stub.feelings.calls, [])

    def test_already_awake_is_skipped(self):
        V._clock_now = lambda: datetime(2026, 12, 3, 8, 0)
        stub = Stub(energy=90.0)
        stub._wake_energy_tick()
        self.assertEqual(stub.feelings.calls, [])
        self.assertEqual(stub.db.kv_get("energy_wake_date"), "2026-12-03")


if __name__ == "__main__":
    unittest.main()
