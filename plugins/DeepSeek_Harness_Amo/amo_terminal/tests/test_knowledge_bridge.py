# -*- coding: utf-8 -*-
"""AKC P3 · 旁路桥测试：默认关、排队不阻塞、失败不外溢、作用域映射。"""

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

from amo_core import knowledge_bridge as kb
from amo_core.knowledge import KnowledgeDBState, KnowledgeManager
from amo_core.memory_ops import MemoryOpsMixin

WAL = "SQLite 的 WAL 模式允许读写并发进行，写入不会阻塞读取"
PERSON = "他今天去公司加班了，晚上十点才回家"


class FakePlugin:
    def __init__(self, enabled=None, raises=False):
        self.enabled_value = enabled
        self.raises = raises

    def cfg_bool(self, key, default=None):
        if self.raises:
            raise RuntimeError("这个宿主没有配置系统")
        return default if self.enabled_value is None else self.enabled_value


class BridgeCase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="amo-akc-bridge-")
        self.addCleanup(shutil.rmtree, self.root, True)
        kb.reset()
        self.addCleanup(kb.reset)

    def bridge(self, plugin=None, **kwargs):
        kwargs.setdefault("base_dir", self.root)
        return kb.configure(plugin=plugin if plugin is not None else FakePlugin(True), **kwargs)

    def data_dir(self):
        return os.path.join(self.root, "plugin_data", "Astrbot_Amo_knowledge")


class SwitchTest(BridgeCase):
    def test_on_by_default_when_key_is_missing(self):
        """开关默认开：宿主没配过这一项也应该学（配置项默认值就是 true）。"""
        bridge = self.bridge(plugin=FakePlugin(None))
        self.assertTrue(bridge.enabled())
        self.assertTrue(bridge.observe({"content": WAL}))
        self.assertTrue(bridge.flush(5.0))
        self.assertEqual(bridge.counters["added"], 1)

    def test_explicit_disable_stops_writes(self):
        bridge = self.bridge(plugin=FakePlugin(False))
        self.assertFalse(bridge.enabled())
        self.assertFalse(bridge.observe({"content": WAL}))
        self.assertFalse(os.path.exists(self.data_dir()))

    def test_disabled_when_host_has_no_config_system(self):
        bridge = self.bridge(plugin=FakePlugin(raises=True))
        self.assertFalse(bridge.enabled())
        self.assertFalse(bridge.observe({"content": WAL}))

    def test_env_switch_enables_for_manual_check(self):
        bridge = self.bridge(plugin=FakePlugin(None))
        with mock.patch.dict(os.environ, {"AMO_KNOWLEDGE": "1"}, clear=False):
            self.assertTrue(bridge.enabled())

    def test_explicit_disable_wins(self):
        bridge = self.bridge(plugin=FakePlugin(True), enabled=False)
        self.assertFalse(bridge.enabled())


class LearningTest(BridgeCase):
    def test_learns_one_sentence_into_the_right_scope(self):
        bridge = self.bridge()
        self.assertTrue(bridge.observe({"content": WAL, "kind": "fact",
                                        "uid": "u1", "scope": "private"}))
        self.assertTrue(bridge.flush(5.0), "worker 没有在超时内处理完")
        self.assertEqual(bridge.counters["added"], 1)

        service = bridge._service
        self.assertIsNotNone(service)
        result = service.search(limit=5)
        self.assertEqual(result["total"], 1)
        entry = result["items"][0]
        self.assertEqual(entry["scope_type"], "private")
        self.assertEqual(entry["scope_id"], "u1")
        self.assertEqual(entry["category"], "technical")
        sources = service.sources(entry["id"])
        self.assertEqual(sources[0]["source_type"], "private_chat")

    def test_group_scope_is_preserved(self):
        bridge = self.bridge()
        bridge.observe({"content": WAL, "uid": "u1", "scope": "group", "group_id": "g9"})
        self.assertTrue(bridge.flush(5.0))
        entry = bridge._service.search(limit=1)["items"][0]
        self.assertEqual(entry["scope_type"], "group")
        self.assertEqual(entry["scope_id"], "g9")

    def test_person_fact_is_dropped_by_rules(self):
        bridge = self.bridge()
        bridge.observe({"content": PERSON, "uid": "u1", "scope": "private"})
        self.assertTrue(bridge.flush(5.0))
        self.assertEqual(bridge.counters["skipped"], 1)
        self.assertEqual(bridge._service.search(limit=5)["total"], 0)

    def test_broken_database_disables_the_bridge_without_raising(self):
        bridge = self.bridge()
        with mock.patch.object(KnowledgeManager, "init",
                               return_value=KnowledgeDBState.FAILED):
            self.assertTrue(bridge.observe({"content": WAL}))
            self.assertTrue(bridge.flush(5.0))
        self.assertEqual(bridge.counters["failed"], 1)
        self.assertFalse(bridge.observe({"content": WAL}))   # broken 之后直接拒收

    def test_batch_overflow_is_reported_not_fatal(self):
        bridge = self.bridge()
        bridge._queue = kb.queue.Queue(maxsize=1)
        bridge._queue.put({"content": "占位", "uid": "u1"})
        # 不启动 worker：否则它立刻把占位取走，队列又不满了，测不到丢弃分支
        with mock.patch.object(bridge, "_ensure_worker", return_value=None):
            self.assertFalse(bridge.observe({"content": WAL}))
        self.assertEqual(bridge.counters["dropped"], 1)


class HookTest(BridgeCase):
    def test_observe_memory_never_raises(self):
        self.assertFalse(kb.observe_memory(object(), {"content": WAL}))
        self.assertFalse(kb.observe_memory(FakePlugin(raises=True), {"content": WAL}))
        self.assertFalse(kb.observe_memory(FakePlugin(None), {"content": WAL}))

    def test_memory_ops_hook_is_silent(self):
        # 直接调混入方法：宿主没有配置系统时必须什么都不做、也不抛
        MemoryOpsMixin._knowledge_observe(object(), "u1", WAL)
        self.assertFalse(os.path.exists(self.data_dir()))

    def test_hook_enqueues_when_enabled(self):
        kb.configure(plugin=FakePlugin(True), base_dir=self.root)
        MemoryOpsMixin._knowledge_observe(FakePlugin(True), "u1", WAL)
        self.assertTrue(kb.flush(5.0))
        self.assertEqual(kb.get_bridge().counters["added"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
