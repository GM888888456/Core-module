# -*- coding: utf-8 -*-
"""Tests for Terminal's AstrBot in-process business memory router."""
from __future__ import annotations

import asyncio
import importlib.util
import os
import unittest
from types import SimpleNamespace
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
MODULE_PATH = os.path.join(PLUGIN, "amo_core", "plugin_memory_router.py")
SPEC = importlib.util.spec_from_file_location("amo_plugin_memory_router_test", MODULE_PATH)
ROUTER_MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ROUTER_MODULE)
PluginMemoryRouter = ROUTER_MODULE.PluginMemoryRouter


class FakePlugin:
    def memory_search(self, query, limit=5, budget_chars=1200):
        return {"ok": True, "items": [{"content": query}], "limit": limit}

    def memory_remember(self, content, kind="MODULE_RESULT", origin_id="", metadata=None):
        return {"ok": True, "stored": content, "kind": kind, "origin_id": origin_id}


class FakeContext:
    def __init__(self, plugin=None):
        self.plugin = plugin or FakePlugin()
        self.lookups = []

    def get_registered_star(self, name):
        self.lookups.append(name)
        return SimpleNamespace(star_cls=self.plugin) if self.plugin else None


class PluginMemoryRouterTests(unittest.TestCase):
    def setUp(self):
        self.context = FakeContext()
        self.router = PluginMemoryRouter(self.context)

    def run_async(self, coro):
        return asyncio.run(coro)

    def test_search_resolves_exact_astrbot_metadata_name(self):
        result = self.run_async(self.router.search("finance", "预算与收支", limit=3))
        self.assertTrue(result["ok"])
        self.assertEqual(result["domain"], "finance")
        self.assertEqual(result["items"][0]["content"], "预算与收支")
        self.assertEqual(self.context.lookups, ["DeepSeek_Harness_Amo_Finance"])

    def test_remember_calls_domain_plugin_contract(self):
        result = self.run_async(self.router.remember(
            "medical", "用户明确记录的过敏史", kind="USER_CONFIRMED",
            origin_id="test:medical:1", metadata={"verification": "CONFIRMED"},
        ))
        self.assertTrue(result["ok"])
        self.assertEqual(result["stored"], "用户明确记录的过敏史")
        self.assertEqual(self.context.lookups, ["DeepSeek_Harness_Amo_Medical"])

    def test_unloaded_plugin_fails_closed(self):
        self.context.plugin = None
        result = self.run_async(self.router.search("market", "本地物价"))
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "plugin_not_loaded")

    def test_unknown_domain_and_empty_query_are_rejected(self):
        unknown = self.run_async(self.router.search("admin", "anything"))
        empty = self.run_async(self.router.search("finance", "  "))
        self.assertEqual(unknown["reason"], "unsupported_domain")
        self.assertEqual(empty["reason"], "empty_query")

    def test_missing_memory_method_is_reported(self):
        self.context.plugin = object()
        result = self.run_async(self.router.search("relationship", "关系历史"))
        self.assertEqual(result["reason"], "memory_method_unavailable")

    def test_async_plugin_method_is_supported(self):
        class AsyncPlugin:
            async def memory_search(self, query, limit=5, budget_chars=1200):
                return {"ok": True, "items": [{"content": query}]}
        self.context.plugin = AsyncPlugin()
        result = self.run_async(self.router.search("relationship", "人物关系"))
        self.assertTrue(result["ok"])
        self.assertEqual(result["items"][0]["content"], "人物关系")

    def test_module_exception_is_contained(self):
        class BrokenPlugin:
            def memory_search(self, *args, **kwargs):
                raise RuntimeError("private detail")
        self.context.plugin = BrokenPlugin()
        result = self.run_async(self.router.search("finance", "账户"))
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "module_call_failed")
        self.assertNotIn("private detail", str(result))


if __name__ == "__main__":
    unittest.main()
