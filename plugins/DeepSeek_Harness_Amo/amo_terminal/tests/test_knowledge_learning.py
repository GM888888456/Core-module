# -*- coding: utf-8 -*-
"""AKC P3 · 学习引擎测试：规则闸门、去重、冲突、失败隔离、重试上限。"""

from __future__ import annotations

import os
import shutil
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
    KnowledgeManager,
    KnowledgeService,
    LearningEngine,
    LearningScheduler,
    RetryPolicy,
)
from amo_core.knowledge import classifier, conflict_resolver, deduplicator

WAL = "SQLite 的 WAL 模式允许读写并发进行，写入不会阻塞读取"
WAL_PERIOD = "SQLite 的 WAL 模式允许读写并发进行，写入不会阻塞读取。"
OTHER = "数据库事务可以保证一组写入要么全成功要么全失败"
V48 = "AstrBot 当前版本是 4.8，插件数据放在 plugin_data 下"
V49 = "AstrBot 当前版本是 4.9，插件数据放在 plugin_data 下"
PERSON = "他今天去公司加班了，晚上十点才回家"
SCIENCE = "维生素 D 与骨密度有关，临床试验剂量每天 800 IU"


class QuietLogger:
    def __getattr__(self, name):
        return lambda *args, **kwargs: None


class RuleTest(unittest.TestCase):
    def test_person_facts_are_blocked_before_anything_else(self):
        for text in (PERSON, "我明天要去面试，有点紧张", "她家猫生病了，带去看医生了"):
            with self.subTest(text=text):
                self.assertEqual(classifier.reject_reason(text), "person_fact")

    def test_material_sources_relax_the_person_gate(self):
        # 医疗/科研材料里带「临床试验」不该被当成人物事实
        self.assertEqual(classifier.reject_reason(SCIENCE), "")
        prefixed = "他说临床试验剂量每天 800 IU，用于评估骨密度"
        self.assertEqual(classifier.reject_reason(prefixed, "document"), "")
        self.assertEqual(classifier.reject_reason(prefixed, "private_chat"), "person_fact")

    def test_short_question_greeting_and_world_reference(self):
        self.assertEqual(classifier.reject_reason("在吗"), "too_short")
        self.assertEqual(classifier.reject_reason("你知道 WAL 是什么吗？"), "question")
        self.assertEqual(classifier.reject_reason(WAL, "world_reference"), "world_reference")
        self.assertEqual(classifier.reject_reason("哈哈哈哈"), "too_short")

    def test_classification_and_topic(self):
        info = classifier.classify(WAL)
        self.assertEqual(info["category"], "technical")
        self.assertEqual(info["topic"], "sqlite")
        self.assertGreaterEqual(info["confidence"], 0.3)
        self.assertLessEqual(info["confidence"], 0.75)
        self.assertEqual(classifier.classify(SCIENCE)["category"], "science")
        self.assertEqual(classifier.infer_topic(OTHER), "数据库事务")
        self.assertEqual(classifier.infer_topic("SQLite 支持 FTS5 全文检索"), "sqlite")


class DedupeTest(unittest.TestCase):
    def test_real_sentences(self):
        rows = [{"content": WAL}]
        self.assertEqual(deduplicator.decide(rows, WAL_PERIOD)["verdict"], "supplement")
        self.assertEqual(deduplicator.decide(rows, OTHER)["verdict"], "new")

    def test_thresholds(self):
        rows = [{"id": "x", "content": WAL}]
        with mock.patch.object(deduplicator, "similarity", return_value=0.95):
            self.assertEqual(deduplicator.decide(rows, "任意")["verdict"], "supplement")
        with mock.patch.object(deduplicator, "similarity", return_value=0.80):
            self.assertEqual(deduplicator.decide(rows, "任意")["verdict"], "similar")
        with mock.patch.object(deduplicator, "similarity", return_value=0.50):
            self.assertEqual(deduplicator.decide(rows, "任意")["verdict"], "new")

    def test_similarity_is_symmetric_and_bounded(self):
        self.assertEqual(deduplicator.similarity(WAL, WAL), 1.0)
        self.assertEqual(deduplicator.similarity(WAL, ""), 0.0)
        self.assertAlmostEqual(deduplicator.similarity(WAL, OTHER),
                               deduplicator.similarity(OTHER, WAL), places=6)


