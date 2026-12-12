# -*- coding: utf-8 -*-
"""世界线推进（W003）：落盘失败不能当成「今天已经推进」。

    python -m pytest tests/test_world_events.py -q
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from world import events as E  # noqa: E402


class EnsureTodayTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "world_state.json")
        self._old_path = E._PATH
        self._old_save = E.save
        E._PATH = self.path

    def tearDown(self):
        E._PATH = self._old_path
        E.save = self._old_save
        self.tmp.cleanup()

    def test_new_day_advances_and_persists(self):
        state, changed = E.ensure_today("2026-12-03")
        self.assertTrue(changed)
        self.assertEqual(state["day"], "2026-12-03")
        self.assertEqual(E.load()["day"], "2026-12-03")
        self.assertGreaterEqual(len(state["today"]), 1)

    def test_same_day_is_not_advanced_twice(self):
        E.ensure_today("2026-12-03")
        first = E.load()["today"]
        state, changed = E.ensure_today("2026-12-03")
        self.assertFalse(changed)
        self.assertEqual(state["today"], first)

    def test_failed_save_does_not_mark_the_day(self):
        E.save = lambda state: False          # 模拟磁盘写不进去
        state, changed = E.ensure_today("2026-12-04")
        self.assertFalse(changed, "存不上就不能算今天推进过")
        self.assertNotEqual(E.load()["day"], "2026-12-04")

    def test_failed_save_keeps_previous_state(self):
        E.ensure_today("2026-12-03")
        before = E.load()
        E.save = lambda state: False
        state, changed = E.ensure_today("2026-12-04")
        self.assertFalse(changed)
        self.assertEqual(state["day"], before["day"])
        self.assertEqual(state["factions"], before["factions"])


if __name__ == "__main__":
    unittest.main()
