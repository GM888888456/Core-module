# -*- coding: utf-8 -*-
"""五插件统一外置记忆 API 客户端测试。"""

from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
PLUGINS_ROOT = os.path.dirname(PLUGIN)

SHIM_PLUGINS = (
    "amo_terminal",
    "amo_finance",
    "amo_medical",
    "amo_market",
    "amo_relationship",
)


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
    def test_all_five_load_the_same_external_api_implementation(self):
        modules = [load_shim(plugin) for plugin in SHIM_PLUGINS]
        for module in modules:
            self.assertEqual(getattr(module, "SHIM_SOURCE", ""), "shared",
                             "%s 的入口没连上公共实现" % module.__name__)
        for module in modules[1:]:
            self.assertIs(module.KnowledgeLink, modules[0].KnowledgeLink)
            self.assertIs(module.remember, modules[0].remember)
        self.assertEqual(shared_module().SHIM_VERSION, 2)


class LinkCase(unittest.TestCase):
    def setUp(self):
        self.shim = load_shim("amo_terminal")
        self.shared = shared_module()
        self.shared._reset_for_tests()
        self._env = {
            key: os.environ.get(key)
            for key in (
                "AMO_DATA_API_URL",
                "AMO_DATA_ENV_FILE",
                "AMO_DATA_API_TOKEN_FINANCE",
                "AMO_DATA_OWNER_ENTITY_ID_FINANCE",
                "AMO_DATA_READ_DOMAINS_FINANCE",
                "AMO_DATA_API_TOKEN_MEDICAL",
                "AMO_DATA_OWNER_ENTITY_ID",
                "AMO_DATA_API_TOKEN",
                "AMO_DATA_ALLOW_SHARED_TOKEN",
                "AMO_KNOWLEDGE_DISABLE",
            )
        }
        os.environ["AMO_DATA_API_URL"] = "https://memory.example.test"
        os.environ.pop("AMO_DATA_ENV_FILE", None)
        os.environ["AMO_DATA_API_TOKEN_FINANCE"] = "finance-token"
        os.environ["AMO_DATA_OWNER_ENTITY_ID_FINANCE"] = "11111111-1111-4111-8111-111111111111"
        os.environ.pop("AMO_DATA_API_TOKEN", None)
        os.environ.pop("AMO_DATA_ALLOW_SHARED_TOKEN", None)
        os.environ.pop("AMO_KNOWLEDGE_DISABLE", None)
        self.addCleanup(self._restore_env)

    def tearDown(self):
        self.shared._reset_for_tests()

    def _restore_env(self):
        for key, value in self._env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def link(self, module="finance"):
        return self.shim.get_link(module=module)

    def test_remember_writes_to_canonical_memory_api_with_owner_and_domain(self):
        with mock.patch.object(
            self.shared,
            "_http_json",
            return_value={
                "id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                "partition": "GROWTH",
            },
        ) as request:
            result = self.link().remember(
                "供应链融资利率应按合同期限和风险等级核验。",
                origin_id="finance:rate-card:2026",
                idempotency_key="finance-rate-card-2026",
                kind="finance_reference",
            )

        self.assertTrue(result["ok"], result)
        self.assertEqual(result["status"], "added")
        args, kwargs = request.call_args
        self.assertEqual(args[0], "POST")
        self.assertEqual(args[1], "https://memory.example.test/v1/memories")
        self.assertEqual(kwargs["token"], "finance-token")
        payload = kwargs["payload"]
        self.assertEqual(payload["owner_entity_id"], "11111111-1111-4111-8111-111111111111")
        self.assertEqual(payload["domain"], "module.finance")
        self.assertEqual(payload["visibility"], "PRIVATE")
        self.assertEqual(payload["verification"], "UNCONFIRMED")
        self.assertEqual(payload["source_ref"], "finance:rate-card:2026")

    def test_search_calls_owner_scoped_autonomous_retrieval(self):
        response = {
            "request_id": "req-1",
            "evidence": {
                "count": 1,
                "items": [{
                    "title": "供应链融资",
                    "body": "利率和期限需要按合同核验。",
                    "source_uri": "memory://fact/1",
                    "lifecycle_state": "STALE",
                }],
                "abstain": {"abstain": False, "reason": ""},
            },
        }
        with mock.patch.object(self.shared, "_http_json", return_value=response) as request:
            result = self.link().search("供应链融资利率", limit=4, budget_chars=300)

        self.assertTrue(result["ok"], result)
        self.assertEqual(result["count"], 1)
        self.assertIn("利率和期限", result["text"])
        self.assertIn("历史记忆：有效期已过", result["text"])
        args, kwargs = request.call_args
        self.assertEqual(args[0], "POST")
        self.assertEqual(args[1], "https://memory.example.test/v1/memory/retrieve")
        self.assertEqual(kwargs["payload"]["owner_entity_id"],
                         "11111111-1111-4111-8111-111111111111")
        self.assertEqual(kwargs["payload"]["scope_type"], "PRIVATE")
        self.assertEqual(kwargs["payload"]["limit"], 4)

    def test_legacy_server_fallback_is_owner_and_domain_scoped(self):
        legacy_response = {
            "request_id": "legacy-req",
            "count": 1,
            "items": [{
                "title": "我的财务偏好",
                "body": "重要决策前先核对现金流和风险。",
                "verification": "OBSERVED",
                "valid_to": None,
                "source_ref": "source-legacy-1",
            }],
        }

        def fake_http(method, url, *, token, payload=None, timeout=5.0):
            if url.endswith("/v1/memory/retrieve"):
                raise self.shared._ApiError(404, {"detail": "not_found"})
            self.assertTrue(url.endswith("/v1/context/retrieve"))
            self.assertEqual(payload["entity_ids"], ["11111111-1111-4111-8111-111111111111"])
            self.assertEqual(payload["scope_type"], "PRIVATE")
            self.assertEqual(payload["domains"], ["module.finance"])
            return legacy_response

        with mock.patch.object(self.shared, "_http_json", side_effect=fake_http):
            result = self.link().search("我的财务偏好")
        self.assertTrue(result["ok"])
        self.assertEqual(result["count"], 1)
        self.assertIn("现金流和风险", result["text"])
        self.assertEqual(result["items"][0]["lifecycle_state"], "ACTIVE")
        self.assertEqual(result["request_id"], "legacy-req")

    def test_legacy_server_fallback_abstains_on_all_disputed_items(self):
        legacy_response = {
            "items": [{
                "title": "争议记忆",
                "body": "这条内容存在争议。",
                "verification": "DISPUTED",
                "valid_to": None,
            }],
        }

        def fake_http(method, url, *, token, payload=None, timeout=5.0):
            if url.endswith("/v1/memory/retrieve"):
                raise self.shared._ApiError(404, {"detail": "not_found"})
            return legacy_response

        with mock.patch.object(self.shared, "_http_json", side_effect=fake_http):
            result = self.link().search("这条记忆")
        self.assertTrue(result["ok"])
        self.assertEqual(result["items"], [])
        self.assertEqual(result["text"], "")
        self.assertTrue(result["abstain"]["abstain"])

    def test_abstain_response_never_exposes_candidate_items(self):
        response = {
            "request_id": "req-abstain",
            "evidence": {
                "count": 1,
                "items": [{"title": "争议项", "body": "不能作为事实使用。"}],
                "abstain": {"abstain": True, "reason": "all_evidence_disputed"},
            },
        }
        with mock.patch.object(self.shared, "_http_json", return_value=response):
            result = self.link().search("这件事到底如何")
        self.assertTrue(result["ok"])
        self.assertEqual(result["items"], [])
        self.assertEqual(result["text"], "")
        self.assertTrue(result["abstain"]["abstain"])

    def test_module_token_is_required_by_default(self):
        os.environ.pop("AMO_DATA_API_TOKEN_FINANCE", None)
        os.environ["AMO_DATA_API_TOKEN"] = "shared-token"
        link = self.link()
        self.assertFalse(link.available())
        result = link.remember("一条足够长的模块记忆内容。")
        self.assertEqual(result["status"], "misconfigured")

    def test_shared_token_requires_explicit_opt_in(self):
        os.environ.pop("AMO_DATA_API_TOKEN_FINANCE", None)
        os.environ["AMO_DATA_API_TOKEN"] = "shared-token"
        os.environ["AMO_DATA_ALLOW_SHARED_TOKEN"] = "1"
        with mock.patch.object(self.shared, "_http_json", return_value={"status": "ready"}) as request:
            self.assertTrue(self.link().available())
        self.assertEqual(request.call_args.kwargs["token"], "shared-token")

    def test_module_credentials_load_from_env_file_even_when_url_is_set(self):
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False) as handle:
            handle.write("AMO_DATA_API_TOKEN_FINANCE=file-finance-token\n")
            handle.write("AMO_DATA_OWNER_ENTITY_ID_FINANCE=11111111-1111-4111-8111-111111111111\n")
            path = handle.name
        self.addCleanup(lambda: os.path.exists(path) and os.unlink(path))
        os.environ["AMO_DATA_ENV_FILE"] = path
        os.environ["AMO_DATA_API_URL"] = "https://memory.example.test"
        os.environ.pop("AMO_DATA_API_TOKEN_FINANCE", None)
        os.environ.pop("AMO_DATA_OWNER_ENTITY_ID_FINANCE", None)
        with mock.patch.object(self.shared, "_http_json", return_value={"status": "ready"}) as request:
            self.assertTrue(self.link().available())
        self.assertEqual(request.call_args.kwargs["token"], "file-finance-token")

    def test_duplicate_is_idempotent_within_process(self):
        response = {"id": "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb", "partition": "GROWTH"}
        with mock.patch.object(self.shared, "_http_json", return_value=response) as request:
            first = self.link().remember("这是一条用于验证幂等写入的模块记忆。", idempotency_key="same-key")
            second = self.link().remember("这是一条用于验证幂等写入的模块记忆。", idempotency_key="same-key")
        self.assertTrue(first["ok"])
        self.assertEqual(second["status"], "duplicate")
        self.assertEqual(request.call_count, 1)

    def test_api_failure_is_returned_without_crashing_plugin(self):
        with mock.patch.object(self.shared, "_http_json", side_effect=RuntimeError("connection refused")):
            result = self.link().search("查询记忆")
        self.assertFalse(result["ok"])
        self.assertEqual(result["items"], [])
        self.assertIn("connection refused", result["reason"])

    def test_each_domain_module_uses_its_own_token_owner_and_domain(self):
        modules = ("finance", "medical", "market", "relationship")
        for index, module in enumerate(modules, start=1):
            token_key = "AMO_DATA_API_TOKEN_" + module.upper()
            owner_key = "AMO_DATA_OWNER_ENTITY_ID_" + module.upper()
            token = module + "-scoped-token"
            owner = "00000000-0000-4000-8000-%012d" % index
            os.environ[token_key] = token
            os.environ[owner_key] = owner
            with mock.patch.object(
                self.shared,
                "_http_json",
                return_value={
                    "request_id": "req-" + module,
                    "evidence": {
                        "count": 0,
                        "items": [],
                        "abstain": {"abstain": False, "reason": ""},
                    },
                },
            ) as request:
                result = self.link(module).search("模块记忆验证")
            self.assertTrue(result["ok"], (module, result))
            args, kwargs = request.call_args
            self.assertEqual(args[1], "https://memory.example.test/v1/memory/retrieve")
            self.assertEqual(kwargs["token"], token)
            self.assertEqual(kwargs["payload"]["owner_entity_id"], owner)
            self.assertEqual(kwargs["payload"]["scope_type"], "PRIVATE")
            self.assertEqual(
                self.link(module).configuration_status()["missing"], []
            )

    def test_configuration_status_never_exposes_secret_values(self):
        status = self.link().configuration_status()
        self.assertEqual(status["module"], "finance")
        self.assertTrue(status["api_url_configured"])
        self.assertTrue(status["module_token_configured"])
        self.assertTrue(status["owner_entity_configured"])
        self.assertNotIn("finance-token", repr(status))
        self.assertNotIn("11111111-1111-4111-8111-111111111111", repr(status))


    def test_disabled_flag_blocks_writes_and_reads(self):
        os.environ["AMO_KNOWLEDGE_DISABLE"] = "1"
        link = self.link()
        self.assertFalse(link.enabled())
        self.assertEqual(link.remember("一条足够长的模块记忆内容。")["status"], "disabled")
        self.assertFalse(link.search("查询").get("ok"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
