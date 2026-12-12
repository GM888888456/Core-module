# -*- coding: utf-8 -*-
"""relationship_store 社会系统扩展的测试（蓝图 T22/T25：关系历史/信任演化本地镜像）。

纯本地 SQLite，无网络、无 astrbot；宿主机与容器都能跑。
"""
from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def load(name, rel):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, rel))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


RS = load("amo_relationship_store_social", "amo_core/relationship_store.py")


class RelationshipHistoryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="amo_relhist_")
        self.store = RS.RelationshipStore(self.tmp)
        self.store.upsert_person("甲", person_id="p-a")
        self.store.upsert_person("乙", person_id="p-b")
        self.store.set_relationship("p-a", "p-b", "朋友", trust=50.0)

    def tearDown(self):
        self.store.close()

    def test_record_conflict_and_repair_append_history(self):
        self.store.record_conflict("p-a", "p-b", kind="MISUNDERSTANDING",
                                   severity="MEDIUM", summary="误会了来意",
                                   trust_after=38.0)
        self.store.record_repair("p-a", "p-b", evidence="双方澄清并确认",
                                 summary="误会解除", trust_after=45.0)
        history = self.store.list_history("p-a", "p-b")
        types = [h["event_type"] for h in history]
        self.assertIn("CONFLICT", types)
        self.assertIn("REPAIR", types)
        repair = [h for h in history if h["event_type"] == "REPAIR"][0]
        self.assertEqual(repair["evidence"], "双方澄清并确认")

    def test_repair_without_evidence_rejected(self):
        # 蓝图 ⑨：修复必须留证据，不可跳过（本地与平台同口径）。
        with self.assertRaises(ValueError):
            self.store.record_repair("p-a", "p-b", evidence="   ")
        self.assertEqual(self.store.list_history("p-a", "p-b", event_type="REPAIR"), [])

    def test_apply_trust_sync_scales_and_records(self):
        # 平台 0-1 口径 → 本地 0-100 口径；变化≥0.5 才写历史。
        res = self.store.apply_trust_sync("p-a", "p-b", 0.72)
        self.assertTrue(res["updated"])
        self.assertAlmostEqual(res["trust"], 72.0)
        edges = self.store.list_relationships("p-a")
        self.assertAlmostEqual(float(edges[0]["trust"]), 72.0)
        syncs = self.store.list_history("p-a", "p-b", event_type="TRUST_SYNC")
        self.assertEqual(len(syncs), 1)
        # 微小变化不刷屏。
        res2 = self.store.apply_trust_sync("p-a", "p-b", 0.721)
        self.assertFalse(res2["updated"])

    def test_latest_trust_prefers_history_then_edge(self):
        self.store.record_conflict("p-a", "p-b", trust_after=30.0)
        self.assertAlmostEqual(self.store.latest_trust("p-a", "p-b"), 30.0)
        self.assertIsNone(self.store.latest_trust("p-x", "p-y"))

    def test_history_is_append_only_across_sessions(self):
        self.store.record_history_event("p-a", "p-b", "MILESTONE",
                                        summary="一起完成拼图")
        self.store.close()
        reopened = RS.RelationshipStore(self.tmp)
        try:
            history = reopened.list_history("p-a", "p-b", event_type="MILESTONE")
            self.assertEqual(len(history), 1)
            self.assertIn("relationship_history", reopened.snapshot()["counts"])
        finally:
            reopened.close()


if __name__ == "__main__":
    unittest.main()