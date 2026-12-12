# -*- coding: utf-8 -*-
"""医疗状态与事件（M001 / M002 / M013 / M015 / M016）。

必须在装有 astrbot 的环境里跑（容器内）：
    python -m pytest tests/test_medical_state.py -q
"""

from __future__ import annotations

import importlib.util
import json
import os
import random
import sys
import time
import unittest
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def load_main():
    path = os.path.join(ROOT, "main.py")
    spec = importlib.util.spec_from_file_location("amo_medical_main", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


M = load_main()


class FakeContext:
    def __init__(self, path):
        self._path = path

    def get_plugin_data_dir(self):
        return self._path

    def get_all_stars(self):
        return []

    def get_registered_star(self, name):
        return None


def make_plugin(tmpdir):
    plugin = M.AmoMedicalPlugin.__new__(M.AmoMedicalPlugin)
    plugin.context = FakeContext(str(tmpdir))
    plugin.config = {}
    plugin._health = M.HealthState()
    plugin._history = []
    plugin._rng = random.Random(7)
    plugin._last_roll = ""
    plugin._state = {}
    plugin._period_start = ""
    plugin._hospital_visit_id = ""
    plugin._endocrine = None
    plugin._started_at = time.time()
    return plugin


class FakeTerminal:
    def __init__(self, fail=False):
        self.events = []
        self.fail = fail

    def emit_event(self, name, payload=None):
        if self.fail:
            raise RuntimeError("总线挂了")
        self.events.append((name, payload or {}))
        return True


class StateRoundTripTest(unittest.TestCase):
    def test_event_marks_survive_restart(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            plugin = make_plugin(tmp)
            plugin._state["health_events"] = {"sick_day": "2026-12-02"}
            plugin._save()
            fresh = make_plugin(tmp)
            fresh._load()
            self.assertEqual(fresh._state.get("health_events"),
                             {"sick_day": "2026-12-02"})

    def test_saved_payload_keeps_marks(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            plugin = make_plugin(tmp)
            plugin._state["period_events"] = {"start_day": "2026-12-01"}
            plugin._save()
            with open(plugin._state_path(), encoding="utf-8") as fh:
                payload = json.load(fh)
            self.assertEqual(payload["state"]["period_events"],
                             {"start_day": "2026-12-01"})


class HealthEventTest(unittest.TestCase):
    def setUp(self):
        self.tmp = None

    def _plugin(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        return make_plugin(self.tmp.name)

    def tearDown(self):
        if self.tmp is not None:
            self.tmp.cleanup()

    def test_sick_event_is_sent_and_marked(self):
        plugin = self._plugin()
        plugin._health = M.HealthState(status="感冒", illness="cold", since=time.time())
        terminal = FakeTerminal()
        plugin._companion = lambda: terminal
        plugin._emit_health_event()
        self.assertEqual([row[0] for row in terminal.events], ["medical_sick"])
        today = datetime.now().strftime("%Y-%m-%d")
        self.assertEqual(plugin._state["health_events"]["sick_day"], today)

    def test_same_event_is_not_sent_twice_in_a_day(self):
        plugin = self._plugin()
        plugin._health = M.HealthState(status="感冒", illness="cold", since=time.time())
        terminal = FakeTerminal()
        plugin._companion = lambda: terminal
        plugin._emit_health_event()
        plugin._emit_health_event()
        self.assertEqual(len(terminal.events), 1)

    def test_failed_emit_is_retried(self):
        plugin = self._plugin()
        plugin._health = M.HealthState(status="感冒", illness="cold", since=time.time())
        broken = FakeTerminal(fail=True)
        plugin._companion = lambda: broken
        plugin._emit_health_event()
        self.assertNotIn("health_events", plugin._state)     # 失败不记今天
        good = FakeTerminal()
        plugin._companion = lambda: good
        plugin._emit_health_event()
        self.assertEqual(len(good.events), 1)

    def test_period_start_event_uses_marks(self):
        plugin = self._plugin()
        plugin.period_info = lambda: {"day": 1, "bleed_days": 5, "pain": 6}
        terminal = FakeTerminal()
        plugin._companion = lambda: terminal
        plugin._emit_period_event()
        self.assertEqual(terminal.events[0][0], "period_start")
        today = datetime.now().strftime("%Y-%m-%d")
        self.assertEqual(plugin._state["period_events"]["start_day"], today)


class AutoRollTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.plugin = make_plugin(self.tmp.name)
        self.plugin.config = {"sick_prob": 1.0}   # 一定掷中，才能走到 fall_sick

    def tearDown(self):
        self.tmp.cleanup()

    def test_roll_is_not_marked_when_it_crashes(self):
        def boom(*_args, **_kwargs):
            raise RuntimeError("掷骰子炸了")
        self.plugin.fall_sick = boom
        with self.assertRaises(RuntimeError):
            self.plugin._auto_roll()
        self.assertEqual(self.plugin._last_roll, "")          # 还能重来

    def test_roll_is_marked_after_success(self):
        self.plugin.fall_sick = lambda key="": {"ok": True, "illness": "cold"}
        self.plugin._rng = random.Random(1)
        result = self.plugin._auto_roll()
        self.assertTrue(result.get("ok"))
        self.assertEqual(self.plugin._last_roll,
                         datetime.now().strftime("%Y-%m-%d"))


class TreatChannelTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.plugin = make_plugin(self.tmp.name)
        self.plugin._health = M.HealthState(status="感冒", illness="cold",
                                            since=1000.0, until=10 ** 11)
        self.plugin.quote = lambda persist=False: {
            "ok": True, "illness": "cold", "name": "感冒", "total": 300.0,
            "reimbursed": 100.0, "self_pay": 200.0, "medicines": [],
            "mode_label": "", "exams": [], "hospital_visit_id": "",
        }
        self.worsened = []
        self.plugin.worsen = lambda: self.worsened.append(1) or {"ok": True}

    def tearDown(self):
        self.tmp.cleanup()

    def test_no_terminal_does_not_worsen_the_illness(self):
        import asyncio
        self.plugin._companion = lambda: None
        result = asyncio.run(self.plugin.treat(auto=False))
        self.assertFalse(result.get("ok"))
        self.assertEqual(self.worsened, [])          # 故障不罚病情
        self.assertEqual(self.plugin._health.illness, "cold")

    def test_insufficient_money_worsens_the_illness(self):
        import asyncio

        class PoorTerminal:
            async def charge(self, *args, **kwargs):
                return {"ok": False, "reason": "余额不足"}

        self.plugin._companion = lambda: PoorTerminal()
        result = asyncio.run(self.plugin.treat(auto=False))
        self.assertFalse(result.get("ok"))
        self.assertEqual(self.worsened, [1])


class QuoteReadOnlyTest(unittest.TestCase):
    def test_quote_signature_defaults_to_no_side_effects(self):
        import inspect
        params = inspect.signature(M.AmoMedicalPlugin.quote).parameters
        self.assertIn("persist", params)
        self.assertFalse(params["persist"].default)


class ClockTest(unittest.TestCase):
    """容器是 UTC，医疗的日期必须跟终端走（北京时间）。"""

    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.plugin = make_plugin(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_uses_terminal_clock_when_available(self):
        from datetime import datetime as _dt
        sentinel = _dt(2026, 12, 3, 1, 30)

        class Terminal:
            def _clock_now(self):
                return sentinel

        self.plugin._companion = lambda: Terminal()
        self.assertEqual(self.plugin._clock_now(), sentinel)

    def test_falls_back_when_terminal_missing(self):
        self.plugin._companion = lambda: None
        self.assertIsNotNone(self.plugin._clock_now())

    def test_daily_roll_uses_plugin_clock(self):
        from datetime import datetime as _dt
        self.plugin._clock_now = lambda: _dt(2026, 12, 3, 1, 30)   # 北京凌晨
        self.plugin.config = {"sick_prob": 1.0}
        self.plugin.fall_sick = lambda key="": {"ok": True, "illness": "cold"}
        self.plugin._auto_roll()
        self.assertEqual(self.plugin._last_roll, "2026-12-03")

    def test_no_naive_datetime_left_in_main(self):
        src = open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()
        skip = ('"""', chr(39) * 3, "#")
        code = [line for line in src.splitlines()
                if not line.strip().startswith(skip)]
        hits = sum(line.count("datetime.now()") for line in code)
        self.assertEqual(hits, 1, "只允许 _clock_now() 里的兜底那一处")


if __name__ == "__main__":
    unittest.main()
