# -*- coding: utf-8 -*-
"""机会池 + 行为裁决 + 插件接线。

    python -m pytest tests/test_behavior_judge.py -q
"""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from amo_core.behavior import BehaviorMemory, Opportunity, OpportunityBus, judge  # noqa: E402
from amo_core.behavior import priority  # noqa: E402
from amo_core.behavior import deferred as D  # noqa: E402
from amo_core.behavior import providers as P  # noqa: E402
from amo_core.behavior import signals as S  # noqa: E402
from amo_core.state import AmoState  # noqa: E402
from amo_core.state.domains import conversation as C  # noqa: E402
from amo_core.state.domains import emotion as E  # noqa: E402
import amo_core.state_wiring as wiring  # noqa: E402

T0 = 1_700_000_000.0
UMO = "aiocqhttp:FriendMessage:42"


def make_state(*, affiliation=0.7, attachment=0.6, security=0.6, exploration=0.5, agency=0.6):
    state = AmoState(now=T0)
    E.sync(state.emotion, {"affiliation": affiliation, "attachment": attachment,
                           "security": security, "exploration": exploration,
                           "agency": agency, "pleasure": 0.6}, now=T0)
    return state


class TierTest(unittest.TestCase):
    def test_tiers(self):
        self.assertEqual(priority.tier_of("reply"), priority.TIER_REPLY)
        self.assertEqual(priority.tier_of("continue"), priority.TIER_CONTINUE)
        self.assertEqual(priority.tier_of("care"), priority.TIER_CARE)
        self.assertEqual(priority.tier_of("proactive"), priority.TIER_PROACTIVE)
        self.assertEqual(priority.tier_of("proactive:scene"), priority.TIER_PROACTIVE)
        self.assertEqual(priority.tier_of("ritual:goodnight"), priority.TIER_RITUAL)
        self.assertEqual(priority.tier_of("meal"), priority.TIER_LIFE)
        self.assertEqual(priority.tier_of("photo"), priority.TIER_RANDOM)

    def test_photo_and_social_cooldowns_are_external(self):
        # 照片/说说的冷却由执行侧账本管（额度/间隔），BehaviorMemory 不重复判
        self.assertEqual(priority.cooldown_of("photo"), 0)
        self.assertEqual(priority.cooldown_of("social"), 0)
        self.assertIn("photo", priority.EXTERNAL_COOLDOWNS)
        self.assertIn("social", priority.EXTERNAL_COOLDOWNS)

    def test_chat_is_proactive_not_continue(self):
        # 场景引擎的 chat 是主动开话头；判成第 2 层会绕过「他正在说话」的硬边界
        self.assertEqual(priority.tier_of("chat"), priority.TIER_PROACTIVE)


