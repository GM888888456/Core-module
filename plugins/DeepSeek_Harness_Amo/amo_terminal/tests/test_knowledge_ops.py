# -*- coding: utf-8 -*-
"""AKC P6 · 运维测试：备份、清理、恢复、导出、CLI。"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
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
    ValidationError,
)
from amo_core.knowledge import backup as backup_mod
from amo_core.knowledge import cli


class QuietLogger:
    def __getattr__(self, name):
        return lambda *args, **kwargs: None


class OpsCase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="amo-akc-ops-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.manager = KnowledgeManager(base_dir=self.root, logger=QuietLogger())
        self.assertIs(self.manager.init(), KnowledgeDBState.READY, self.manager.errors)
        self.addCleanup(self.manager.close)
        self.service = KnowledgeService(self.manager)

    def add(self, content="SQLite 的 WAL 模式允许读写并发进行，写入不会阻塞读取"):
        return self.service.add(KnowledgeEntry(content, category="technical"),
                                source={"source_type": "tool", "origin_id": "o1"})


class BackupTest(OpsCase):
    def test_create_list_and_integrity(self):
        path = backup_mod.create(self.manager, tag="unit")
        self.assertTrue(os.path.isfile(path))
        items = backup_mod.list_backups(self.manager)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["name"], os.path.basename(path))
        self.assertGreater(items[0]["bytes"], 0)

    def test_prune_keeps_newest_and_ignores_foreign_files(self):
        for _ in range(4):
            backup_mod.create(self.manager, tag="roll")
        foreign = os.path.join(self.manager.data_dir, "backups", "notes.txt")
        with open(foreign, "w", encoding="utf-8") as handle:
            handle.write("别删我")

        dry = backup_mod.prune(self.manager, keep=2, dry_run=True)
        self.assertEqual(len(dry), 2)
        self.assertEqual(len(backup_mod.list_backups(self.manager)), 4)   # 试运行不删

        removed = backup_mod.prune(self.manager, keep=2)
        self.assertEqual(len(removed), 2)
        self.assertEqual(len(backup_mod.list_backups(self.manager)), 2)
        self.assertTrue(os.path.isfile(foreign), "备份清理不能碰其它文件")

    def test_restore_requires_confirmation(self):
        path = backup_mod.create(self.manager, tag="before")
        with self.assertRaises(ValidationError):
            backup_mod.restore(self.manager, path)

    def test_restore_brings_data_back_and_makes_safety_backup(self):
        first = self.add()
        path = backup_mod.create(self.manager, tag="snapshot")

        self.service.revise(first["id"], "改过的内容：WAL 模式确实允许并发读")
        self.assertEqual(len(self.service.search("WAL")["items"]), 1)

        result = backup_mod.restore(self.manager, path, allow_overwrite=True)
        self.assertTrue(result["ok"])
        self.assertTrue(os.path.isfile(result["safety_backup"]))
        self.assertEqual(result["integrity"], "ok")

        entry = self.service.get(first["id"])
        self.assertIn("并发进行", entry["content"])      # 回到备份时的版本
        self.assertEqual(entry["version"], 1)


class ExportTest(OpsCase):
    def test_export_contains_entries_and_sources(self):
        self.add()
        out = cli.export_json(self.manager)
        self.assertTrue(out["ok"])
        self.assertTrue(os.path.isfile(out["path"]))
        payload = json.load(open(out["path"], encoding="utf-8"))
        self.assertEqual(payload["app"], "AKC")
        self.assertEqual(len(payload["entries"]), 1)
        self.assertEqual(len(payload["sources"]), 1)
        self.assertIn("stats", payload)
        self.assertNotIn("tables", payload["stats"])


class CliTest(unittest.TestCase):
    def test_stats_health_backup_export_cycle(self):
        root = tempfile.mkdtemp(prefix="amo-akc-cli-")
        self.addCleanup(shutil.rmtree, root, True)

        stats = cli.run_command("stats", base=root)
        self.assertTrue(stats["ok"])
        self.assertEqual(stats["stats"]["total"], 0)

        health = cli.run_command("health", base=root)
        self.assertTrue(health["ok"])
        self.assertEqual(health["health"]["integrity"], "ok")

        made = cli.run_command("backup", base=root, tag="cli")
        self.assertTrue(made["ok"])
        self.assertTrue(os.path.isfile(made["path"]))

        listed = cli.run_command("backups", base=root)
        self.assertEqual(len(listed["items"]), 1)

        exported = cli.run_command("export", base=root)
        self.assertTrue(exported["ok"])
        self.assertTrue(os.path.isfile(exported["path"]))

        pruned = cli.run_command("prune", base=root, keep=1)
        self.assertEqual(pruned["removed"], [])

    def test_restore_without_yes_is_refused(self):
        root = tempfile.mkdtemp(prefix="amo-akc-cli2-")
        self.addCleanup(shutil.rmtree, root, True)
        made = cli.run_command("backup", base=root)
        refused = cli.run_command("restore", base=root, file=made["path"])
        self.assertFalse(refused["ok"])
        self.assertIn("allow_overwrite", refused["error"])

    def test_unknown_command(self):
        root = tempfile.mkdtemp(prefix="amo-akc-cli3-")
        self.addCleanup(shutil.rmtree, root, True)
        out = cli.run_command("nonsense", base=root)
        self.assertFalse(out["ok"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
