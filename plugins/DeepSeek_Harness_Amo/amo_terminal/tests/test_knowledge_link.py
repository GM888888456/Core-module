# -*- coding: utf-8 -*-
"""AKC P5 · 五插件客户端测试：同一实现、作用域、幂等、反馈、失败不外溢。"""

from __future__ import annotations

import importlib.util
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
PLUGINS_ROOT = os.path.dirname(PLUGIN)
if PLUGIN not in sys.path:
    sys.path.insert(0, PLUGIN)

from amo_core.knowledge import KnowledgeManager, new_source_row  # noqa: E402

SHIM_PLUGINS = (
    "DeepSeek_Harness_Amo_Terminal",
    "DeepSeek_Harness_Amo_Finance",
    "DeepSeek_Harness_Amo_Medical",
    "DeepSeek_Harness_Amo_Market",
    "DeepSeek_Harness_Amo_Image",
)

FINANCE_FACT = "对公贷款利率按 LPR 上浮，供应链融资 3.45% 起，期限不超过 1 年"
MEDICAL_FACT = "门诊挂号费 50 元，专家号 300 元，医保报销比例 70%"


def load_shim(plugin, name=None):
    path = os.path.join(PLUGINS_ROOT, plugin, "knowledge_link.py")
    spec = importlib.util.spec_from_file_location(name or ("kl_" + plugin), path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    folder = os.path.dirname(path)
    added = folder not in sys.path
    if added:
        sys.path.insert(0, folder)
    try:
        spec.loader.exec_module(module)
    finally:
        if added:
            try:
                sys.path.remove(folder)
            except ValueError:
                pass
    return module


def shared_module():
    return sys.modules.get("amo_shared_knowledge_link")


class ShimTest(unittest.TestCase):
    def test_all_five_load_the_same_implementation(self):
        modules = [load_shim(plugin) for plugin in SHIM_PLUGINS]
        for module in modules:
            self.assertEqual(getattr(module, "SHIM_SOURCE", ""), "shared",
                             "%s 的入口没连上公共实现" % module.__name__)
        for module in modules[1:]:
            self.assertIs(module.KnowledgeLink, modules[0].KnowledgeLink)
            self.assertIs(module.remember, modules[0].remember)
        self.assertTrue(hasattr(modules[0], "counters"))


class LinkCase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="amo-akc-link-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.shim = load_shim("DeepSeek_Harness_Amo_Terminal")
        shared_module()._reset_for_tests()
        self.addCleanup(lambda: shared_module() and shared_module()._reset_for_tests())
        self._env = {key: os.environ.get(key) for key in
                     ("AMO_KNOWLEDGE", "AMO_KNOWLEDGE_MODULES", "AMO_KNOWLEDGE_BASE",
                      "AMO_KNOWLEDGE_DISABLE")}
        os.environ["AMO_KNOWLEDGE_MODULES"] = "1"
        os.environ["AMO_KNOWLEDGE_BASE"] = self.root
        os.environ.pop("AMO_KNOWLEDGE_DISABLE", None)
        self.addCleanup(self._restore_env)

    def _restore_env(self):
        for key, value in self._env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def link(self, module):
        return self.shim.get_link(module=module)

    def entries(self):
        manager = KnowledgeManager(base_dir=self.root)
        self.addCleanup(manager.close)
        self.assertEqual(manager.init().value, "ready", manager.errors)
        return manager


class RememberTest(LinkCase):
    def test_module_writes_its_own_scope_with_source(self):
        result = self.link("finance").remember(FINANCE_FACT, origin_id="rate-card-1",
                                               idempotency_key="rate-2026-12")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["status"], "added")

        manager = self.entries()
        row = manager.db.fetchone("SELECT * FROM knowledge_entries WHERE id = ?",
                                  (result["id"],))
        self.assertEqual(row["scope_type"], "module")
        self.assertEqual(row["scope_id"], "finance")
        sources = manager.db.fetchall(
            "SELECT * FROM knowledge_sources WHERE knowledge_id = ?", (result["id"],))
        self.assertEqual(len(sources), 1)
        self.assertEqual(sources[0]["origin_id"], "rate-card-1")

    def test_second_call_is_idempotent(self):
        first = self.link("finance").remember(FINANCE_FACT, idempotency_key="same-key")
        second = self.link("finance").remember(FINANCE_FACT, idempotency_key="same-key")
        self.assertTrue(second["ok"])
        self.assertEqual(second["status"], "duplicate")
        self.assertEqual(second["id"], first["id"])
        self.assertEqual(self.entries().db.count("knowledge_entries"), 1)

    def test_short_text_is_refused_with_reason(self):
        result = self.link("finance").remember("好的")
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(result["reason"], "too_short")

    def test_each_module_cannot_read_the_others_scope(self):
        self.assertTrue(self.link("finance").remember(FINANCE_FACT)["ok"])
        self.assertTrue(self.link("medical").remember(MEDICAL_FACT)["ok"])

        finance_found = self.link("finance").search("利率")
        self.assertEqual(len(finance_found["items"]), 1)
        self.assertEqual(finance_found["items"][0]["scope_id"], "finance")

        medical_found = self.link("medical").search("利率")
        self.assertEqual(medical_found["items"], [])

    def test_stats_and_counters(self):
        self.link("finance").remember(FINANCE_FACT)
        payload = self.link("finance").stats()
        self.assertTrue(payload["ok"])
        self.assertGreaterEqual(payload["stats"]["total"], 1)
        self.assertGreaterEqual(shared_module().counters()["added"], 1)

    def test_disabled_by_default(self):
        os.environ.pop("AMO_KNOWLEDGE_MODULES", None)
        os.environ.pop("AMO_KNOWLEDGE", None)
        link = self.link("finance")
        self.assertFalse(link.enabled())
        result = link.remember(FINANCE_FACT)
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "disabled")
        self.assertFalse(os.path.exists(os.path.join(
            self.root, "plugin_data", "Astrbot_Amo_knowledge")))

    def test_broken_database_never_raises(self):
        link = self.link("finance")
        with mock.patch.object(KnowledgeManager, "init", return_value=None):
            first = link.remember(FINANCE_FACT)
        self.assertFalse(first["ok"])
        self.assertEqual(first["status"], "unavailable")
        # 已经判定不可用之后，后续调用也只返回失败，不会抛
        self.assertFalse(link.remember(FINANCE_FACT)["ok"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
