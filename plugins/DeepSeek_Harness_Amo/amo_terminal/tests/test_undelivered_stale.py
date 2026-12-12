# -*- coding: utf-8 -*-
"""补发队列（P001 / P007）：只补新鲜的、过期的丢掉、发送走闸门、失败留队。

纯逻辑（只依赖 kv），宿主机和容器都能跑：
    python -m pytest tests/test_undelivered_stale.py -q
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def load_undelivered():
    path = os.path.join(ROOT, "amo_core", "undelivered.py")
    spec = importlib.util.spec_from_file_location("amo_undelivered", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


U = load_undelivered()

UMO = "aiocqhttp:FriendMessage:1001"


class FakeDB:
    def __init__(self):
        self.kv = {}

    def kv_get(self, key, default=None):
        return self.kv.get(key, default)

    def kv_set(self, key, value):
        self.kv[key] = value
        return True


class FakeEvent:
    def __init__(self, umo=UMO, fail=False):
        self.unified_msg_origin = umo
        self.fail = fail
        self.sent = []

    async def send(self, message):
        if self.fail:
            raise RuntimeError("ApiNotAvailable")
        self.sent.append(message)


class FakeGate:
    def __init__(self, action="send", delay=0.0):
        self.action = action
        self.delay = delay
        self.decided = []
        self.marked = []

    def decide(self, umo, token, mention=False):
        self.decided.append((umo, token, mention))
        return self.action, self.delay

    def mark_sent(self, umo):
        self.marked.append(umo)


class FakePlugin:
    def __init__(self):
        self.db = FakeDB()
        self.marked = []

    def _mark_bot_initiated(self, umo):
        self.marked.append(umo)


class StaleTest(unittest.TestCase):
    def setUp(self):
        U._flush_lock = None          # 每个用例一个新事件循环，别复用绑定过的锁

    def test_old_item_is_not_offered(self):
        db = FakeDB()
        now = 100000.0
        U.enqueue(db, UMO, "昨晚那句", ts=now - U.MAX_AGE - 60)
        self.assertEqual(U.peek_for(db, UMO, now=now), [])
        self.assertEqual(len(U.stale_items(db, now=now)), 1)

    def test_fresh_item_is_offered(self):
        db = FakeDB()
        now = 100000.0
        U.enqueue(db, UMO, "刚到楼下", ts=now - 60)
        rows = U.peek_for(db, UMO, now=now)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["text"], "刚到楼下")

    def test_drop_stale_removes_only_old(self):
        db = FakeDB()
        now = 100000.0
        U.enqueue(db, UMO, "旧", ts=now - U.MAX_AGE - 60)
        U.enqueue(db, UMO, "新", ts=now - 30)
        self.assertEqual(U.drop_stale(db, now=now), 1)
        left = [row["text"] for row in db.kv_get(U.KV_KEY)]
        self.assertEqual(left, ["新"])

    def test_drop_stale_is_noop_when_all_fresh(self):
        db = FakeDB()
        now = 100000.0
        U.enqueue(db, UMO, "新", ts=now - 30)
        self.assertEqual(U.drop_stale(db, now=now), 0)

    def test_flush_never_sends_stale(self):
        plugin = FakePlugin()
        now = 100000.0
        U.enqueue(plugin.db, UMO, "昨晚十一点那句", ts=now - 6 * 3600)
        event = FakeEvent()
        sent = asyncio.run(U.flush(plugin, event, gate=FakeGate()))
        self.assertEqual(sent, 0)
        self.assertEqual(event.sent, [])
        self.assertFalse(plugin.db.kv_get(U.KV_KEY))     # 过期的已经从队列里清掉


class FlushTest(unittest.TestCase):
    def setUp(self):
        U._flush_lock = None

    def test_fresh_item_is_sent_once_and_acked(self):
        plugin = FakePlugin()
        U.enqueue(plugin.db, UMO, "我到楼下了")
        event, gate = FakeEvent(), FakeGate()
        sent = asyncio.run(U.flush(plugin, event, gate=gate))
        self.assertEqual(sent, 1)
        self.assertEqual(len(event.sent), 1)
        self.assertFalse(plugin.db.kv_get(U.KV_KEY))
        self.assertEqual(gate.marked, [UMO])

    def test_flush_marks_bot_initiated(self):
        plugin = FakePlugin()
        U.enqueue(plugin.db, UMO, "我到楼下了")
        asyncio.run(U.flush(plugin, FakeEvent(), gate=FakeGate()))
        self.assertEqual(plugin.marked, [UMO])

    def test_other_conversation_is_left_alone(self):
        plugin = FakePlugin()
        U.enqueue(plugin.db, "aiocqhttp:GroupMessage:9", "群里那句")
        event = FakeEvent()
        sent = asyncio.run(U.flush(plugin, event, gate=FakeGate()))
        self.assertEqual(sent, 0)
        self.assertEqual(len(plugin.db.kv_get(U.KV_KEY)), 1)

    def test_send_failure_keeps_item_for_retry(self):
        plugin = FakePlugin()
        U.enqueue(plugin.db, UMO, "我到楼下了")
        sent = asyncio.run(U.flush(plugin, FakeEvent(fail=True), gate=FakeGate()))
        self.assertEqual(sent, 0)
        rows = plugin.db.kv_get(U.KV_KEY)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["retry_count"], 1)
        self.assertGreater(rows[0]["next_retry_at"], 0)

    def test_backoff_blocks_immediate_retry(self):
        plugin = FakePlugin()
        U.enqueue(plugin.db, UMO, "我到楼下了")
        asyncio.run(U.flush(plugin, FakeEvent(fail=True), gate=FakeGate()))
        # 退避还没到点：这次不给
        self.assertEqual(U.peek_for(plugin.db, UMO), [])
        # 退避到点：还能补
        later = time.time() + 200     # 退避 90 秒之后、仍在 45 分钟新鲜期内
        self.assertEqual(len(U.peek_for(plugin.db, UMO, now=later)), 1)

    def test_gate_drop_keeps_item(self):
        plugin = FakePlugin()
        U.enqueue(plugin.db, UMO, "我到楼下了")
        event = FakeEvent()
        sent = asyncio.run(U.flush(plugin, event, gate=FakeGate(action="drop")))
        self.assertEqual(sent, 0)
        self.assertEqual(event.sent, [])
        self.assertEqual(len(plugin.db.kv_get(U.KV_KEY)), 1)


if __name__ == "__main__":
    unittest.main()
