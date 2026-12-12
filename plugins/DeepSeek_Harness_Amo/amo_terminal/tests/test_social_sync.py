# -*- coding: utf-8 -*-
"""social_sync 纯逻辑测试（蓝图 T25：平台信任单向同步，真源在平台）。

payload 构造 / 视图解析 / 投影应用 / fail-open 客户端——无网络、无 astrbot。
"""
from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def load(name, rel):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, rel))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


SS = load("amo_social_sync", "amo_core/social_sync.py")
RS = load("amo_relationship_store_sync", "amo_core/relationship_store.py")


class PayloadBuildTest(unittest.TestCase):
    def test_interaction_payload_defaults_and_bounds(self):
        body = SS.build_interaction_payload("e1", "e2", quality=1.7,
                                            excerpt="x" * 3000, promise="kept",
                                            source_event_id="turn:1")
        self.assertEqual(body["quality"], 1.0)  # 0-1 夹取
        self.assertLessEqual(len(body["excerpt"]), 2000)
        self.assertEqual(body["promise"], "kept")
        self.assertEqual(body["source_event_id"], "turn:1")
        minimal = SS.build_interaction_payload("e1", "e2")
        self.assertNotIn("promise", minimal)
        self.assertNotIn("excerpt", minimal)

    def test_conflict_payload_kind_severity(self):
        body = SS.build_conflict_payload("e1", "e2", kind="BETRAYAL",
                                         severity="HIGH", summary="背叛")
        self.assertEqual(body["kind"], "BETRAYAL")
        self.assertEqual(body["severity"], "HIGH")

    def test_repair_payload_requires_evidence(self):
        # 蓝图 ⑨：空证据 → ValueError（本地构造层就拒绝）。
        with self.assertRaises(ValueError):
            SS.build_repair_payload("e1", "e2", evidence="  ")
        body = SS.build_repair_payload("e1", "e2", evidence="澄清记录",
                                       resolution="和解")
        self.assertEqual(body["evidence"], "澄清记录")
        self.assertEqual(body["resolution"], "和解")


class ViewParseTest(unittest.TestCase):
    def test_trust_from_view_valid_and_invalid(self):
        good = {"relationship": {"trust_level": 0.63}}
        self.assertAlmostEqual(SS.trust_from_view(good), 0.63)
        self.assertIsNone(SS.trust_from_view({"relationship": None}))
        self.assertIsNone(SS.trust_from_view({"relationship": {"trust_level": None}}))
        self.assertIsNone(SS.trust_from_view({"relationship": {"trust_level": 1.4}}))
        self.assertIsNone(SS.trust_from_view(None))
        self.assertIsNone(SS.trust_from_view("nonsense"))

    def test_view_summary_fields(self):
        view = {
            "relationship": {"trust_level": 0.6, "intimacy_level": 0.3,
                             "stage": "TRUSTED", "relation_type": "FRIEND_OF"},
            "frequency": {"count": 7},
            "conflicts": {"open": 1},
        }
        summary = SS.view_summary(view)
        self.assertAlmostEqual(summary["trust"], 0.6)
        self.assertEqual(summary["stage"], "TRUSTED")
        self.assertEqual(summary["frequency_30d"], 7)
        self.assertEqual(summary["open_conflicts"], 1)
        self.assertEqual(SS.view_summary({}), {})


class ApplyTrustTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="amo_sync_")
        self.store = RS.RelationshipStore(self.tmp)
        self.store.upsert_person("甲", person_id="p-a")
        self.store.upsert_person("乙", person_id="p-b")
        self.store.set_relationship("p-a", "p-b", "朋友", trust=50.0)

    def tearDown(self):
        self.store.close()

    def test_platform_trust_one_way_into_store_and_psyche(self):
        psyche = SimpleNamespace(trust={})
        res = SS.apply_platform_trust(self.store, psyche, "p-b", 0.81,
                                      person_id="p-a", relation_type="FRIEND_OF")
        self.assertTrue(res["applied"])
        # store：0-100 口径。
        edges = self.store.list_relationships("p-a")
        self.assertAlmostEqual(float(edges[0]["trust"]), 81.0)
        # psyche：0-1 口径 + 来源标注（真源在平台）。
        row = psyche.trust["p-b"]
        self.assertAlmostEqual(row["level"], 0.81)
        self.assertEqual(row["source"], "platform_sync")
        self.assertEqual(row["relation_type"], "FRIEND_OF")
        # 历史有 TRUST_SYNC 记录。
        self.assertEqual(
            len(self.store.list_history("p-a", "p-b", event_type="TRUST_SYNC")), 1)

    def test_missing_store_or_psyche_degrades_gracefully(self):
        res = SS.apply_platform_trust(None, None, "p-b", 0.5, person_id="p-a")
        self.assertFalse(res["applied"])
        psyche = SimpleNamespace(trust={})
        res2 = SS.apply_platform_trust(None, psyche, "p-b", 0.5, person_id="p-a")
        self.assertTrue(res2["psyche"])

    def test_trust_clamped_to_unit_interval(self):
        psyche = SimpleNamespace(trust={})
        SS.apply_platform_trust(self.store, psyche, "p-b", 1.9, person_id="p-a")
        self.assertAlmostEqual(psyche.trust["p-b"]["level"], 1.0)


class ClientFailOpenTest(unittest.TestCase):
    def test_unconfigured_client_returns_none_without_network(self):
        # 容器 env 文件可能带 AMO_DATA_API_TOKEN：置空（存在即不再从文件回填），
        # 验证真未配置路径。
        saved = os.environ.get("AMO_DATA_API_TOKEN")
        os.environ["AMO_DATA_API_TOKEN"] = ""
        try:
            client = SS.SocialSyncClient(api_url="http://127.0.0.1:1", token="")
            self.assertFalse(client.configured)
            self.assertIsNone(client.pull_relationship("a", "b"))
            self.assertIsNone(client.push_conflict("a", "b"))
            self.assertIsNone(client.push_repair("a", "b", evidence="x"))
        finally:
            if saved is None:
                os.environ.pop("AMO_DATA_API_TOKEN", None)
            else:
                os.environ["AMO_DATA_API_TOKEN"] = saved

    def test_repair_without_evidence_never_sent(self):
        client = SS.SocialSyncClient(api_url="http://127.0.0.1:1", token="t")
        # 无证据：构造层拒绝 → 返回 None（不发请求）。
        self.assertIsNone(client.push_repair("a", "b", evidence=""))

    def test_candidate_urls_fallback_order(self):
        saved = os.environ.pop("AMO_DATA_API_URL", None)
        saved_urls = os.environ.pop("AMO_DATA_API_URLS", None)
        try:
            urls = SS.candidate_urls()
            self.assertEqual(urls[0], "http://host.docker.internal:8090")
            self.assertIn("http://127.0.0.1:8090", urls)
            # AMO_DATA_API_URLS（逗号分隔）整体覆盖候选清单
            os.environ["AMO_DATA_API_URLS"] = "http://x.test:8090，http://y.test:8090"
            self.assertEqual(
                SS.candidate_urls(), ["http://x.test:8090", "http://y.test:8090"]
            )
        finally:
            if saved is not None:
                os.environ["AMO_DATA_API_URL"] = saved
            if saved_urls is not None:
                os.environ["AMO_DATA_API_URLS"] = saved_urls
            else:
                os.environ.pop("AMO_DATA_API_URLS", None)

    def test_api_url_override_single(self):
        urls = SS.candidate_urls()
        client = SS.SocialSyncClient(api_url="http://example.test:9/", token="t")
        self.assertEqual(client._urls(), ["http://example.test:9"])


if __name__ == "__main__":
    unittest.main()