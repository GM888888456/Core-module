# -*- coding: utf-8 -*-
"""生图每日额度：占位 / 回滚 / 跨重启（P004 P009 IMG005）。

引擎 import 了 astrbot，所以这套用例要在容器里跑：
    docker exec DeepSeek-Amo python -m pytest tests/test_image_quota.py -q
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from amo_core.media_image.engine import AmoImageEngine  # noqa: E402


class FakeEngine(AmoImageEngine):
    """只借额度这几个方法，不碰网络、不碰数据库。"""

    def __init__(self, directory, limits=None):
        self.dir = directory
        self.limits = dict(limits or {})
        self._last_call = {}
        self._daily = {}
        self._daily_group = {}

    def _cfg(self, name, default=None):
        return self.limits.get(name, default)

    def _plugin_data_dir(self):
        return self.dir


LIMITS = {"private_daily_limit": 2, "group_daily_limit": 2, "cooldown_seconds": 0}


class QuotaTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="amo-quota-")
        self.engine = FakeEngine(self.tmp, LIMITS)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_concurrent_reserve_cannot_pierce_limit(self):
        first = self.engine._quota_reserve("u1", "umo", False)
        second = self.engine._quota_reserve("u1", "umo", False)
        third = self.engine._quota_reserve("u1", "umo", False)
        self.assertNotIn("error", first)
        self.assertNotIn("error", second)
        self.assertIn("error", third)          # 剩 0 之后第三次必须被拒

    def test_release_gives_the_slot_back(self):
        reservation = self.engine._quota_reserve("u1", "umo", False)
        self.assertEqual(self.engine.quota("u1", "umo", False)["used"], 1)
        self.engine._quota_release(reservation)
        self.assertEqual(self.engine.quota("u1", "umo", False)["used"], 0)

    def test_failed_generation_does_not_consume_quota(self):
        reservation = self.engine._quota_reserve("u1", "umo", False)
        self.engine._quota_release(reservation)        # 模拟 provider 失败
        self.assertEqual(self.engine.quota("u1")["used"], 0)
        # 退回之后还能继续出图
        self.assertNotIn("error", self.engine._quota_reserve("u1", "umo", False))

    def test_daily_count_survives_restart(self):
        self.engine._quota_reserve("u1", "", False)
        reborn = FakeEngine(self.tmp, LIMITS)
        reborn._quota_hydrate()
        self.assertEqual(reborn.quota("u1")["used"], 1)

    def test_yesterday_is_not_carried_over(self):
        with open(os.path.join(self.tmp, "image_quota.json"), "w", encoding="utf-8") as fh:
            fh.write('{"date": "2000-01-01", "private": {"u1": 99}, "group": {}}')
        self.engine._quota_hydrate()
        self.assertEqual(self.engine.quota("u1")["used"], 0)

    def test_group_draw_counts_against_both_group_and_user(self):
        # 沿用原 _mark_call 的语义：一次群聊出图同时占「用户总次数」和「这个群的次数」
        self.engine._quota_reserve("u1", "umo-g", True)
        self.assertEqual(self.engine.quota("", "umo-g", True)["used"], 1)
        self.assertEqual(self.engine.quota("u1", "", False)["used"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
