# -*- coding: utf-8 -*-
"""AKC P2 · 统一 Knowledge API 测试。

覆盖：写入（含幂等/原子性）、作用域读写隔离、保护级别、版本追加、
验证/归档/恢复、按 id 取回与访问日志、条件检索、关联、统计。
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

from amo_core.knowledge import (
    KnowledgeDBState,
    KnowledgeEntry,
    KnowledgeManager,
    KnowledgeRepository,
    KnowledgeService,
    NotFound,
    ProtectionError,
    ScopeDenied,
    ValidationError,
    hash_content,
    new_source_row,
)

CONTENT = "SQLite 的 WAL 模式让读写不互相阻塞"
SOURCE = {"source_type": "code_repository", "origin_id": "repo-1", "name": "srvbox"}


class QuietLogger:
    def __init__(self):
        self.lines = []

    def _take(self, level):
        def record(message, *args, **kwargs):
            self.lines.append((level, str(message)))
        return record

    def __getattr__(self, name):
        return self._take(name)


class ServiceCase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="amo-akc-api-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.manager = KnowledgeManager(base_dir=self.root, logger=QuietLogger())
        self.assertIs(self.manager.init(), KnowledgeDBState.READY, self.manager.errors)
        self.addCleanup(self.manager.close)
        self.service = KnowledgeService(self.manager)

    # ── 小工具 ────────────────────────────────────────────────────
    def add(self, content=CONTENT, source=SOURCE, **kwargs):
        return self.service.add(KnowledgeEntry(content, **kwargs), source=source)

    def count(self, table):
        return self.manager.db.count(table)


class WriteTest(ServiceCase):
    def test_add_persists_entry_source_version_and_event(self):
        result = self.add()
        self.assertEqual(result["status"], "added")
        self.assertEqual(result["version"], 1)

        entry = self.service.get(result["id"])
        self.assertEqual(entry["content"], CONTENT)
        self.assertEqual(entry["content_hash"], hash_content(CONTENT))
        self.assertEqual(entry["status"], "candidate")
        self.assertEqual(entry["source_id"], result["source_id"])
        self.assertEqual(entry["version"], 1)

        sources = self.service.sources(result["id"])
        self.assertEqual(len(sources), 1)
        self.assertEqual(sources[0]["source_type"], "code_repository")
        self.assertEqual(sources[0]["origin_id"], "repo-1")
        self.assertEqual(sources[0]["knowledge_id"], result["id"])

        history = self.service.history(result["id"])
        self.assertEqual([row["version"] for row in history], [1])
        self.assertEqual(history[0]["operation"], "create")
        self.assertEqual(history[0]["new_content"], CONTENT)

        events = self.service.events(result["id"])
        self.assertEqual(events[0]["event_type"], "write")
        self.assertEqual(events[0]["result"], "added")

    def test_add_without_source(self):
        result = self.service.add(KnowledgeEntry(CONTENT))
        self.assertEqual(result["status"], "added")
        self.assertIsNone(result["source_id"])
        self.assertEqual(self.service.sources(result["id"]), [])

    def test_duplicate_attaches_source_and_bumps_verification(self):
        first = self.add()
        second = self.add(source={"source_type": "group_chat", "origin_id": "g-9"})

        self.assertEqual(second["status"], "duplicate")
        self.assertEqual(second["id"], first["id"])
        self.assertEqual(self.count("knowledge_entries"), 1)
        self.assertEqual(len(self.service.sources(first["id"])), 2)

        entry = self.service.get(first["id"])
        self.assertEqual(entry["verification_level"], "multi_source")
        self.assertEqual(entry["version"], 2)

        history = self.service.history(first["id"])
        self.assertEqual([row["version"] for row in history], [2, 1])
        self.assertIn("多来源一致", history[0]["reason"])

    def test_same_source_twice_does_not_bump_verification(self):
        first = self.add()
        self.add(source={"source_type": "code_repository", "origin_id": "repo-1"})
        entry = self.service.get(first["id"])
        self.assertEqual(entry["verification_level"], "none")

    def test_same_content_other_scope_is_separate(self):
        a = self.service.add(KnowledgeEntry(CONTENT, scope_type="group", scope_id="g1"),
                             source=SOURCE)
        b = self.service.add(KnowledgeEntry(CONTENT, scope_type="group", scope_id="g2"),
                             source=SOURCE)
        self.assertEqual(a["status"], "added")
        self.assertEqual(b["status"], "added")
        self.assertEqual(self.count("knowledge_entries"), 2)

    def test_add_is_atomic_across_tables(self):
        with mock.patch.object(KnowledgeRepository, "insert_version",
                               side_effect=RuntimeError("写版本失败")):
            with self.assertRaises(RuntimeError):
                self.service.add(KnowledgeEntry("这条不该留下"), source=SOURCE)
        self.assertEqual(self.count("knowledge_entries"), 0)
        self.assertEqual(self.count("knowledge_sources"), 0)

    def test_add_rejects_bad_source_type(self):
        with self.assertRaises(ValueError):
            self.service.add(KnowledgeEntry(CONTENT), source={"source_type": "gossip"})

    def test_add_ignores_caller_supplied_id_and_hash(self):
        entry = KnowledgeEntry(CONTENT, id="chosen-by-caller", content_hash="deadbeef")
        result = self.service.add(entry)
        stored = self.service.get(result["id"])
        self.assertNotEqual(stored["id"], "chosen-by-caller")
        self.assertEqual(stored["content_hash"], hash_content(CONTENT))


class ScopeTest(ServiceCase):
    def test_module_cannot_write_global(self):
        with self.assertRaises(ScopeDenied):
            self.service.add(KnowledgeEntry(CONTENT, scope_type="global"), caller="finance")

    def test_module_cannot_write_other_scope(self):
        with self.assertRaises(ScopeDenied):
            self.service.add(KnowledgeEntry(CONTENT, scope_type="module", scope_id="medical"),
                             caller="finance")

    def test_module_writes_its_own_scope(self):
        result = self.service.add(
            KnowledgeEntry("对公贷款利率按 LPR 上浮", scope_type="module", scope_id="finance"),
            caller="finance", source=SOURCE)
        self.assertEqual(result["status"], "added")
        # 终端是 owner，能看见
        self.assertTrue(self.service.get(result["id"]))

    def test_other_module_cannot_read_module_scope(self):
        result = self.service.add(
            KnowledgeEntry("医疗口径：门诊挂号费 50", scope_type="module", scope_id="medical"),
            caller="medical", source=SOURCE)
        with self.assertRaises(NotFound):
            self.service.get(result["id"], caller="finance")

    def test_global_is_visible_to_everyone(self):
        result = self.add()
        self.assertTrue(self.service.get(result["id"], caller="medical"))

    def test_group_scope_needs_grant(self):
        result = self.service.add(KnowledgeEntry(CONTENT, scope_type="group", scope_id="g1"),
                                  source=SOURCE)
        with self.assertRaises(NotFound):
            self.service.get(result["id"], caller="medical")
        seen = self.service.get(result["id"], caller="medical", grants=[("group", "g1")])
        self.assertEqual(seen["id"], result["id"])

    def test_search_respects_scope(self):
        self.service.add(KnowledgeEntry("群里的私事", scope_type="group", scope_id="g1"),
                         source=SOURCE)
        self.service.add(KnowledgeEntry("大家都知道的", scope_type="global"), source=SOURCE)

        medical = KnowledgeService(self.manager, caller="medical")
        result = medical.search("的")
        contents = [item["content"] for item in result["items"]]
        self.assertIn("大家都知道的", contents)
        self.assertNotIn("群里的私事", contents)

        granted = medical.search("的", grants=[("group", "g1")])
        self.assertIn("群里的私事", [item["content"] for item in granted["items"]])


class ProtectionTest(ServiceCase):
    def test_normal_entry_is_writable(self):
        result = self.add()
        out = self.service.update(result["id"], {"content": "改过的内容"})
        self.assertEqual(out["status"], "updated")

    def test_immutable_cannot_be_created_by_normal_write(self):
        with self.assertRaises(ProtectionError):
            self.service.add(KnowledgeEntry("她是沈心沫", protection="immutable"))

    def test_immutable_rejects_even_privileged_update(self):
        result = self.service.add(KnowledgeEntry("她是沈心沫", protection="immutable"),
                                  allow_protected=True)
        with self.assertRaises(ProtectionError):
            self.service.update(result["id"], {"content": "改掉人格"})
        with self.assertRaises(ProtectionError):
            self.service.update(result["id"], {"content": "改掉人格"}, allow_protected=True)
        with self.assertRaises(ProtectionError):
            self.service.revise(result["id"], "改掉人格", allow_protected=True)

    def test_protected_needs_explicit_entry(self):
        result = self.service.add(KnowledgeEntry("核心关系：他是我丈夫", protection="protected"),
                                  allow_protected=True)
        with self.assertRaises(ProtectionError):
            self.service.update(result["id"], {"summary": "普通学习改的"})
        out = self.service.update(result["id"], {"summary": "人工修订"}, allow_protected=True)
        self.assertEqual(out["status"], "updated")

    def test_external_authority_reference_is_readonly(self):
        world = new_source_row("world_reference", origin_id="org_zhinao", name="智慧幻方")
        result = self.service.add(
            KnowledgeEntry("集团总部在京都", category="world", source_type="world_reference",
                           authority="external", source_id=None),
            source=world, allow_protected=True)
        entry = self.service.get(result["id"])
        self.assertEqual(entry["authority"], "external")
        self.assertEqual(self.service.sources(result["id"])[0]["authority"], "external")
        with self.assertRaises(ProtectionError):
            self.service.update(result["id"], {"content": "总部搬去大阪"})


class VersionTest(ServiceCase):
    def test_update_appends_version_and_keeps_history(self):
        result = self.add()
        out = self.service.update(result["id"], {"content": "新内容", "title": "标题"})
        self.assertEqual(out["version"], 2)

        entry = self.service.get(result["id"])
        self.assertEqual(entry["content"], "新内容")
        self.assertEqual(entry["content_hash"], hash_content("新内容"))
        self.assertEqual(entry["title"], "标题")

        history = self.service.history(result["id"])
        self.assertEqual([row["version"] for row in history], [2, 1])
        self.assertEqual(history[0]["operation"], "revise")
        self.assertEqual(history[0]["old_content"], CONTENT)
        self.assertEqual(history[0]["new_content"], "新内容")

    def test_revise_records_reason_and_source(self):
        result = self.add()
        self.service.revise(result["id"], "第二版内容", reason="来源更正",
                            source={"source_type": "document", "origin_id": "doc-7"})
        history = self.service.history(result["id"])
        self.assertEqual(history[0]["operation"], "revise")
        self.assertEqual(history[0]["reason"], "来源更正")
        self.assertTrue(history[0]["source_id"])
        self.assertEqual(len(self.service.sources(result["id"])), 2)

    def test_verify_sets_level_and_timestamp(self):
        result = self.add()
        out = self.service.verify(result["id"], level="user_confirmed", evidence="他确认了")
        self.assertEqual(out["status"], "verified")

        entry = self.service.get(result["id"])
        self.assertEqual(entry["verification_level"], "user_confirmed")
        self.assertEqual(entry["status"], "active")
        self.assertGreater(entry["verified_at"], 0)

        history = self.service.history(result["id"])
        self.assertEqual(history[0]["operation"], "verify")
        events = self.service.events(result["id"])
        self.assertIn("verify", [event["event_type"] for event in events])

    def test_archive_and_restore(self):
        result = self.add()
        self.service.archive(result["id"], reason="过时了")
        self.assertEqual(self.service.get(result["id"])["status"], "archived")
        self.assertEqual(self.service.search()["total"], 0)      # 默认不返回归档

        self.service.restore(result["id"])
        self.assertEqual(self.service.get(result["id"])["status"], "active")
        operations = [row["operation"] for row in self.service.history(result["id"])]
        self.assertEqual(operations[:2], ["restore", "archive"])

    def test_update_rejects_unknown_or_scope_fields(self):
        result = self.add()
        for changes in ({"scope_id": "g2"}, {"id": "x"}, {"unknown": 1}):
            with self.subTest(changes=changes):
                with self.assertRaises(ValidationError):
                    self.service.update(result["id"], changes)

    def test_update_rejects_illegal_enum(self):
        result = self.add()
        with self.assertRaises(ValueError):
            self.service.update(result["id"], {"category": "nonsense"})

    def test_empty_content_rejected(self):
        result = self.add()
        with self.assertRaises(ValidationError):
            self.service.update(result["id"], {"content": "   "})
        with self.assertRaises(ValidationError):
            self.service.revise(result["id"], "")


class ReadTest(ServiceCase):
    def test_get_logs_access_and_touches_timestamp(self):
        result = self.add()
        self.service.get(result["id"])
        self.assertEqual(self.count("knowledge_access_logs"), 1)
        self.assertGreater(self.service.get(result["id"])["last_accessed_at"], 0)

    def test_get_unknown_raises_not_found(self):
        with self.assertRaises(NotFound):
            self.service.get("no-such-id")

    def test_deleted_entry_disappears(self):
        result = self.add()
        self.service.update(result["id"], {"status": "deleted"})
        with self.assertRaises(NotFound):
            self.service.get(result["id"])

    def test_search_filters_and_paging(self):
        sqlite_entry = self.add("SQLite 支持 FTS5", category="technical", topic="sqlite")
        self.add("维生素 D 与骨密度", category="science", topic="vitamin")

        by_keyword = self.service.search("FTS5")
        self.assertEqual(by_keyword["total"], 1)
        self.assertEqual(by_keyword["items"][0]["id"], sqlite_entry["id"])

        self.assertEqual(self.service.search(categories=["science"])["total"], 1)
        self.assertEqual(self.service.search(topic="sqlite")["total"], 1)
        self.assertEqual(self.service.search(ids=[sqlite_entry["id"]])["total"], 1)

        paged = self.service.search(limit=1, offset=0)
        self.assertEqual(len(paged["items"]), 1)
        self.assertEqual(paged["total"], 2)

        with self.assertRaises(ValidationError):
            self.service.search(nonsense=1)

    def test_expired_entries_are_hidden_by_default(self):
        result = self.service.add(KnowledgeEntry("临时行情：金价 780", category="general",
                                                 expires_at=1), source=SOURCE)
        self.assertEqual(self.service.search("金价")["total"], 0)
        self.assertEqual(self.service.search("金价", include_expired=True)["total"], 1)
        self.assertTrue(self.service.get(result["id"]))     # 按 id 取回仍然看得到

    def test_relate_and_list_relations(self):
        a = self.add("Python 3.12")
        b = self.add("SQLite 3.46", title="SQLite 3.46")
        created = self.service.relate(a["id"], b["id"], "depends_on", confidence=0.8)
        self.assertEqual(created["status"], "created")
        again = self.service.relate(a["id"], b["id"], "depends_on")
        self.assertEqual(again["status"], "exists")

        relations = self.service.relations(a["id"])
        self.assertEqual(len(relations), 1)
        self.assertEqual(relations[0]["relation_type"], "depends_on")
        self.assertEqual(relations[0]["target_title"], "SQLite 3.46")

        with self.assertRaises(ValidationError):
            self.service.relate(a["id"], a["id"], "related_to")
        with self.assertRaises(NotFound):
            self.service.relate(a["id"], "missing", "related_to")
        with self.assertRaises(ValueError):
            self.service.relate(a["id"], b["id"], "friends_with")

    def test_stats(self):
        self.add("SQLite 支持 FTS5", category="technical")
        self.add("维生素 D 与骨密度", category="science")
        stats = self.service.stats()
        self.assertEqual(stats["total"], 2)
        self.assertEqual(stats["by_category"]["technical"], 1)
        self.assertEqual(stats["by_category"]["science"], 1)
        self.assertEqual(stats["by_scope_type"]["global"], 2)
        self.assertEqual(stats["sources"], 2)
        self.assertEqual(stats["versions"], 2)
        self.assertEqual(stats["events"], 2)
        self.assertEqual(stats["conflicts_open"], 0)
        self.assertGreater(stats["db_bytes"], 0)


class AvailabilityTest(unittest.TestCase):
    def test_service_refuses_uninitialised_manager(self):
        root = tempfile.mkdtemp(prefix="amo-akc-na-")
        self.addCleanup(shutil.rmtree, root, True)
        manager = KnowledgeManager(base_dir=root, logger=QuietLogger())
        self.addCleanup(manager.close)
        from amo_core.knowledge import KnowledgeUnavailable

        with self.assertRaises(KnowledgeUnavailable):
            KnowledgeService(manager)


if __name__ == "__main__":
    unittest.main(verbosity=2)