class ConflictTest(unittest.TestCase):
    def test_version_numbers_differ(self):
        found = conflict_resolver.detect(V49, [{"id": "old", "content": V48}])
        self.assertEqual(found["kind"], "value_conflict")
        self.assertIn("4.8", found["detail"])
        self.assertIn("4.9", found["detail"])

    def test_negation_flip(self):
        with mock.patch.object(conflict_resolver, "similarity", return_value=0.85):
            found = conflict_resolver.detect(
                "WAL 模式不支持并发写入", [{"id": "old", "content": "WAL 模式支持并发写入"}])
        self.assertEqual(found["kind"], "value_conflict")
        self.assertIn("否定", found["detail"])

    def test_unrelated_is_not_conflict(self):
        self.assertEqual(conflict_resolver.detect(OTHER, [{"id": "x", "content": WAL}]), {})
        # 相似但数字一样：不是冲突
        self.assertEqual(
            conflict_resolver.detect(V48.replace("插件", "扩展"), [{"content": V48}]), {})


class EngineCase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="amo-akc-learn-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.manager = KnowledgeManager(base_dir=self.root, logger=QuietLogger())
        self.assertIs(self.manager.init(), KnowledgeDBState.READY, self.manager.errors)
        self.addCleanup(self.manager.close)
        self.service = KnowledgeService(self.manager)
        self.engine = LearningEngine(self.service, logger=QuietLogger())

    def source(self, kind="tool"):
        return {"source_type": kind, "origin_id": "origin-1", "name": "测试"}

    def count(self, table):
        return self.manager.db.count(table)


class EngineTest(EngineCase):
    def test_adds_knowledge_with_classification(self):
        result = self.engine.consider(WAL, source=self.source(), scope_type="global")
        self.assertEqual(result["status"], "added")
        self.assertEqual(result["category"], "technical")

        entry = self.service.get(result["id"])
        self.assertEqual(entry["status"], "unverified")
        self.assertEqual(entry["verification_level"], "single_source")
        self.assertEqual(entry["topic"], "sqlite")
        self.assertEqual(entry["scope_type"], "global")

    def test_person_fact_is_skipped_and_logged(self):
        result = self.engine.consider(PERSON, source=self.source("private_chat"),
                                      scope_type="private", scope_id="u1")
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(result["reason"], "person_fact")
        self.assertEqual(self.count("knowledge_entries"), 0)
        events = self.manager.db.fetchall(
            "SELECT result, reason FROM learning_events WHERE event_type='skip'")
        self.assertEqual(events[0]["result"], "person_fact")

    def test_short_text_never_reaches_the_database(self):
        result = self.engine.consider("在吗")
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(self.count("knowledge_entries"), 0)

    def test_identical_content_goes_through_hash_dedupe(self):
        first = self.engine.consider(WAL, source=self.source())
        second = self.engine.consider(WAL, source=self.source("group_chat"))
        self.assertEqual(second["status"], "duplicate")
        self.assertEqual(second["id"], first["id"])
        self.assertEqual(self.count("knowledge_entries"), 1)
        self.assertEqual(len(self.service.sources(first["id"])), 2)

    def test_paraphrase_only_attaches_source(self):
        first = self.engine.consider(WAL, source=self.source())
        second = self.engine.consider(WAL_PERIOD, source=self.source("document"))
        self.assertEqual(second["status"], "attached")
        self.assertEqual(self.count("knowledge_entries"), 1)
        entry = self.service.get(first["id"])
        self.assertEqual(entry["verification_level"], "multi_source")
        self.assertEqual(len(self.service.sources(first["id"])), 2)

    def test_similar_text_creates_relation(self):
        first = self.engine.consider(WAL, source=self.source())
        with mock.patch.object(deduplicator, "decide",
                               return_value={"verdict": "similar",
                                             "match": self.service.get(first["id"]),
                                             "score": 0.8}):
            second = self.engine.consider(OTHER, source=self.source())
        self.assertEqual(second["status"], "similar")
        self.assertEqual(self.count("knowledge_entries"), 2)
        relations = self.service.relations(second["id"])
        self.assertEqual(relations[0]["relation_type"], "similar_to")

    def test_conflict_keeps_both_and_marks_new_one(self):
        old = self.engine.consider(V48, source=self.source())
        new = self.engine.consider(V49, source=self.source())
        self.assertEqual(new["status"], "conflict")
        self.assertEqual(self.count("knowledge_entries"), 2)

        old_entry = self.service.get(old["id"])
        new_entry = self.service.get(new["id"])
        self.assertEqual(old_entry["content"], V48)          # 旧的一个字不改
        self.assertEqual(old_entry["status"], "unverified")
        self.assertEqual(new_entry["status"], "conflicted")

        conflicts = self.manager.db.fetchall(
            "SELECT status, conflict_type, knowledge_id, other_knowledge_id "
            "FROM knowledge_conflicts")
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0]["status"], "open")
        self.assertEqual(conflicts[0]["knowledge_id"], new["id"])
        self.assertEqual(conflicts[0]["other_knowledge_id"], old["id"])
        self.assertEqual(self.service.relations(new["id"])[0]["relation_type"], "contradicts")

    def test_world_reference_text_is_never_copied(self):
        result = self.engine.consider("智慧幻方科技集团总部在京都", source={
            "source_type": "world_reference", "origin_id": "org_zhinao"})
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(result["reason"], "world_reference")
        self.assertEqual(self.count("knowledge_entries"), 0)

    def test_failure_is_contained_and_logged(self):
        with mock.patch.object(self.service, "add", side_effect=RuntimeError("磁盘满了")):
            result = self.engine.consider_safe(WAL, source=self.source())
        self.assertEqual(result["status"], "failed")
        self.assertEqual(self.count("knowledge_entries"), 0)
        events = self.manager.db.fetchall(
            "SELECT result, reason FROM learning_events WHERE event_type='fail'")
        self.assertEqual(events[0]["result"], "RuntimeError")

    def test_batch_summary_counts(self):
        summary = self.engine.consider_batch(
            [WAL, OTHER, PERSON, "在吗"], source=self.source("private_chat"),
            scope_type="private", scope_id="u1")
        self.assertEqual(summary["total"], 4)
        self.assertEqual(summary["added"], 2)
        self.assertEqual(summary["skipped"], 2)

    def test_explain_does_not_write(self):
        info = self.engine.explain(PERSON)
        self.assertFalse(info["accepted"])
        self.assertEqual(info["reason"], "person_fact")
        self.assertEqual(self.count("knowledge_entries"), 0)
        self.assertEqual(self.count("learning_events"), 0)


