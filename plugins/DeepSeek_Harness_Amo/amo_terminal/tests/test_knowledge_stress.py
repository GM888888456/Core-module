# -*- coding: utf-8 -*-
"""AKC P7 · 压力与成本回归（跑得快的那一版）。

完整压测用 ``tools/akc_stress.py``（1000 条 / 8 线程）；这里留一套小规模用例，
保证每次 ``pytest`` 都能验证：并发写不坏库、FTS 行数跟得上、检索有预算上限。
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
if PLUGIN not in sys.path:
    sys.path.insert(0, PLUGIN)

from amo_core.knowledge import (
    KnowledgeDBState,
    KnowledgeEntry,
    KnowledgeManager,
    KnowledgeService,
)

TOTAL = 120
THREADS = 4


def text_of(index: int) -> str:
    return "SQLite 的 WAL 模式第 %d 条说明：写入与读取可以并发，索引让范围查询更快" % index


class QuietLogger:
    def __getattr__(self, name):
        return lambda *args, **kwargs: None


class StressTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="amo-akc-stress-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.manager = KnowledgeManager(base_dir=self.root, logger=QuietLogger())
        self.assertIs(self.manager.init(), KnowledgeDBState.READY, self.manager.errors)
        self.addCleanup(self.manager.close)
        self.service = KnowledgeService(self.manager)

    def test_concurrent_writes_do_not_corrupt(self):
        errors = []
        lock = threading.Lock()

        def worker(begin, count):
            for index in range(begin, begin + count):
                try:
                    result = self.service.add(
                        KnowledgeEntry(text_of(index), category="technical"),
                        source={"source_type": "tool", "origin_id": "s-%d" % index})
                    if result.get("status") != "added":
                        with lock:
                            errors.append("status=%s" % result.get("status"))
                except Exception as exc:
                    with lock:
                        errors.append("%s: %s" % (type(exc).__name__, exc))

        per = TOTAL // THREADS
        buckets = [(i * per, per if i < THREADS - 1 else TOTAL - i * per)
                   for i in range(THREADS)]
        threads = [threading.Thread(target=worker, args=bucket) for bucket in buckets]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)

        self.assertEqual(errors, [])
        self.assertEqual(self.manager.db.count("knowledge_entries"), TOTAL)
        self.assertEqual(int(self.manager.db.scalar(
            "SELECT COUNT(*) FROM knowledge_fts", (), 0) or 0), TOTAL)
        self.assertEqual(self.manager.db.integrity_check(), "ok")

    def test_retrieve_stays_within_budget(self):
        for index in range(30):
            self.service.add(KnowledgeEntry(text_of(index), category="technical"),
                             source={"source_type": "tool", "origin_id": "b-%d" % index})
        for query in ("WAL 模式", "索引 范围查询", "并发 写入"):
            out = self.service.retrieve(query, limit=3, budget_chars=400)
            self.assertLessEqual(out["chars"], 400, "注入文本超预算")
            self.assertLessEqual(len(out["items"]), 3)
            self.assertIn("<knowledge-data>", out["text"])

    def test_search_scales_with_filters(self):
        for index in range(60):
            self.service.add(KnowledgeEntry(text_of(index), category="technical"),
                             source={"source_type": "tool", "origin_id": "c-%d" % index})
        found = self.service.search_fts("索引让范围查询", limit=10)
        self.assertEqual(found["mode"], "fts")
        self.assertEqual(len(found["items"]), 10)
        self.assertGreaterEqual(found["total"], 10)
        verified_only = self.service.search_fts("索引让范围查询", limit=10,
                                                statuses=["active"])
        self.assertEqual(verified_only["items"], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
