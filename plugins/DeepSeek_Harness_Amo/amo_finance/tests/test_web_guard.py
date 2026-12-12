# -*- coding: utf-8 -*-
"""写接口守卫（CSRF）：裸 GET 只读放行，带 action 的 GET 与跨站 POST 拒绝。

需要 astrbot（容器内跑）：
    python -m pytest tests/test_web_guard.py -q
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

try:
    import astrbot  # noqa: F401
    HAS_ASTRBOT = True
except Exception:  # pragma: no cover - 宿主机没有 astrbot
    HAS_ASTRBOT = False


class FakeRequest:
    def __init__(self, method="POST", site="", query=None):
        self.method = method
        self.headers = {"sec-fetch-site": site} if site else {}
        self.query = dict(query or {})

    async def json(self, default=None):
        return {}


@unittest.skipUnless(HAS_ASTRBOT, "需要 astrbot（容器内跑）")
class FinanceGuardTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = os.path.join(ROOT, "main.py")
        spec = importlib.util.spec_from_file_location("amo_fin_main_guard", path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        cls.M = module

    def setUp(self):
        self._old_request = self.M.web_request
        self.called = []

    def tearDown(self):
        self.M.web_request = self._old_request

    def _wrap(self):
        plugin = object.__new__(self.M.AmoFinancePlugin)

        async def handler(**kwargs):
            self.called.append(1)
            return {"ok": True, "done": True}

        return plugin._web_guard(handler)

    def test_plain_get_read_passes(self):
        # 面板读数据就是裸 GET，必须放行（2026-12-03：一刀切只收 POST 会让页面全空）
        self.M.web_request = FakeRequest("GET")
        result = asyncio.run(self._wrap()())
        self.assertTrue(result.get("done"))
        self.assertEqual(len(self.called), 1)

    def test_get_with_action_is_rejected(self):
        self.M.web_request = FakeRequest("GET", query={"action": "charge"})
        result = asyncio.run(self._wrap()())
        self.assertEqual(result.get("code"), 403)
        self.assertEqual(self.called, [])

    def test_cross_site_post_is_rejected(self):
        self.M.web_request = FakeRequest("POST", "cross-site")
        result = asyncio.run(self._wrap()())
        self.assertEqual(result.get("code"), 403)
        self.assertEqual(self.called, [])

    def test_same_origin_post_passes(self):
        self.M.web_request = FakeRequest("POST", "same-origin")
        result = asyncio.run(self._wrap()())
        self.assertTrue(result.get("done"))
        self.assertEqual(len(self.called), 1)

    def test_no_request_object_passes(self):
        self.M.web_request = None
        result = asyncio.run(self._wrap()())
        self.assertTrue(result.get("done"))

    def test_write_paths_are_post_only(self):
        for path in ("/charge", "/income", "/trade", "/food/buy"):
            self.assertIn(path, self.M.AmoFinancePlugin.WRITE_PATHS)
        self.assertNotIn("/status", self.M.AmoFinancePlugin.WRITE_PATHS)


if __name__ == "__main__":
    unittest.main()