class JudgeTest(unittest.TestCase):
    def test_reply_beats_everything(self):
        state = make_state()
        C.note_user(state.conversation, UMO, now=T0, uid="42", text="你在干嘛")
        items = [
            Opportunity("reply", score=0.8, umo=UMO),
            Opportunity("ritual:goodnight", score=0.95, umo=UMO),
            Opportunity("photo", score=0.95, umo=UMO),
        ]
        dec = judge(state, items, now=T0 + 10)
        self.assertTrue(dec.ok)
        self.assertEqual(dec.kind, "reply")

    def test_conversation_blocks_ritual(self):
        state = make_state()
        C.note_user(state.conversation, UMO, now=T0, uid="42", text="晚安")
        dec = judge(state, [Opportunity("ritual:goodnight", score=0.9, umo=UMO)], now=T0 + 5)
        self.assertFalse(dec.ok)
        self.assertIn("道别", dec.explain())

    def test_flowing_blocks_proactive(self):
        state = make_state()
        C.note_user(state.conversation, UMO, now=T0, uid="42", text="在吗")
        C.note_user(state.conversation, UMO, now=T0 + 20, uid="42", text="今天好烦")
        dec = judge(state, [Opportunity("proactive", score=0.9, umo=UMO)], now=T0 + 30)
        self.assertFalse(dec.ok)
        self.assertIn("他正在说话", dec.explain())

    def test_no_conversation_ritual_wins(self):
        state = make_state()
        dec = judge(state, [Opportunity("ritual:goodnight", score=0.8, umo=UMO)], now=T0)
        self.assertTrue(dec.ok)
        self.assertEqual(dec.kind, "ritual:goodnight")

    def test_cooldown_blocks(self):
        state = make_state()
        mem = BehaviorMemory(state.behavior)
        mem.note("proactive", now=T0, umo=UMO)
        dec = judge(state, [Opportunity("proactive", score=0.9, umo=UMO)], now=T0 + 60, memory=mem)
        self.assertFalse(dec.ok)
        self.assertIn("冷却", dec.explain())

    def test_quiet_blocks_proactive_not_reply(self):
        state = make_state()
        dec = judge(state, [Opportunity("proactive", score=0.9, umo=UMO)], now=T0, quiet=True)
        self.assertFalse(dec.ok)
        dec = judge(state, [Opportunity("reply", score=0.9, umo=UMO)], now=T0, quiet=True)
        self.assertTrue(dec.ok)

    def test_asleep_blocks_everything_but_reply(self):
        state = make_state()
        dec = judge(state, [Opportunity("photo", score=0.9, umo=UMO)], now=T0, asleep=True)
        self.assertFalse(dec.ok)
        dec = judge(state, [Opportunity("reply", score=0.9, umo=UMO)], now=T0, asleep=True)
        self.assertTrue(dec.ok)

    def test_schedule_behavior_blocks_proactive(self):
        state = make_state()
        dec = judge(state, [Opportunity("proactive", score=0.9, umo=UMO)], now=T0,
                    behavior={"proactive": False})
        self.assertFalse(dec.ok)

    def test_bus_dedupes_same_key(self):
        bus = OpportunityBus(clock=lambda: T0)
        bus.raise_(Opportunity("proactive", score=0.4, umo=UMO))
        bus.raise_(Opportunity("proactive", score=0.8, umo=UMO))
        active = bus.active(T0)
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0].score, 0.8)

    def test_low_score_does_nothing(self):
        state = make_state(affiliation=0.1, attachment=0.1, exploration=0.1, agency=0.1)
        dec = judge(state, [Opportunity("photo", score=0.1, umo=UMO)], now=T0, threshold=0.9)
        self.assertFalse(dec.ok)


class SignalTest(unittest.TestCase):
    def test_quiet_and_asleep_kill_timing(self):
        sig = S.compute(quiet=True)
        self.assertLessEqual(sig["timing"], 0.15)
        self.assertFalse(sig["available"])
        sig = S.compute(asleep=True)
        self.assertEqual(sig["timing"], 0.0)
        self.assertEqual(sig["willingness"], 0.0)

    def test_flowing_raises_continuity(self):
        low = S.compute(conversation={"status": "idle", "age": 100000})
        high = S.compute(conversation={"status": "flowing", "age": 5})
        self.assertLess(low["continuity"], high["continuity"])
        self.assertEqual(high["continuity"], 1.0)

    def test_work_lowers_timing(self):
        self.assertLess(S.compute(category="work")["timing"],
                        S.compute(category="rest")["timing"])

    def test_energy_feeds_fatigue(self):
        tired = S.compute(physiology={"energy": 10})
        fresh = S.compute(physiology={"energy": 90})
        self.assertLess(tired["energy"], fresh["energy"])
        self.assertLess(tired["timing"], fresh["timing"])

    def test_summary(self):
        self.assertIn("主动", S.summary(S.compute()))


class ProviderTest(unittest.TestCase):
    def test_kinds_and_tiers(self):
        self.assertEqual(P.reply(umo=UMO).tier, priority.TIER_REPLY)
        self.assertEqual(P.continuation(umo=UMO).tier, priority.TIER_CONTINUE)
        self.assertEqual(P.care(umo=UMO).tier, priority.TIER_CARE)
        self.assertEqual(P.proactive(umo=UMO).tier, priority.TIER_PROACTIVE)
        self.assertEqual(P.ritual("goodnight", umo=UMO).tier, priority.TIER_RITUAL)
        self.assertEqual(P.scene("photo", stage={}).tier, priority.TIER_RANDOM)
        self.assertEqual(P.scene("chat", stage={}).kind, "proactive:scene")
        self.assertEqual(P.scene("chat", stage={}).tier, priority.TIER_PROACTIVE)

    def test_scene_carries_place(self):
        opp = P.scene("photo", stage={"place": "家", "activity": "窝着"})
        self.assertEqual(opp.payload.get("place"), "家")


