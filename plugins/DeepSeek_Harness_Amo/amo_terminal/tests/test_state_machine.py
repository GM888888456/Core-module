# -*- coding: utf-8 -*-
"""统一状态（AmoState / 对话阶段 / 事件总线 / 落盘）。

    python -m pytest tests/test_state_machine.py -q
"""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from amo_core.state import AmoState, Event, StateEngine, StateStore  # noqa: E402
from amo_core.state import transition  # noqa: E402
from amo_core.state.domains import activity as A  # noqa: E402
from amo_core.state.domains import conversation as C  # noqa: E402
from amo_core.state.domains import emotion as E  # noqa: E402
from amo_core.state.domains import world as W  # noqa: E402

T0 = 1_700_000_000.0
UMO = "aiocqhttp:FriendMessage:42"


class GoodnightTest(unittest.TestCase):
    """截图那一幕：00:24 晚安，00:25 还早，再熬会儿。"""

    def setUp(self):
        self.conv = AmoState().conversation

    def test_goodnight_enters_closing(self):
        C.note_user(self.conv, UMO, now=T0, uid="42", text="晚安，明早见")
        self.assertEqual(C.status_of(C.room(self.conv, UMO), T0 + 1), transition.CLOSING)

    def test_goodnight_then_back_to_chat_is_flowing(self):
        C.note_user(self.conv, UMO, now=T0, uid="42", text="晚安，明早见")
        C.note_user(self.conv, UMO, now=T0 + 60, uid="42", text="还早，再熬会儿")
        room = C.room(self.conv, UMO)
        self.assertEqual(C.status_of(room, T0 + 61), transition.FLOWING)
        self.assertEqual(C.room(self.conv, UMO)["closing_at"], 0.0)

    def test_question_is_not_closing(self):
        C.note_user(self.conv, UMO, now=T0, uid="42", text="你睡了吗")
        self.assertFalse(C.is_closing_text("你睡了吗"))
        self.assertEqual(C.status_of(C.room(self.conv, UMO), T0 + 1), transition.INCOMING)

    def test_closing_expires_to_ended(self):
        C.note_user(self.conv, UMO, now=T0, uid="42", text="晚安")
        self.assertEqual(C.status_of(C.room(self.conv, UMO), T0 + 600), transition.ENDED)

    def test_new_session_after_long_gap(self):
        C.note_user(self.conv, UMO, now=T0, uid="42", text="在干嘛")
        C.note_user(self.conv, UMO, now=T0 + 7200, uid="42", text="我回来了")
        room = C.room(self.conv, UMO)
        self.assertEqual(C.status_of(room, T0 + 7201), transition.INCOMING)
        self.assertEqual(room["user_turns"], 1)


class ConversationBusyTest(unittest.TestCase):
    def setUp(self):
        self.state = AmoState()
        self.conv = self.state.conversation

    def test_busy_while_he_keeps_talking(self):
        C.note_user(self.conv, UMO, now=T0, uid="42", text="今天好累")
        C.note_user(self.conv, UMO, now=T0 + 30, uid="42", text="不过还行")
        info = C.busy(self.conv, T0 + 40)
        self.assertTrue(info["live"])
        self.assertEqual(info["umo"], UMO)

    def test_not_busy_after_hold_window(self):
        C.note_user(self.conv, UMO, now=T0, uid="42", text="今天好累")
        self.assertFalse(C.busy(self.conv, T0 + 700)["live"])

    def test_her_reply_keeps_room_active(self):
        C.note_user(self.conv, UMO, now=T0, uid="42", text="在吗")
        C.note_bot(self.conv, UMO, now=T0 + 5, text="在的")
        self.assertEqual(C.status_of(C.room(self.conv, UMO), T0 + 6), transition.ACTIVE)
        self.assertTrue(C.busy(self.conv, T0 + 100)["live"])

    def test_ambient_group_does_not_block(self):
        C.note_user(self.conv, "aiocqhttp:GroupMessage:1", now=T0, uid="77",
                    text="今天好热", addressed=False, group=True)
        self.assertFalse(C.busy(self.conv, T0 + 30)["live"])
        # 她真的在群里接过话，这一段就算「在聊」
        C.note_bot(self.conv, "aiocqhttp:GroupMessage:1", now=T0 + 40, text="是啊")
        self.assertTrue(C.busy(self.conv, T0 + 60)["live"])

    def test_private_room_is_always_directed(self):
        C.note_user(self.conv, UMO, now=T0, uid="42", text="在吗")
        self.assertTrue(C.busy(self.conv, T0 + 10)["live"])

    def test_prune_keeps_newest(self):
        for i in range(30):
            C.note_user(self.conv, "room:%d" % i, now=T0 + i, text="在吗")
        C.prune(self.conv, T0 + 30, keep=8)
        self.assertEqual(len(C.rooms(self.conv)), 8)
        self.assertIn("room:29", C.rooms(self.conv))


