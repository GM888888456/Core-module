# -*- coding: utf-8 -*-
"""AKC P1 · 迁移测试：成功、回滚、checksum、版本过高、迁移前备份。

重点不是「迁移能跑」，而是**迁移失败之后库还在、数据还在、版本没变**。
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
if PLUGIN not in sys.path:
    sys.path.insert(0, PLUGIN)

from amo_core.knowledge import database as kdb
from amo_core.knowledge import migrations as migmod
from amo_core.knowledge import schema
from amo_core.knowledge import (
    KnowledgeDBState,
    KnowledgeEntry,
    KnowledgeManager,
    Migration,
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


V1 = migmod.MIGRATIONS[0]
HEAD = migmod.HEAD_VERSION
NEXT = HEAD + 1
SAFE_NEXT = Migration(NEXT, "add_note_table",
                      ("CREATE TABLE IF NOT EXISTS note_extra (id TEXT PRIMARY KEY)",))
BROKEN_NEXT = Migration(NEXT, "broken", ("CREATE TABLE tmp_probe (id TEXT)",
                                         "INSERT INTO definitely_missing_table VALUES (1)"))
CHAIN = tuple(migmod.MIGRATIONS)
CHAIN_NEXT = CHAIN + (SAFE_NEXT,)


class MigrationCase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="amo-akc-mig-")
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
        self.assertIs(manager.init(), KnowledgeDBState.READY, manager.errors)
        return manager

    def backups(self):
        folder = os.path.join(self.root, "plugin_data", kdb.DEFAULT_DIR_NAME, "backups")
        return sorted(os.listdir(folder)) if os.path.isdir(folder) else []

    def entry(self):
        entry = KnowledgeEntry("AstrBot 的插件数据目录在 plugin_data/<插件名>/ 下")
        return entry


class VersionChainTest(unittest.TestCase):
    def test_head_matches_schema_version(self):
        self.assertEqual(migmod.HEAD_VERSION, schema.SCHEMA_VERSION)
        self.assertEqual(migmod.target_version(), schema.SCHEMA_VERSION)

    def test_chain_must_start_at_one_and_be_contiguous(self):
        with self.assertRaises(migmod.MigrationError):
            migmod.validate_chain(())
        with self.assertRaises(migmod.MigrationError):
            migmod.validate_chain((Migration(2, "skip", ("SELECT 1",)),))
        with self.assertRaises(migmod.MigrationError):
            migmod.validate_chain((Migration(1, "a", ("SELECT 1",)),
                                   Migration(1, "b", ("SELECT 1",))))
        with self.assertRaises(migmod.MigrationError):
            migmod.validate_chain((Migration(1, "a", ()),))

    def test_v1_checksum_is_frozen(self):
        """v1 从 P2 起冻结：想改结构只能加 v2，不能原地改（checksum 会立刻报红）。

        备注：P1 的 v1 没有这条锁定，P2 给 knowledge_sources 补 knowledge_id 时
        直接改了 v1——因为当时生产/测试都还没有任何 v1 库。从这条测试加上开始，
        这条口子关死。
        """
        self.assertEqual(migmod.checksum(V1), "0fa0f1ec1b32e9e34531a7f5dcb38785")

    def test_pending_returns_only_newer(self):
        chain = CHAIN_NEXT
        self.assertEqual([m.version for m in migmod.pending(0, chain)],
                         [m.version for m in chain])
        self.assertEqual([m.version for m in migmod.pending(HEAD, chain)], [NEXT])
        self.assertEqual([m.version for m in migmod.pending(NEXT, chain)], [])


class ApplyTest(MigrationCase):
    def test_v1_recorded(self):
        manager = self.ready()
        row = manager.db.fetchone(
            "SELECT version, name, checksum, applied_at, duration_ms FROM schema_migrations")
        self.assertEqual(int(row["version"]), 1)
        self.assertEqual(row["name"], "initial_schema")
        self.assertEqual(row["checksum"], migmod.checksum(V1))
        self.assertGreater(int(row["applied_at"]), 0)
        self.assertGreaterEqual(int(row["duration_ms"]), 0)
        self.assertEqual(manager.schema_version, HEAD)

    def test_next_migration_applies_on_existing_db(self):
        first = self.ready()
        first.db.insert("knowledge_entries", self.entry().as_row())
        first.close()

        second = self.ready(migrations=CHAIN_NEXT)
        self.assertEqual(second.schema_version, NEXT)
        self.assertIn("note_extra", second.db.table_names())
        self.assertEqual(second.db.count("knowledge_entries"), 1)   # 旧数据不动
        self.assertEqual(second.db.count("schema_migrations"), len(CHAIN_NEXT))

    def test_v1_database_upgrades_to_v2_with_fts_backfill(self):
        """老库（只有 v1）升级到 v2：数据不动，FTS 自动回填。"""
        first = self.ready(migrations=CHAIN[:1])          # 只跑 v1
        entry = self.entry()
        first.db.insert("knowledge_entries", entry.as_row())
        self.assertEqual(first.schema_version, 1)
        first.close()

        upgraded = self.ready()                            # 完整链（含 v2）
        self.assertEqual(upgraded.schema_version, HEAD)
        self.assertEqual(upgraded.db.count("knowledge_entries"), 1)
        self.assertEqual(int(upgraded.db.scalar(
            "SELECT COUNT(*) FROM knowledge_fts", (), 0) or 0), 1)
        self.assertEqual(upgraded.db.integrity_check(), "ok")

    def test_rolled_back_plugin_refuses_newer_db(self):
        manager = self.ready(migrations=CHAIN_NEXT)
        manager.db.insert("knowledge_entries", self.entry().as_row())
        manager.close()

        older = self.manager()          # 只有 v1 的「老版本插件」
        state = older.init()
        self.assertIs(state, KnowledgeDBState.FAILED)
        self.assertIn("高于本插件支持", " ".join(older.errors))
        self.assertEqual(older.schema_version, 0)   # 失败时版本号不外报
        # 数据没动：用 sqlite3 直接读（不经过 failed 状态的 manager）
        path = os.path.join(self.root, "plugin_data", kdb.DEFAULT_DIR_NAME, "knowledge.db")
        conn = sqlite3.connect(path)
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM knowledge_entries").fetchone()[0], 1)
        finally:
            conn.close()


class FailureTest(MigrationCase):
    def test_failed_migration_rolls_back_and_keeps_data(self):
        first = self.ready()
        entry = self.entry()
        first.db.insert("knowledge_entries", entry.as_row())
        first.close()

        broken = self.manager(migrations=CHAIN + (BROKEN_NEXT,))
        state = broken.init()
        self.assertIs(state, KnowledgeDBState.FAILED)
        self.assertTrue(broken.errors)

        # 半成品不能留下：DDL 也随事务回滚
        broken_path = os.path.join(self.root, "plugin_data", kdb.DEFAULT_DIR_NAME, "knowledge.db")
        conn = sqlite3.connect(broken_path)
        try:
            tables = {row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            versions = [row[0] for row in conn.execute(
                "SELECT version FROM schema_migrations ORDER BY version")]
            rows = conn.execute("SELECT id FROM knowledge_entries").fetchall()
            self.assertNotIn("tmp_probe", tables)
            core = {name for name in tables if not name.startswith("knowledge_fts")}
            self.assertEqual(core - {"sqlite_sequence"}, set(schema.TABLES),
                             "临时表不该残留")
            self.assertEqual(versions, [m.version for m in CHAIN])
            self.assertEqual([row[0] for row in rows], [entry.id])
        finally:
            conn.close()

        # 迁移前备份存在且可用
        backups = self.backups()
        self.assertTrue(backups, "有数据的库在迁移前必须先备份")
        probe = sqlite3.connect(os.path.join(
            self.root, "plugin_data", kdb.DEFAULT_DIR_NAME, "backups", backups[-1]))
        try:
            self.assertEqual(probe.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(probe.execute("SELECT COUNT(*) FROM knowledge_entries").fetchone()[0], 1)
        finally:
            probe.close()

        # 修好迁移后能继续前进，数据仍在
        fixed = self.ready(migrations=CHAIN_NEXT)
        self.assertEqual(fixed.schema_version, NEXT)
        self.assertEqual(fixed.db.count("knowledge_entries"), 1)

    def test_backup_failure_blocks_migration(self):
        first = self.ready()
        first.db.insert("knowledge_entries", self.entry().as_row())
        first.close()

        manager = self.manager(migrations=CHAIN_NEXT)
        with mock.patch.object(KnowledgeManager, "backup", side_effect=RuntimeError("磁盘满")):
            state = manager.init()
        self.assertIs(state, KnowledgeDBState.FAILED)
        self.assertIn("磁盘满", " ".join(manager.errors))

        path = os.path.join(self.root, "plugin_data", kdb.DEFAULT_DIR_NAME, "knowledge.db")
        conn = sqlite3.connect(path)
        try:
            self.assertEqual(
                conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0], HEAD)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM knowledge_entries").fetchone()[0], 1)
        finally:
            conn.close()

    def test_checksum_tampering_refused(self):
        manager = self.ready()
        manager.db.execute("UPDATE schema_migrations SET checksum='deadbeef' WHERE version=1")
        manager.close()

        again = self.manager()
        self.assertIs(again.init(), KnowledgeDBState.FAILED)
        self.assertIn("checksum", " ".join(again.errors))

    def test_unknown_applied_migration_refused(self):
        manager = self.ready(migrations=CHAIN_NEXT)
        manager.close()

        # 插件退回到只有 v1 的形态：库里多出一条代码不认识的迁移
        older = self.manager()
        self.assertIs(older.init(), KnowledgeDBState.FAILED)
        self.assertTrue(any("高于本插件支持" in item or "不认识" in item
                            for item in older.errors), older.errors)

    def test_no_backup_when_database_is_empty(self):
        manager = self.ready(migrations=CHAIN_NEXT)
        self.assertEqual(manager.schema_version, NEXT)
        self.assertEqual(self.backups(), [])


class BackupTest(MigrationCase):
    def test_backup_roundtrip(self):
        manager = self.ready()
        entry = self.entry()
        manager.db.insert("knowledge_entries", entry.as_row())

        path = manager.backup(tag="unit")
        self.assertTrue(os.path.isfile(path))
        self.assertIn(os.path.join("backups"), path)

        probe = sqlite3.connect(path)
        try:
            self.assertEqual(probe.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(
                probe.execute("SELECT id FROM knowledge_entries").fetchall(), [(entry.id,)])
            self.assertEqual(
                probe.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0],
                HEAD)
        finally:
            probe.close()

    def test_backup_captures_wal_content(self):
        manager = self.ready()
        entry = self.entry()
        manager.db.insert("knowledge_entries", entry.as_row())
        self.assertEqual(manager.db.journal_mode(), "wal")
        # 写入还在 WAL 里没 checkpoint，直接 cp 主库会丢这条；Backup API 不会
        path = manager.backup(tag="wal")
        probe = sqlite3.connect(path)
        try:
            self.assertEqual(probe.execute("SELECT COUNT(*) FROM knowledge_entries").fetchone()[0], 1)
        finally:
            probe.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
