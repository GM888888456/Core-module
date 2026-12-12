# -*- coding: utf-8 -*-
"""驱动层：同一次「他没回」只扣一次（H006）。

纯逻辑，宿主机与容器都能跑：
    python -m pytest tests/test_drives_ignored.py -q
"""

from __future__ import annotations

import importlib.util
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def load():
    path = os.path.join(ROOT, "world", "drives.py")
    spec = importlib.util.spec_from_file_location("amo_drives", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


D = load()


class IgnoredTest(unittest.TestCase):
    def test_short_silence_is_not_ignored(self):
        now = 100000.0
        self.assertFalse(D.should_charge_ignored(now - 600, 0, now))

    def test_long_silence_is_charged_once(self):
        now = 100000.0
        last_his = now - 2 * 3600
        self.assertTrue(D.should_charge_ignored(last_his, 0, now))
        # 同一段沉默，下一次心跳（30 秒后）不再扣
        self.assertFalse(D.should_charge_ignored(last_his, last_his, now + 30))

    def test_new_silence_after_his_message_is_charged_again(self):
        now = 200000.0
        old_his = now - 3 * 3600
        new_his = now - 2 * 3600
        # 他上次说话的时间变了 = 这是一段新的沉默，可以再扣一次
        self.assertTrue(D.should_charge_ignored(new_his, old_his, now))
        # 已经按这个时间点扣过就不再扣
        self.assertFalse(D.should_charge_ignored(new_his, new_his, now + 10))

    def test_sleeping_or_missing_is_never_charged(self):
        now = 100000.0
        last_his = now - 5 * 3600
        self.assertFalse(D.should_charge_ignored(last_his, 0, now, sleeping=True))
        self.assertFalse(D.should_charge_ignored(0, 0, now))
        self.assertFalse(D.should_charge_ignored(None, 0, now))

    def test_junk_values_do_not_raise(self):
        self.assertFalse(D.should_charge_ignored("yesterday", "never", "now"))

    def test_custom_threshold(self):
        now = 1000.0
        self.assertTrue(D.should_charge_ignored(now - 120, 0, now, threshold=60))
        self.assertFalse(D.should_charge_ignored(now - 120, 0, now, threshold=600))


class BumpTest(unittest.TestCase):
    """顺带确认 on_ignored 本身仍然夹在 0~100，不会一次跌光。"""

    def test_repeated_ignored_is_clamped(self):
        state = {"ts": 0, "values": {name: 50.0 for name in D.DRIVES}, "log": []}
        for _ in range(50):
            D.on_ignored(state, 600)
        for name in D.DRIVES:
            self.assertGreaterEqual(state["values"][name], 0.0)
            self.assertLessEqual(state["values"][name], 100.0)


if __name__ == "__main__":
    unittest.main()