class EventReduceTest(unittest.TestCase):
    def test_engine_emits_conversation_events(self):
        eng = StateEngine(AmoState(), clock=lambda: T0)
        kinds = [e.kind for e in eng.note_user(UMO, uid="42", text="晚安", addressed=True)]
        self.assertIn("CONVERSATION_CLOSING", kinds)
        self.assertIn("CONVERSATION_STARTED", kinds)
        kinds = [e.kind for e in eng.note_user(UMO, uid="42", text="还早呢")]
        self.assertEqual(kinds[1], "CONVERSATION_FLOWING")

    def test_scene_sync_world_and_activity(self):
        eng = StateEngine(AmoState(), clock=lambda: T0)
        snap = {
            "date": "2026-12-04", "time": "00:25", "weekday": "四",
            "weather_text": "晴 2℃",
            "activity": {"activity": "窝在沙发上", "category": "rest", "zone": "home",
                         "place": "家", "outfit": "睡衣", "hairstyle": "松散"},
        }
        eng.emit("SCENE_CHANGED", snap=snap)
        self.assertEqual(eng.state.world["place"], "家")
        self.assertEqual(eng.state.activity["planned"]["activity"], "窝在沙发上")
        # 没在聊 → actual 跟日程一致
        self.assertEqual(A.actual_label(eng.state.activity), "窝在沙发上")
        eng.note_user(UMO, uid="42", text="在吗")
        snap_again = dict(snap)
        eng.emit("SCENE_CHANGED", snap=snap_again)
        # 正在聊 → actual 压过 planned
        self.assertEqual(A.actual_label(eng.state.activity), "在跟他聊天")
        self.assertEqual(eng.state.activity["source"], "conversation")

    def test_emotion_sync(self):
        eng = StateEngine(AmoState(), clock=lambda: T0)
        eng.emit("EMOTION_CHANGED", inner={"pleasure": 0.8, "affiliation": 0.7, "junk": "x"})
        self.assertEqual(eng.state.emotion["inner"]["pleasure"], 0.8)
        self.assertNotIn("junk", eng.state.emotion["inner"])

    def test_event_bus_handles_broken_handler(self):
        eng = StateEngine(AmoState(), clock=lambda: T0)
        eng.bus.subscribe("USER_MESSAGE", lambda e, s: 1 / 0)
        processed = eng.note_user(UMO, uid="42", text="在吗")
        self.assertTrue(processed)
        self.assertIn("USER_MESSAGE", [e.kind for e in processed])


class _KV(dict):
    def get(self, key, default=None):
        return dict.get(self, key, default)

    def set(self, key, value):
        self[key] = value


