# -*- coding: utf-8 -*-
"""医疗事件只在发成功时记账（M001）。纯逻辑，宿主机可跑。"""

from __future__ import annotations

import importlib.util
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def load():
    spec = importlib.util.spec_from_file_location(
        "amo_medical_event_marks", os.path.join(ROOT, "event_marks.py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


M = load()


class MarkOnceTest(unittest.TestCase):
    def test_emit_failure_does_not_mark_the_day(self):
        marks = {}
        calls = []

        def boom():
            calls.append(1)
            raise RuntimeError("bus is down")

        self.assertFalse(M.mark_once(marks, "sick_day", "2026-12-02", boom))
        self.assertNotIn("sick_day", marks)      # 没发出去就不许记今天
        self.assertFalse(M.mark_once(marks, "sick_day", "2026-12-02", boom))
        self.assertEqual(len(calls), 2)          # 下一次 tick 还会继续试

    def test_success_marks_and_is_idempotent(self):
        marks = {}
        calls = []

        def ok():
            calls.append(1)

        self.assertTrue(M.mark_once(marks, "sick_day", "2026-12-02", ok))
        self.assertEqual(marks["sick_day"], "2026-12-02")
        self.assertFalse(M.mark_once(marks, "sick_day", "2026-12-02", ok))
        self.assertEqual(len(calls), 1)          # 同一天只发一次

    def test_next_day_emits_again(self):
        marks = {}
        calls = []
        M.mark_once(marks, "start_day", "2026-12-02", lambda: calls.append(1))
        self.assertFalse(M.mark_once(marks, "start_day", "2026-12-02", lambda: calls.append(1)))
        self.assertTrue(M.mark_once(marks, "start_day", "2027-01-02", lambda: calls.append(1)))
        self.assertEqual(len(calls), 2)

    def test_retry_succeeds_after_a_failure(self):
        marks = {}
        state = {"fail": True}

        def flaky():
            if state["fail"]:
                raise RuntimeError("timeout")

        self.assertFalse(M.mark_once(marks, "treated_day", "2026-12-02", flaky))
        state["fail"] = False
        self.assertTrue(M.mark_once(marks, "treated_day", "2026-12-02", flaky))
        self.assertEqual(marks["treated_day"], "2026-12-02")


if __name__ == "__main__":
    unittest.main(verbosity=2)
