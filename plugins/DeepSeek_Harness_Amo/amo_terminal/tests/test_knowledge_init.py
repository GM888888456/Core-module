# -*- coding: utf-8 -*-
"""AKC P1 · 生命周期测试：首次建库、二次复用、热重载、并发、降级、坏文件保护。

这些用例只碰 ``tempfile`` 里的目录，不碰生产 ``plugin_data``。
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
if PLUGIN not in sys.path:
    sys.path.insert(0, PLUGIN)

from amo_core.knowledge import database as kdb
from amo_core.knowledge import enums, schema
from amo_core.knowledge import migrations as migmod
from amo_core.knowledge import (
    ENUM_REGISTRY,
    KnowledgeDBState,
    KnowledgeEntry,
    KnowledgeManager,
    new_source_row,
    resolve_db_path,
    values,
)


class QuietLogger:
    def __init__(self):
        self.lines = []

    def _take(self, level):
        def record(message, *args, **kwargs):
            self.lines.append((level, str(message)))
        return record

    def __getattr__(self, name):
        return self._take(name)


def entry_row(**override):
    row = KnowledgeEntry("SQLite 的 WAL 模式让读写不互相阻塞").as_row()
    row.update(override)
    return row


class ManagerCase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="amo-akc-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.opened = []

    def tearDown(self):
        for manager in self.opened:
            manager.close()

    def manager(self, **kwargs):
        manager = KnowledgeManager(base_dir=self.root, logger=QuietLogger(), **kwargs)
        self.opened.append(manager)
        return manager

    def ready(self, **kwargs):
        manager = self.manager(**kwargs)
        state = manager.init()
        self.assertIs(state, KnowledgeDBState.READY, manager.errors)
        return manager


class FirstInitTest(ManagerCase):
    def test_layout_database_and_schema(self):
        manager = self.ready()
        data_dir = os.path.join(self.root, "plugin_data", kdb.DEFAULT_DIR_NAME)

        self.assertEqual(manager.data_dir, data_dir)
        self.assertEqual(manager.db_path, os.path.join(data_dir, "knowledge.db"))
        for name in ("attachments", "backups", "exports"):
            self.assertTrue(os.path.isdir(os.path.join(data_dir, name)), name)
        self.assertTrue(os.path.isfile(manager.db_path))
        self.assertGreater(manager.db.file_size(), 0)

        present = set(manager.db.table_names())
        self.assertEqual(sorted(set(schema.TABLES) - present), [], "缺表")
        extra = {name for name in present
                 if name not in schema.TABLES and not name.startswith("knowledge_fts")}
        self.assertEqual(sorted(extra), [], "多出未声明的表")
        self.assertIn("knowledge_fts", present)

        self.assertEqual(manager.schema_version, migmod.HEAD_VERSION)
        self.assertEqual(manager.head_version, migmod.HEAD_VERSION)
        rows = manager.db.fetchall("SELECT version, name, checksum FROM schema_migrations")
        self.assertEqual(len(rows), len(migmod.MIGRATIONS))
        self.assertEqual(int(rows[0]["version"]), 1)
        self.assertEqual(rows[0]["name"], "initial_schema")
        self.assertTrue(rows[0]["checksum"])

    def test_pragmas_and_integrity(self):
        manager = self.ready()
        self.assertEqual(manager.db.journal_mode(), "wal")
        self.assertTrue(manager.db.foreign_keys_enabled())
        self.assertEqual(manager.db.integrity_check(), "ok")
        report = manager.health_check()
        self.assertEqual(report["integrity"], "ok")
        self.assertEqual(report["missing_tables"], [])
        self.assertEqual(report["state"], "ready")

    def test_enum_registry_seeded_once(self):
        manager = self.ready()
        expected = sum(len(values(enum_cls)) for _, enum_cls in ENUM_REGISTRY)
        self.assertEqual(manager.db.count("knowledge_enum_registry"), expected)
        row = manager.db.fetchone(
            "SELECT COUNT(*) FROM knowledge_enum_registry WHERE enum_name='KnowledgeStatus'"
        )
        self.assertEqual(int(row[0]), len(values(enums.KnowledgeStatus)))

    def test_manifest_written(self):
        manager = self.ready()
        self.assertTrue(os.path.isfile(manager.manifest_path))
        self.assertFalse(os.path.exists(manager.manifest_path + ".tmp"))
        payload = json.load(open(manager.manifest_path, encoding="utf-8"))
        self.assertEqual(payload["app"], "AKC")
        self.assertEqual(payload["schema_version"], migmod.HEAD_VERSION)
        self.assertEqual(payload["time_unit"], "unix_ms_utc")
        self.assertEqual(payload["db"]["tables"], len(schema.TABLES))
        self.assertEqual(payload["migrations"][0]["version"], 1)
        self.assertGreater(payload["created_at"], 0)

    def test_paths_sit_under_plugin_data(self):
        path = resolve_db_path(self.root)
        self.assertTrue(path.endswith(os.path.join("plugin_data", kdb.DEFAULT_DIR_NAME, "knowledge.db")))
        self.assertEqual(kdb.LAYOUT_SUBDIRS, ("attachments", "backups", "exports"))


class RestartTest(ManagerCase):
    def test_second_start_reuses_database(self):
        first = self.ready()
        first.db.insert("knowledge_entries", entry_row())
        first.db.insert("knowledge_sources", new_source_row("private_chat", origin_id="m-1"))
        self.assertEqual(first.db.count("knowledge_entries"), 1)
        enum_count = first.db.count("knowledge_enum_registry")
        first.close()

        second = self.ready()
        self.assertEqual(second.schema_version, migmod.HEAD_VERSION)
        self.assertEqual(second.db.count("knowledge_entries"), 1)
        self.assertEqual(second.db.count("knowledge_sources"), 1)
        self.assertEqual(second.db.count("knowledge_enum_registry"), enum_count)
        self.assertEqual(second.db.count("schema_migrations"), len(migmod.MIGRATIONS))

    def test_hot_reload_is_idempotent(self):
        manager = self.ready()
        before = manager.db.count("knowledge_enum_registry")
        version_before = manager.schema_version

        self.assertIs(manager.init(), KnowledgeDBState.READY)   # 同一个实例再 init 一次
        again = self.manager()                                   # 模拟热重载：新实例指向同一个库
        self.assertIs(again.init(), KnowledgeDBState.READY, again.errors)

        self.assertEqual(manager.db.count("knowledge_enum_registry"), before)
        self.assertEqual(again.db.count("knowledge_enum_registry"), before)
        self.assertEqual(again.schema_version, version_before)
        self.assertEqual(again.db.count("schema_migrations"), len(migmod.MIGRATIONS))
        present = set(again.db.table_names())
        self.assertEqual(sorted(set(schema.TABLES) - present), [])

    def test_concurrent_init_single_schema(self):
        threads = 6
        barrier = threading.Barrier(threads)
        results = []
        lock = threading.Lock()

        def boot(index):
            manager = KnowledgeManager(base_dir=self.root, logger=QuietLogger())
            try:
                barrier.wait(timeout=10)
                state = manager.init()
                with lock:
                    results.append((index, state, list(manager.errors)))
            finally:
                manager.close()

        workers = [threading.Thread(target=boot, args=(i,)) for i in range(threads)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=30)

        self.assertEqual(len(results), threads)
        for index, state, errors in results:
            self.assertIn(state, (KnowledgeDBState.READY, KnowledgeDBState.DEGRADED),
                          "线程 %d 初始化失败：%s" % (index, errors))

        manager = self.ready()
        self.assertEqual(manager.db.count("schema_migrations"), len(migmod.MIGRATIONS))
        expected = sum(len(values(enum_cls)) for _, enum_cls in ENUM_REGISTRY)
        self.assertEqual(manager.db.count("knowledge_enum_registry"), expected)
        present = set(manager.db.table_names())
        self.assertEqual(sorted(set(schema.TABLES) - present), [])


class ConstraintTest(ManagerCase):
    def test_illegal_enum_rejected_by_check(self):
        manager = self.ready()
        cases = (
            ("category", "nonsense"),
            ("status", "zombie"),
            ("source_type", "gossip"),
            ("verification_level", "verified"),
            ("scope_type", "everyone"),
            ("protection", "public"),
            ("authority", "nobody"),
        )
        for column, bad in cases:
            with self.subTest(column=column):
                with self.assertRaises(sqlite3.IntegrityError):
                    manager.db.insert("knowledge_entries", entry_row(**{column: bad}))

    def test_model_rejects_illegal_enum_earlier(self):
        with self.assertRaises(ValueError):
            KnowledgeEntry("内容", category="nonsense")
        with self.assertRaises(ValueError):
            KnowledgeEntry("内容", status="zombie")
        with self.assertRaises(ValueError):
            KnowledgeEntry("   ")   # 空内容也不该进库

    def test_confidence_and_version_bounds(self):
        manager = self.ready()
        with self.assertRaises(sqlite3.IntegrityError):
            manager.db.insert("knowledge_entries", entry_row(confidence=1.5))
        with self.assertRaises(sqlite3.IntegrityError):
            manager.db.insert("knowledge_entries", entry_row(version=0))

    def test_timestamps_are_unix_ms_utc(self):
        now = kdb.now_ms()
        self.assertIsInstance(now, int)
        self.assertGreater(now, 1_500_000_000_000)          # 毫秒，不是秒
        self.assertLessEqual(abs(int(time.time() * 1000) - now), 5000)

        row = entry_row()
        for field in ("created_at", "updated_at", "learned_at"):
            self.assertIsInstance(row[field], int)
            self.assertGreater(row[field], 0)
        self.assertIsNone(row["verified_at"])
        self.assertIsNone(row["expires_at"])

        manager = self.ready()
        manager.db.insert("knowledge_entries", row)          # 合法时间戳可入库
        with self.assertRaises(sqlite3.IntegrityError):
            manager.db.insert("knowledge_entries", entry_row(created_at=0))
        with self.assertRaises(sqlite3.IntegrityError):
            manager.db.insert("knowledge_entries", entry_row(updated_at=0))

    def test_foreign_keys_are_enforced(self):
        manager = self.ready()
        orphan_version = {
            "id": "v-1",
            "knowledge_id": "missing-knowledge",
            "version": 1,
            "operation": "create",
            "changed_at": kdb.now_ms(),
        }
        with self.assertRaises(sqlite3.IntegrityError):
            manager.db.insert("knowledge_versions", orphan_version)

        entry = KnowledgeEntry("被引用的知识")
        manager.db.insert("knowledge_entries", entry.as_row())
        relation = {
            "id": "r-1",
            "source_knowledge_id": entry.id,
            "target_knowledge_id": entry.id,     # 自指也不行
            "relation_type": "related_to",
            "created_at": kdb.now_ms(),
        }
        with self.assertRaises(sqlite3.IntegrityError):
            manager.db.insert("knowledge_relations", relation)

    def test_source_reference_survives(self):
        manager = self.ready()
        source = new_source_row("world_reference", origin_id="org_zhinao", name="智慧幻方")
        manager.db.insert("knowledge_sources", source)
        entry = KnowledgeEntry("集团总部在京都", category="world", source_type="world_reference",
                               source_id=source["id"], authority="external")
        manager.db.insert("knowledge_entries", entry.as_row())
        row = manager.db.fetchone(
            "SELECT e.authority, s.source_type, s.authority FROM knowledge_entries e "
            "JOIN knowledge_sources s ON s.id = e.source_id WHERE e.id = ?", (entry.id,))
        self.assertEqual(row["source_type"], "world_reference")
        self.assertEqual(row["authority"], "external")


class FailureProtectionTest(ManagerCase):
    def test_corrupt_file_is_not_overwritten(self):
        path = resolve_db_path(self.root)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        garbage = b"definitely not a sqlite database" * 40
        with open(path, "wb") as handle:
            handle.write(garbage)

        manager = self.manager()
        state = manager.init()
        self.assertIs(state, KnowledgeDBState.FAILED)
        self.assertTrue(manager.errors)
        self.assertIn("不是有效的 SQLite", " ".join(manager.errors))
        with open(path, "rb") as handle:
            self.assertEqual(handle.read(), garbage, "初始化失败不得改写旧文件")
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(path), "manifest.json")))

    def test_empty_file_is_treated_as_new(self):
        path = resolve_db_path(self.root)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        open(path, "wb").close()
        manager = self.manager()
        self.assertIs(manager.init(), KnowledgeDBState.READY, manager.errors)
        self.assertEqual(manager.schema_version, migmod.HEAD_VERSION)

    def test_wal_unavailable_marks_degraded_not_failed(self):
        with mock.patch.object(kdb.KnowledgeDB, "journal_mode", return_value="delete"):
            manager = self.manager()
            state = manager.init()
        self.assertIs(state, KnowledgeDBState.DEGRADED)
        self.assertTrue(manager.ready)
        self.assertIn("journal_mode=delete", " ".join(manager.degraded))
        self.assertIs(manager.state, KnowledgeDBState.DEGRADED)


if __name__ == "__main__":
    unittest.main(verbosity=2)