class SignalJudgeTest(unittest.TestCase):
    def test_judge_reads_stored_signals(self):
        state = make_state()
        state.behavior["signals"] = {"willingness": 0.11, "social_need": 0.22,
                                     "timing": 0.9, "energy": 0.9, "continuity": 0.2,
                                     "quiet": False, "asleep": False}
        dec = judge(state, [Opportunity("proactive:scene", score=0.8, umo=UMO)], now=T0)
        comps = dec.ranked[0].components
        self.assertAlmostEqual(comps["spontaneity"], 0.11, places=3)
        self.assertAlmostEqual(comps["emotional_drive"], 0.22, places=3)

    def test_signals_quiet_is_a_hard_reject(self):
        state = make_state()
        state.behavior["signals"] = {"quiet": True, "asleep": False, "timing": 0.15}
        dec = judge(state, [Opportunity("proactive", score=0.9, umo=UMO)], now=T0)
        self.assertFalse(dec.ok)
        self.assertIn("静音", dec.explain())

    def test_bad_timing_lowers_score(self):
        state = make_state()
        good = judge(state, [Opportunity("photo", score=0.8, umo=UMO)], now=T0)
        state.behavior["signals"] = {"timing": 0.2, "energy": 0.8}
        bad = judge(state, [Opportunity("photo", score=0.8, umo=UMO)], now=T0)
        self.assertLess(bad.ranked[0].score, good.ranked[0].score)


class DeferredTest(unittest.TestCase):
    def test_add_and_expire(self):
        behavior = {}
        D.add(behavior, P.reply(umo=UMO), now=T0, ttl=60)
        self.assertEqual(len(D.active(behavior, T0 + 30)), 1)
        self.assertEqual(D.active(behavior, T0 + 61), [])
        self.assertEqual(D.entries(behavior), [])

    def test_same_key_refreshes_instead_of_duplicating(self):
        behavior = {}
        opp = P.scene("photo", stage={"place": "家"})
        first = D.add(behavior, opp, now=T0, ttl=600)
        again = D.add(behavior, opp, now=T0 + 10, ttl=600, reason="他正在说话")
        self.assertEqual(len(D.entries(behavior)), 1)
        self.assertEqual(again["tries"], 2)
        self.assertEqual(again["reason"], "他正在说话")
        self.assertEqual(first["key"], again["key"])

    def test_drop(self):
        behavior = {}
        entry = D.add(behavior, P.reply(umo=UMO), now=T0)
        self.assertTrue(D.drop(behavior, entry["key"]))
        self.assertFalse(D.drop(behavior, entry["key"]))

    def test_queue_is_bounded(self):
        behavior = {}
        for i in range(D.MAX_ITEMS + 5):
            D.add(behavior, P.reply(umo="room:%d" % i), now=T0)
        self.assertLessEqual(len(D.entries(behavior)), D.MAX_ITEMS)


class FakeDB:
    def __init__(self):
        self.kv = {}

    def kv_get(self, key, default=None):
        return self.kv.get(key, default)

    def kv_set(self, key, value):
        self.kv[key] = value

    def get_profile(self, uid):
        return {"uid": uid, "name": "老周", "relation": "相恋"}


class FakeState:
    mood = "平静"

    def snapshot(self):
        return {
            "date": "2026-12-04", "time": "00:25", "weekday": "四",
            "weather_text": "晴",
            "activity": {"activity": "窝在沙发上", "category": "rest", "zone": "home",
                         "place": "家", "outfit": "睡衣", "hairstyle": "松散",
                         "behavior": {"proactive": True, "photo": True, "social": True}},
        }


class FakeEvent:
    unified_msg_origin = UMO
    message_str = ""

    def is_private_chat(self):
        return True


