# -*- coding: utf-8 -*-
"""批1 稳定性回归（2026-12-02）：P001 / P002 / P003 / P005 / P006 / P007 / P010 / P011。

全部是纯逻辑测试，不依赖 AstrBot 运行时：
  - P001 语音 + 表情不能被当成纯表情
  - P002 心相保存失败不能清 dirty
  - P003 语音 fallback 的 import 必须和主路径符号一致
  - P005 ignore_score 不能顺带绕过冷却
  - P006 排队期间来了新消息，旧消息必须作废
  - P007 补发失败不能把消息从队列里吃掉
  - P010 跨群发送必须真正串行（后一个的等待要排在前一个发完之后）
  - P011 闸门登记有过期清理，死字段 _last_sent 已删除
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


def load(name, rel):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, rel))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


MT = load("amo_media_type_b1", "amo_core/media_type.py")
MS = load("amo_mental_state_b1", "amo_core/mental_state.py")
GATE = load("amo_gate_b1", "amo_core/amo_gate.py")
UD = load("amo_undelivered_b1", "amo_core/undelivered.py")
DEC = load("amo_voice_decision_b1", "amo_core/media_voice/decision.py")

VOICE_MAIN = os.path.join(ROOT, "amo_core/media_voice/main.py")


# ---------------------------------------------------------------- P001
class ReactionOnlyTest(unittest.TestCase):
    def test_voice_with_sticker_is_not_reaction_only(self):
        info = MT.MediaInfo(has_sticker=True, has_voice=True)
        self.assertFalse(info.reaction_only)

    def test_sticker_alone_is_still_reaction_only(self):
        self.assertTrue(MT.MediaInfo(has_sticker=True).reaction_only)
        self.assertTrue(MT.MediaInfo(has_gif=True).reaction_only)

    def test_sticker_with_text_is_not_reaction_only(self):
        self.assertFalse(MT.MediaInfo(has_sticker=True, has_text=True).reaction_only)


# ---------------------------------------------------------------- P002
class FakeStore:
    def __init__(self, broken=False):
        self.broken = broken
        self.store = {}
        self.writes = 0

    def kv_get(self, key, default=None):
        return self.store.get(key, default)

    def kv_set(self, key, value):
        if self.broken:
            raise RuntimeError("sqlite is locked")
        self.writes += 1
        self.store[key] = value


class FakeClock:
    def __init__(self, start=1_700_000_000.0):
        self.value = float(start)

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += float(seconds)


class MentalStateSaveTest(unittest.TestCase):
    def test_failed_save_keeps_dirty_and_reports_false(self):
        store = FakeStore(broken=True)
        clock = FakeClock()
        ms = MS.MentalState(store, now=clock)
        ms.load()
        ms.data["axes"]["valence"] = 0.42
        ms._dirty = True
        self.assertFalse(ms.save())            # 失败要如实返回 False
        self.assertTrue(ms._dirty)             # dirty 不能被清
        self.assertEqual(store.writes, 0)

        store.broken = False
        self.assertTrue(ms.save())             # 恢复后能重试成功
        self.assertFalse(ms._dirty)
        self.assertGreaterEqual(store.writes, 1)
        self.assertEqual(store.store[MS.KV_KEY]["axes"]["valence"], 0.42)


# ---------------------------------------------------------------- P003
class VoiceFallbackImportTest(unittest.TestCase):
    def test_both_import_paths_share_symbols(self):
        with open(VOICE_MAIN, "r", encoding="utf-8") as fh:
            source = fh.read()
        head = source[:6000]
        self.assertEqual(head.count("from .decision import"), 1)
        self.assertEqual(head.count("from sp_decision import"), 1)
        # 两条路径都必须带 trim_to_limit，否则 fallback 路径调用时 NameError
        self.assertEqual(head.count("trim_to_limit"), 2)


# ---------------------------------------------------------------- P005
class VoiceCooldownTest(unittest.TestCase):
    def _ctx(self, **kw):
        base = dict(
            text="晚安，早点睡，我在这儿呢",
            private=False,
            group_enable=True,
            seconds_since_last=1.0,     # 刚发过一条
            cooldown=240,
            threshold=0.99,
            quota_left=-1,
        )
        base.update(kw)
        return DEC.SpeakContext(**base)

    def test_ignore_score_no_longer_bypasses_cooldown(self):
        decision = DEC.decide(self._ctx(), ignore_score=True)
        self.assertFalse(decision.allowed)
        self.assertIn("冷却", decision.reason)

    def test_forced_voice_can_explicitly_ignore_cooldown(self):
        decision = DEC.decide(self._ctx(), ignore_score=True, ignore_cooldown=True)
        self.assertTrue(decision.allowed, decision.reason)

    def test_normal_cooldown_still_applies(self):
        decision = DEC.decide(self._ctx())
        self.assertFalse(decision.allowed)
        self.assertIn("冷却", decision.reason)


# ---------------------------------------------------------------- P006 / P010 / P011
class GateTest(unittest.TestCase):
    def setUp(self):
        GATE.reset()

    def test_stale_token_dropped_after_wait(self):
        GATE.note_message("umo-a", "t1", now=1000.0)
        action, wait = GATE.decide("umo-a", "t1", now=1000.0)
        self.assertEqual(action, "send")
        self.assertEqual(wait, 0.0)
        # 排队期间同群来了新消息
        GATE.note_message("umo-a", "t2", now=1001.0)
        self.assertFalse(GATE.confirm("umo-a", "t1", now=1004.0))
        self.assertTrue(GATE.confirm("umo-a", "t2", now=1004.0))

    def test_mention_is_not_subject_to_token_check(self):
        GATE.note_message("umo-a", "t1", now=1000.0)
        GATE.note_message("umo-a", "t2", now=1001.0)
        self.assertTrue(GATE.confirm("umo-a", "t1", mention=True, now=1002.0))

    def test_cross_group_sends_are_serialised(self):
        GATE.note_message("umo-a", "a1", now=1000.0)
        GATE.note_message("umo-b", "b1", now=1000.0)
        action_a, wait_a = GATE.decide("umo-a", "a1", now=1000.0)
        action_b, wait_b = GATE.decide("umo-b", "b1", now=1000.0)   # 同一瞬间
        self.assertEqual((action_a, action_b), ("send", "send"))
        self.assertEqual(wait_a, 0.0)
        self.assertGreaterEqual(wait_b, GATE.CROSS_GROUP_DELAY)      # 真正排在 A 之后
        # B 等到自己的槽位时，A 的槽位已经过去，B 再判也不会被推后
        action_c, wait_c = GATE.decide("umo-b", "b1", now=1000.0 + wait_b)
        self.assertEqual(action_c, "send")
        self.assertEqual(wait_c, 0.0)

    def test_latest_registry_expires(self):
        GATE.note_message("umo-a", "t1", now=1000.0)
        self.assertTrue(GATE.is_latest("umo-a", "t1", now=1000.0))
        self.assertFalse(GATE.is_latest("umo-a", "t1", now=1000.0 + GATE.LATEST_TTL + 1))

    def test_note_message_prunes_old_sessions(self):
        GATE.note_message("umo-a", "t1", now=1000.0)
        GATE.note_message("umo-b", "t2", now=1000.0 + GATE.LATEST_TTL + 5)
        self.assertNotIn("umo-a", GATE._latest)

    def test_dead_field_removed(self):
        self.assertFalse(hasattr(GATE, "_last_sent"))


# ---------------------------------------------------------------- P007
class FakeDB:
    def __init__(self):
        self.store = {}

    def kv_get(self, key, default=None):
        return self.store.get(key, default)

    def kv_set(self, key, value):
        self.store[key] = value


class FakeEvent:
    def __init__(self, fail=False):
        self.unified_msg_origin = "umo-a"
        self.fail = fail
        self.sent = []

    async def send(self, payload):
        if self.fail:
            raise RuntimeError("client closed")
        self.sent.append(payload)


class FakePlugin:
    def __init__(self, db):
        self.db = db


class UndeliveredRetryTest(unittest.TestCase):
    def test_failure_keeps_message_in_queue(self):
        db = FakeDB()
        UD.enqueue(db, "umo-a", "刚才想说的一句", ts=1000.0)
        item = UD.peek_for(db, "umo-a", now=1000.0)[0]
        UD.fail(db, item, now=1000.0)
        # 还在队列里，只是暂时不该重试
        self.assertEqual(len(UD.all_items(db, now=1000.0)), 1)
        self.assertEqual(UD.peek_for(db, "umo-a", now=1000.0), [])
        self.assertEqual(len(UD.peek_for(db, "umo-a", now=1000.0 + UD.RETRY_BACKOFF + 1)), 1)

    def test_gives_up_after_max_attempts(self):
        db = FakeDB()
        UD.enqueue(db, "umo-a", "老是发不出去", ts=1000.0)
        stamp = 1000.0
        for _ in range(UD.MAX_ATTEMPTS):
            items = UD.peek_for(db, "umo-a", now=stamp)
            if not items:
                stamp += UD.RETRY_BACKOFF * UD.MAX_ATTEMPTS
                items = UD.peek_for(db, "umo-a", now=stamp)
            UD.fail(db, items[0], now=stamp)
        self.assertEqual(UD.all_items(db, now=stamp), [])

    def test_ack_removes_exactly_one(self):
        db = FakeDB()
        UD.enqueue(db, "umo-a", "第一条", ts=1000.0)
        UD.enqueue(db, "umo-a", "第二条", ts=1000.0)
        items = UD.peek_for(db, "umo-a", now=1000.0)
        self.assertEqual(len(items), 2)
        self.assertTrue(UD.ack(db, items[0]["message_id"]))
        left = UD.peek_for(db, "umo-a", now=1000.0)
        self.assertEqual([row["text"] for row in left], ["第二条"])

    def test_flush_retains_on_failure_and_acks_on_success(self):
        db = FakeDB()
        plugin = FakePlugin(db)
        stamp = time.time()          # flush 走真实时间，别拿假时间戳喂它
        UD.enqueue(db, "umo-a", "发不出去的那句", ts=stamp)
        bad = FakeEvent(fail=True)
        self.assertEqual(asyncio.run(UD.flush(plugin, bad)), 0)
        self.assertEqual(len(UD.all_items(db, now=stamp)), 1)    # 失败了，但没丢

        good = FakeEvent()
        # 模拟「退避时间到了，下一次有事件上下文」
        for row in UD._load(db):
            row["next_retry_at"] = 0.0
        UD._save(db, UD._load(db))
        UD._flush_lock = None        # 每次 asyncio.run 是新 loop，锁要重建
        self.assertEqual(asyncio.run(UD.flush(plugin, good)), 1)
        self.assertEqual(UD.all_items(db, now=stamp), [])        # 发成功了才删


if __name__ == "__main__":
    unittest.main(verbosity=2)
