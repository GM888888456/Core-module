# -*- coding: utf-8 -*-
"""生命叙事层插件侧单测：触发判定、内置回退叙事线、平台客户端 fail-open、注入入口。

不依赖数据平台/网络：httpx 用假模块替身，验证成功路径与缓存；
未配置/不可达路径验证回退到内置叙事线（fail-open，永不阻断回复）。
"""
from __future__ import annotations

import asyncio
import importlib.util
import os
import sys
import types
import unittest
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, path))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


LN = load("amo_life_narrative", "amo_core/life_narrative.py")


def run(coro):
    return asyncio.get_event_loop().run_until_complete(coro)


class FakeHTTPX:
    """httpx 替身：记录调用次数，返回可编排的响应。"""

    def __init__(self, status=200, payload=None, raise_exc=None):
        self.status = status
        self.payload = payload if payload is not None else {"lines": ["【生命叙事】x"]}
        self.raise_exc = raise_exc
        self.calls = 0
        self.last_body = None

    def install(self):
        outer = self

        class _Timeout:
            def __init__(self, *a, **k):
                pass

        class _Client:
            def __init__(self, *a, **k):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def post(self, url, json=None, headers=None):
                outer.calls += 1
                outer.last_body = json
                if outer.raise_exc:
                    raise outer.raise_exc
                client = self

                class _Resp:
                    status_code = outer.status

                    def json(self):
                        return outer.payload

                return _Resp()

        self.mod = types.ModuleType("httpx")
        self.mod.AsyncClient = _Client
        self.mod.Timeout = _Timeout
        sys.modules["httpx"] = self.mod
        return self

    def uninstall(self):
        sys.modules.pop("httpx", None)


class TestTrigger(unittest.TestCase):
    def test_narrative_questions_trigger(self):
        for t in ("你以前是做什么的", "你为什么创业", "你在追求什么",
                  "你失去了什么", "你希望成为什么样的人", "你从哪里来",
                  "你怎么认识我的", "你小时候什么样"):
            self.assertTrue(LN.narrative_trigger(t), t)

    def test_non_narrative_no_trigger(self):
        for t in ("今天吃什么", "为什么天是蓝色的", "以前说好的周末去爬山",
                  "", "   "):
            self.assertFalse(LN.narrative_trigger(t), t)


class TestFallback(unittest.TestCase):
    def test_fallback_block_has_six_segments(self):
        block = LN.FALLBACK_BLOCK
        self.assertTrue(block.startswith("【生命叙事】"))
        for seg in ("来处", "养成", "转折", "追求", "失去", "期望", "口径"):
            self.assertIn(seg, block, f"回退叙事线缺段: {seg}")

    def test_fallback_facts_grounded(self):
        # 回退叙事线的事实必须来自库内已确认数据（抽查关键锚点）。
        block = LN.FALLBACK_BLOCK
        for fact in ("2001", "留守儿童", "御茶水女子大学", "智慧幻方",
                     "读不舍手", "批注都属于用户", "墨辞烟"):
            self.assertIn(fact, block, f"回退叙事线缺事实: {fact}")


class TestAge(unittest.TestCase):
    def test_current_age_by_birthdate(self):
        self.assertEqual(LN.current_age_year(date(2026, 12, 7)), 25)
        self.assertEqual(LN.current_age_year(date(2026, 5, 20)), 25)
        self.assertEqual(LN.current_age_year(date(2026, 5, 19)), 24)
        self.assertEqual(LN.current_age_year(date(2001, 5, 20)), 0)


class TestClientFailOpen(unittest.TestCase):
    def setUp(self):
        self._saved_url = os.environ.pop("AMO_DATA_API_URL", None)
        self._saved_token = os.environ.pop("AMO_DATA_API_TOKEN", None)
        LN.clear_cache()

    def tearDown(self):
        if self._saved_url is not None:
            os.environ["AMO_DATA_API_URL"] = self._saved_url
        if self._saved_token is not None:
            os.environ["AMO_DATA_API_TOKEN"] = self._saved_token
        LN.clear_cache()

    def test_unconfigured_falls_back(self):
        block = run(LN.narrative_context_block("你为什么创业？", {"relation": "相恋"}))
        self.assertIn("内置叙事线", block)

    def test_unreachable_url_falls_back(self):
        os.environ["AMO_DATA_API_URL"] = "http://127.0.0.1:59999"
        block = run(LN.narrative_context_block("你从哪里来？", {"relation": "相恋"}))
        self.assertIn("内置叙事线", block)

    def test_non_trigger_returns_empty(self):
        block = run(LN.narrative_context_block("今天吃什么", {"relation": "相恋"}))
        self.assertEqual(block, "")


class TestClientSuccessAndCache(unittest.TestCase):
    def setUp(self):
        self._saved_url = os.environ.pop("AMO_DATA_API_URL", None)
        self._saved_token = os.environ.pop("AMO_DATA_API_TOKEN", None)
        LN.clear_cache()
        os.environ["AMO_DATA_API_URL"] = "http://fake-platform:8090"
        os.environ["AMO_DATA_API_TOKEN"] = "tok"

    def tearDown(self):
        if self._saved_url is not None:
            os.environ["AMO_DATA_API_URL"] = self._saved_url
        if self._saved_token is not None:
            os.environ["AMO_DATA_API_TOKEN"] = self._saved_token
        LN.clear_cache()

    def test_success_path_and_cache(self):
        fake = FakeHTTPX(payload={"lines": ["【生命叙事】平台叙事线", "支撑记忆：x"]})
        fake.install()
        try:
            lines = run(LN.fetch_context_lines("你为什么变成现在这样？",
                                               {"relation": "相恋"}))
            self.assertEqual(len(lines), 2)
            self.assertIn("平台叙事线", lines[0])
            self.assertEqual(fake.calls, 1)
            # 第二次命中缓存：不再发请求。
            lines2 = run(LN.fetch_context_lines("你为什么变成现在这样？",
                                                {"relation": "相恋"}))
            self.assertEqual(lines2, lines)
            self.assertEqual(fake.calls, 1)
            # 请求体带关系与年龄。
            self.assertEqual(fake.last_body["relation"], "lover")
            self.assertIn("age_year", fake.last_body)
        finally:
            fake.uninstall()

    def test_http_error_falls_back_to_empty_then_builtin(self):
        fake = FakeHTTPX(status=500, payload={"detail": "boom"})
        fake.install()
        try:
            lines = run(LN.fetch_context_lines("你在追求什么", {}))
            self.assertEqual(lines, [])
            block = run(LN.narrative_context_block("你在追求什么", {}))
            self.assertIn("内置叙事线", block)
        finally:
            fake.uninstall()

    def test_relation_mapping(self):
        self.assertEqual(LN._relation_of({"relation": "相恋"}), "lover")
        self.assertEqual(LN._relation_of({"relation": "恋人"}), "lover")
        self.assertEqual(LN._relation_of({"relation": "普通", "is_group": True}),
                         "stranger")
        self.assertEqual(LN._relation_of({"relation": "熟识"}), "friend")


if __name__ == "__main__":
    unittest.main()