class FakePlugin:
    def __init__(self):
        self.db = FakeDB()
        self.state = FakeState()
        self.amo_state = None
        self._amo_world_sync_at = 0.0
        self.cfg = {"unified_state": True, "conversation_hold_minutes": 10,
                    "behavior_judge_threshold": 0.5, "quiet_hours": ""}

    def cfg_bool(self, key, default=False):
        return bool(self.cfg.get(key, default))

    def cfg_int(self, key, default=0):
        return int(self.cfg.get(key, default))

    def cfg_float(self, key, default=0.0):
        return float(self.cfg.get(key, default))

    def cfg_str(self, key, default=""):
        return str(self.cfg.get(key, default))

    def _canonical_uid(self, event):
        return "42"

    def _is_talking_to_me(self, event):
        return True

    def _inner_state(self):
        return {"pleasure": 0.6, "affiliation": 0.7, "attachment": 0.6,
                "security": 0.6, "exploration": 0.5, "agency": 0.6}

    def _sleeping_now(self):
        return False


class WiringTest(unittest.TestCase):
    def setUp(self):
        self.plugin = FakePlugin()
        self.engine = wiring.setup(self.plugin)
        self.assertIsNotNone(self.engine)

    def test_setup_can_be_disabled(self):
        plugin = FakePlugin()
        plugin.cfg["unified_state"] = False
        self.assertIsNone(wiring.setup(plugin))

    def test_note_user_marks_conversation(self):
        wiring.note_user(self.plugin, FakeEvent(), "今天好累")
        snap = wiring.snapshot(self.plugin)
        self.assertEqual(snap["conversation"]["status"], "incoming")
        self.assertTrue(snap["conversation"]["busy"])

    def test_proactive_blocked_while_talking_reply_allowed(self):
        wiring.note_user(self.plugin, FakeEvent(), "今天好累")
        dec = wiring.adjudicate(self.plugin, [wiring.opportunity("proactive", score=0.9, umo=UMO)])
        self.assertFalse(dec.ok)
        dec = wiring.adjudicate(self.plugin, [wiring.opportunity("reply", score=0.9, umo=UMO)])
        self.assertTrue(dec.ok)

    def test_record_action_feeds_cooldown(self):
        wiring.record_action(self.plugin, "proactive", umo=UMO, ok=True)
        dec = wiring.adjudicate(self.plugin, [wiring.opportunity("proactive", score=0.9, umo=UMO)])
        self.assertFalse(dec.ok)
        self.assertIn("冷却", dec.explain())

    def test_record_failed_action_does_not_mark_done(self):
        wiring.record_action(self.plugin, "ritual:goodnight", umo=UMO, ok=False)
        dec = wiring.adjudicate(self.plugin, [
            wiring.opportunity("ritual:goodnight", score=0.9, umo=UMO)])
        # 失败不写行为记忆 → 不应被冷却挡住
        self.assertTrue(dec.ok)

    def test_sync_world_reconciles_asleep(self):
        plugin = FakePlugin()
        wiring.setup(plugin)
        plugin._sleeping_now = lambda: True
        wiring.sync_world(plugin, force=True)
        self.assertTrue(wiring.engine_of(plugin).state.behavior["asleep"])
        self.assertEqual(wiring.signals(plugin)["timing"], 0.0)
        plugin._sleeping_now = lambda: False
        wiring.sync_world(plugin, force=True)
        self.assertFalse(bool(wiring.engine_of(plugin).state.behavior["asleep"]))

    def test_effective_behavior_uses_actual_sleep(self):
        plugin = FakePlugin()
        wiring.setup(plugin)
        snap = plugin.state.snapshot()
        # 日程说睡觉、行为全 False，但她醒着 → 按休息算
        snap["activity"]["category"] = "sleep"
        snap["activity"]["behavior"] = {"available": False, "proactive": False,
                                        "photo": False, "social": False}
        plugin._sleeping_now = lambda: False
        behavior = wiring.effective_behavior(plugin, snap)
        self.assertTrue(behavior["proactive"])
        # 她真睡着了 → 反过来，日程说上班也不许打扰
        plugin._sleeping_now = lambda: True
        wiring.sync_world(plugin, force=True)
        snap["activity"]["category"] = "work"
        snap["activity"]["behavior"] = {"available": True, "proactive": True}
        behavior = wiring.effective_behavior(plugin, snap)
        self.assertFalse(behavior["proactive"])
        self.assertFalse(behavior["available"])

    def test_ambient_group_message_is_not_addressed(self):
        plugin = FakePlugin()
        wiring.setup(plugin)
        event = FakeEvent()
        event.is_private_chat = lambda: False
        plugin._is_talking_to_me = lambda e: False
        wiring.note_user(plugin, event, "1")
        room = wiring.engine_of(plugin).state.conversation["rooms"][FakeEvent.unified_msg_origin]
        self.assertFalse(room["addressed"])
        # 无关群聊：房间有记录，但不该算「他正在跟我说话」
        self.assertFalse(wiring.busy(plugin)["live"])

    def test_social_pending_roundtrip(self):
        plugin = FakePlugin()
        wiring.setup(plugin)
        wiring.set_social_pending(plugin, "42", {"sent_at": T0, "kind": "greet"})
        self.assertEqual(wiring.social_pending(plugin, "42")["kind"], "greet")
        wiring.set_social_ignored(plugin, "42", 3)
        self.assertEqual(wiring.social_ignored(plugin, "42"), 3)
        wiring.set_social_depressed_until(plugin, "42", T0 + 60)
        self.assertEqual(wiring.social_depressed_until(plugin, "42"), T0 + 60)
        wiring.forget_social(plugin, "42")
        self.assertEqual(wiring.social_pending(plugin, "42"), {})
        self.assertEqual(wiring.social_ignored(plugin, "42"), 0)
        self.assertEqual(wiring.social_depressed_until(plugin, "42"), 0.0)

    def test_social_falls_back_to_kv_without_engine(self):
        plugin = FakePlugin()          # 没起统一状态 → 退回老 kv
        wiring.set_social_pending(plugin, "42", {"kind": "greet"})
        self.assertEqual(plugin.db.kv["proactive_pending_42"]["kind"], "greet")
        self.assertEqual(wiring.social_pending(plugin, "42")["kind"], "greet")

    def test_defer_and_drop_pending(self):
        plugin = FakePlugin()
        wiring.setup(plugin)
        opp = wiring.opportunity("weather_alert", score=0.8, umo=UMO,
                                 payload={"text": "明天降温 8 度"})
        entry = wiring.defer(plugin, opp, reason="他正在说话")
        self.assertIsNotNone(entry)
        items = wiring.pending(plugin)
        self.assertEqual(len(items), 1)
        rebuilt = wiring.opportunity_from_entry(items[0])
        self.assertEqual(rebuilt.kind, "weather_alert")
        self.assertEqual(rebuilt.payload.get("text"), "明天降温 8 度")
        self.assertTrue(wiring.drop_pending(plugin, entry["key"]))
        self.assertEqual(wiring.pending(plugin), [])

    def test_prompt_note_only_when_diverging(self):
        plugin = FakePlugin()
        wiring.setup(plugin)
        self.assertEqual(wiring.prompt_note(plugin), "")
        engine = wiring.engine_of(plugin)
        engine.state.activity["divergence"] = {"expected": "sleep", "actual": "awake"}
        self.assertIn("还没睡", wiring.prompt_note(plugin))
        engine.state.activity["divergence"] = {"expected": "work", "actual": "sleep"}
        self.assertEqual(wiring.prompt_note(plugin), "")

    def test_recent_action_for_umos(self):
        wiring.record_action(self.plugin, "proactive", umo=UMO, ok=True)
        self.assertTrue(wiring.recent_action_for(self.plugin, UMO, seconds=3600))
        self.assertFalse(wiring.recent_action_for(self.plugin, "qq:other", seconds=3600))

    def test_setup_computes_signals(self):
        sig = wiring.signals(self.plugin)
        self.assertIn("willingness", sig)
        self.assertIn("timing", sig)

    def test_sleep_blocks_scene_opportunity(self):
        wiring.sleep_changed(self.plugin, True, umo=UMO)
        dec = wiring.adjudicate(self.plugin, [wiring.opportunity("photo", score=0.9, umo=UMO)])
        self.assertFalse(dec.ok)


if __name__ == "__main__":
    unittest.main()