class StoreTest(unittest.TestCase):
    def test_roundtrip(self):
        kv = _KV()
        store = StateStore(kv.get, kv.set, clock=lambda: T0, interval=0)
        state = AmoState(now=T0)
        C.note_user(state.conversation, UMO, now=T0, uid="42", text="晚安")
        self.assertTrue(store.save(state, force=True))
        loaded = store.load()
        self.assertEqual(C.status_of(C.room(loaded.conversation, UMO), T0 + 1),
                         transition.CLOSING)

    def test_tolerates_old_or_broken_data(self):
        kv = _KV({"amo_state_v1": {"conversation": {"rooms": {"x": {"last_user_at": T0}}}}})
        store = StateStore(kv.get, kv.set, clock=lambda: T0)
        loaded = store.load()
        self.assertEqual(loaded.world["place"], "")
        self.assertEqual(loaded.get("schema"), 1)

    def test_unchanged_state_is_not_rewritten(self):
        kv = _KV()
        store = StateStore(kv.get, kv.set, clock=lambda: T0, interval=0)
        state = AmoState(now=T0)
        self.assertTrue(store.save(state))
        self.assertFalse(store.save(state))          # 内容没变 → 不重写
        C.note_user(state.conversation, UMO, now=T0, uid="42", text="在吗")
        self.assertTrue(store.save(state))           # 内容变了 → 写
        self.assertTrue(store.save(state, force=True))  # 强制（退出时）→ 写

    def test_kv_failure_does_not_raise(self):
        def boom(_key, _default=None):
            raise RuntimeError("db down")
        store = StateStore(boom, lambda k, v: None, clock=lambda: T0)
        self.assertIsInstance(store.load(), AmoState)


class WorldDomainTest(unittest.TestCase):
    def test_scene_and_place_fallbacks(self):
        world = AmoState().world
        W.sync(world, {"date": "2026-12-04", "activity": {
            "activity": "开会", "category": "work", "scene": {"place": "公司", "zone": "office"}}}, T0)
        self.assertEqual(world["place"], "公司")
        self.assertEqual(world["zone"], "office")
        self.assertEqual(world["scene"], "开会")

    def test_activity_confidence_from_schedule(self):
        act = AmoState().activity
        A.sync(act, {"activity": {"activity": "上班", "category": "work", "confidence": 0.82}}, T0)
        self.assertAlmostEqual(act["confidence"], 0.82)

    def test_expected_is_not_actual(self):
        act = AmoState().activity
        snap = {"activity": {"activity": "睡觉", "category": "sleep", "confidence": 0.7,
                             "behavior": {"available": False}}}
        A.sync(act, snap, T0)
        self.assertEqual(act["expected"]["label"], "睡觉")
        self.assertFalse(act["expected"]["available"])
        self.assertEqual(act["actual"]["label"], "睡觉")
        # 他一句话过来：expected 不变，actual 变「在跟他聊天」
        A.sync(act, snap, T0 + 60, "flowing")
        self.assertEqual(act["expected"]["label"], "睡觉")
        self.assertEqual(act["actual"]["label"], "在跟他聊天")

    def test_awake_past_sleep_schedule(self):
        # 日程说睡觉，人其实醒着（熬夜）：actual 必须是「还没睡」，不是「睡觉」
        act = AmoState().activity
        snap = {"activity": {"activity": "睡觉", "category": "sleep", "confidence": 0.6,
                             "behavior": {"available": False, "proactive": False}}}
        A.sync(act, snap, T0, asleep=False)
        self.assertEqual(act["expected"]["label"], "睡觉")
        self.assertEqual(act["actual"]["label"], "还没睡")
        self.assertEqual(act["source"], "sleep_cycle")
        self.assertEqual(act["divergence"], {"expected": "sleep", "actual": "awake"})

    def test_asleep_while_schedule_says_work(self):
        act = AmoState().activity
        snap = {"activity": {"activity": "上班", "category": "work", "confidence": 0.8,
                             "behavior": {"available": True}}}
        A.sync(act, snap, T0, asleep=True)
        self.assertEqual(act["actual"]["label"], "在睡觉")
        self.assertEqual(act["divergence"]["actual"], "sleep")

    def test_conversation_beats_everything(self):
        act = AmoState().activity
        snap = {"activity": {"activity": "睡觉", "category": "sleep", "behavior": {}}}
        A.sync(act, snap, T0, "flowing", asleep=True)
        self.assertEqual(act["actual"]["label"], "在跟他聊天")

    def test_sleep_event_without_umo_keeps_rooms_clean(self):
        eng = StateEngine(AmoState(), clock=lambda: T0)
        eng.sleep(True)
        self.assertTrue(eng.state.behavior["asleep"])
        self.assertEqual(len(C.rooms(eng.state.conversation)), 0)


if __name__ == "__main__":
    unittest.main()