class FakeEngine:
    def __init__(self, fail=False, result=None):
        self.fail = fail
        self.calls = 0
        self.result = result or {"status": "added", "id": "x"}

    def consider(self, item, **kwargs):
        self.calls += 1
        if self.fail:
            raise RuntimeError("模型超时")
        return dict(self.result)


class SchedulerTest(EngineCase):
    def test_success_task_is_closed(self):
        scheduler = LearningScheduler(self.service, self.engine, logger=QuietLogger())
        task_id = scheduler.enqueue({"content": WAL, "source_type": "tool"})
        self.assertEqual(scheduler.pending(), 1)
        summary = scheduler.run()
        self.assertEqual(summary["done"], 1)
        self.assertEqual(scheduler.pending(), 0)
        row = self.manager.db.fetchone(
            "SELECT status, attempts, progress FROM learning_tasks WHERE id = ?", (task_id,))
        self.assertEqual(row["status"], "done")
        self.assertEqual(int(row["attempts"]), 1)
        self.assertEqual(float(row["progress"]), 1.0)
        self.assertEqual(self.count("knowledge_entries"), 1)

    def test_failure_retries_then_gives_up(self):
        engine = FakeEngine(fail=True)
        scheduler = LearningScheduler(self.service, engine, logger=QuietLogger(),
                                      policy=RetryPolicy(max_attempts=2, batch=5))
        task_id = scheduler.enqueue({"content": WAL, "source_type": "tool"})
        first = scheduler.run()
        self.assertEqual(first["failed"], 1)
        self.assertEqual(scheduler.pending(), 1)         # 还能再试一次

        second = scheduler.run()
        self.assertEqual(second["exhausted"], 1)
        self.assertEqual(scheduler.pending(), 0)         # 到上限，不再取
        row = self.manager.db.fetchone(
            "SELECT status, attempts, last_error FROM learning_tasks WHERE id = ?", (task_id,))
        self.assertEqual(row["status"], "failed")
        self.assertEqual(int(row["attempts"]), 2)
        self.assertIn("模型超时", row["last_error"])
        self.assertTrue(self.manager.db.fetchall(
            "SELECT id FROM learning_events WHERE event_type='retry' AND result='exhausted'"))

    def test_items_survive_restart(self):
        scheduler = LearningScheduler(self.service, FakeEngine(fail=True),
                                      logger=QuietLogger())
        scheduler.enqueue({"content": WAL})
        # 新进程：换一个 service/engine，任务仍在库里
        fresh_scheduler = LearningScheduler(
            KnowledgeService(self.manager), self.engine, logger=QuietLogger())
        self.assertEqual(fresh_scheduler.pending(), 1)
        self.assertEqual(fresh_scheduler.run()["done"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
