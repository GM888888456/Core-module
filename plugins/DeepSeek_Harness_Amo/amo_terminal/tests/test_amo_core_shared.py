# -*- coding: utf-8 -*-
"""Amo Core · 统一数据层 单测（2026-12-07）。

覆盖：九大系统共享同一人格状态（接 psyche 的 PsycheState）、事件互通、
只读投影、Core 增量持久化、重启不变性验收（蓝图 Core：人格/身份/关系/
记忆四组快照 restart 前后一致）、state_wiring.setup_core 接线。

    python -m pytest tests/test_amo_core_shared.py -q
"""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from amo_core import state_wiring  # noqa: E402
from amo_core.core import SharedCore  # noqa: E402
from amo_core.core.boundary import (DECISION_ALLOW, DECISION_DEFLECT,  # noqa: E402
                                    DECISION_REFUSE, TIER_ACQUAINTANCE,
                                    TIER_CLOSE, TIER_INTIMATE, TIER_STRANGER)
from amo_core.core.identity import EVENT_IDENTITY_ASSERTION  # noqa: E402
from amo_core.psyche import PsycheEngine  # noqa: E402

T0 = 1_700_000_000.0


def make_store():
    return {}


def make_hub(store, t0=T0, with_engine=True):
    eng = None
    if with_engine:
        eng = PsycheEngine(clock=lambda: t0,
                           loader=lambda: store.get("psyche"),
                           saver=lambda d: store.__setitem__("psyche", d))
    hub = SharedCore(engine=eng,
                     loader=lambda: store.get("core"),
                     saver=lambda d: store.__setitem__("core", d),
                     clock=lambda: t0)
    return hub, eng


class SharedStateTest(unittest.TestCase):
    """统一数据层：数值真源只有一份 PsycheState，九大系统共享。"""

    def test_state_is_the_psyche_state_object(self):
        store = make_store()
        hub, eng = make_hub(store)
        self.assertIsNotNone(hub.state())
        self.assertIs(hub.state(), eng.state)  # 同一个对象，不是副本

    def test_identity_assertion_on_boot(self):
        got = []
        store = make_store()
        hub, _ = make_hub(store)
        hub._event_sink = lambda t, p: got.append(t)
        hub.assert_identity()
        self.assertIn(EVENT_IDENTITY_ASSERTION, got)
        self.assertEqual(hub.events[0]["event_type"], EVENT_IDENTITY_ASSERTION)

    def test_seed_self_knowledge(self):
        hub, _ = make_hub(make_store())
        topics = hub.self_knowledge.topics()
        self.assertIn("性格", topics)
        self.assertIn("底线", topics)
        self.assertIn("沈心沫", hub.self_knowledge.describe_self(
            hub.identity.get_facts()))

    def test_emit_routes_into_shared_psyche(self):
        hub, eng = make_hub(make_store())
        out = hub.emit("user_message", umo="u1", text="在干嘛", now=T0)
        self.assertTrue(out["ok"])
        self.assertIn("psyche", out)
        row = eng.state.trust_of("u1")
        self.assertEqual(row["events"], 1)  # 同一状态对象上发生了信任累积
        self.assertGreaterEqual(len(eng.state.episodes), 1)

    def test_note_self_emits_event(self):
        hub, _ = make_hub(make_store())
        out = hub.note_self("技能", "会做酸汤鱼", kind="HABIT")
        self.assertTrue(out["ok"])
        self.assertTrue(hub.self_knowledge.knows("技能"))
        self.assertIn("SelfUpdated", [e["event_type"] for e in hub.events])

    def test_revise_identity_goes_through_audit_and_persists(self):
        store = make_store()
        hub, _ = make_hub(store)
        out = hub.revise_identity({"hometown": "贵州·德江"}, evidence="用户确认",
                                  actor="阿墨")
        self.assertTrue(out["ok"])
        self.assertEqual(hub.identity.version, 1)
        self.assertEqual(len(hub.identity.revisions), 1)
        self.assertIn("IdentityRevised", [e["event_type"] for e in hub.events])
        self.assertIn("core", store)  # 修正即落盘（审计不丢）


class IntimacyAndBoundaryTest(unittest.TestCase):
    """边界裁决读的是同一份 PsycheState.trust（不是另建一套关系账）。"""

    def test_intimacy_levels_from_trust(self):
        hub, eng = make_hub(make_store())
        st = eng.state
        st.trust["close_friend"] = {"level": 0.9, "events": 10}
        st.trust["mid"] = {"level": 0.7, "events": 1}
        self.assertEqual(hub.intimacy_of("close_friend"), TIER_CLOSE)
        self.assertEqual(hub.intimacy_of("mid"), TIER_ACQUAINTANCE)
        self.assertEqual(hub.intimacy_of("unknown"), TIER_STRANGER)
        self.assertEqual(hub.intimacy_of("墨辞烟"), TIER_INTIMATE)

    def test_boundary_check_uses_shared_trust(self):
        hub, eng = make_hub(make_store())
        eng.state.trust["u1"] = {"level": 0.9, "events": 10}
        out = hub.boundary.check("private_affairs", actor="u1")
        self.assertEqual(out["decision"], DECISION_DEFLECT)  # close < intimate
        self.assertEqual(out["tier"], TIER_CLOSE)
        out2 = hub.boundary.check("private_affairs", actor="阿墨")
        self.assertEqual(out2["decision"], DECISION_ALLOW)


class ProjectionTest(unittest.TestCase):
    """只读投影：九大系统各取所需，改不到状态本体。"""

    def test_project_readonly(self):
        hub, _ = make_hub(make_store())
        proj = hub.project("identity")
        proj["facts"]["name"] = "篡改"
        proj["values"].append("篡改")
        self.assertEqual(hub.identity.get_facts()["name"], "沈心沫")
        self.assertEqual(len(hub.project("identity")["values"]), 5)

    def test_project_all_keys(self):
        hub, _ = make_hub(make_store())
        proj = hub.project("all")
        for key in ("identity", "self", "continuity", "boundary",
                    "psyche", "relations", "memory"):
            self.assertIn(key, proj)

    def test_psyche_projection_empty_without_engine(self):
        hub = SharedCore(clock=lambda: T0)  # 无 engine：降级但不炸
        self.assertIsNone(hub.state())
        self.assertEqual(hub.project("psyche"), {})
        self.assertEqual(hub.project("memory"), {})
        out = hub.emit("user_message", umo="u1", text="在干嘛")
        self.assertTrue(out["ok"])
        self.assertNotIn("psyche", out)
        self.assertEqual(
            hub.boundary.check("intimate_address", actor="起哄的人")["decision"],
            DECISION_REFUSE)


class ContinuityWiringTest(unittest.TestCase):
    """事件驱动的连续性检查：越界发 ContinuityBreach。"""

    def test_breach_on_trait_jump(self):
        hub, eng = make_hub(make_store())
        first = hub.emit("user_message", umo="u1", text="你好", now=T0)
        self.assertTrue(first["continuity_ok"])  # 第一次 observe 定基线
        eng.state.traits["warmth"] += 0.5  # 单次跳变 >> 容忍度 0.20
        second = hub.emit("user_message", umo="u1", text="还在吗", now=T0)
        self.assertFalse(second["continuity_ok"])
        self.assertIn("ContinuityBreach", [e["event_type"] for e in hub.events])


class PersistenceAndRestartTest(unittest.TestCase):
    """Core 增量落盘 + 重启不变性验收（四组快照）。"""

    def test_core_increment_persistence_roundtrip(self):
        store = make_store()
        hub, _ = make_hub(store, with_engine=False)
        hub.note_self("技能", "会做饭")
        hub.revise_identity({"role": "智慧幻方科技集团董事长"}, evidence="用户确认")
        hub.boundary.check("intimate_address", actor="起哄的人")  # 产生越界记录
        hub.save(force=True)
        self.assertIn("core", store)

        hub2 = SharedCore(loader=lambda: store.get("core"), clock=lambda: T0)
        self.assertTrue(hub2.self_knowledge.knows("技能"))
        self.assertEqual(hub2.identity.version, 1)
        self.assertEqual(hub2.identity.get_facts()["role"], "智慧幻方科技集团董事长")
        self.assertEqual(len(hub2.identity.revisions), 1)
        self.assertEqual(len(hub2.boundary.violations), 1)
        # 落盘的身份修正不算越界（审计回放后基准跟进）
        self.assertTrue(hub2.continuity.observe(now=T0)["ok"])

    def test_restart_invariance_four_snapshots(self):
        store = make_store()
        hub1, eng1 = make_hub(store)
        # 先落盘一次（模拟正常关机）
        eng1.save(force=True)
        hub1.save(force=True)
        before = hub1.snapshot_four()

        # 无变化重启：身份/人格/关系/记忆四组必须一致
        hub2, _ = make_hub(store)
        ok, diff = hub2.verify_restart(before)
        self.assertTrue(ok, diff)

    def test_restart_after_events_preserves_state(self):
        store = make_store()
        hub1, eng1 = make_hub(store)
        hub1.emit("user_message", umo="u1", text="在干嘛", now=T0)
        hub1.emit("user_message", umo="u2", text="吃了吗", now=T0)
        hub1.note_self("习惯", "翻旧账")
        eng1.save(force=True)
        hub1.save(force=True)
        before = hub1.snapshot_four()

        hub2, eng2 = make_hub(store)
        ok, diff = hub2.verify_restart(before)
        self.assertTrue(ok, diff)
        # 关系真的持久化了（不是每次重建）
        self.assertEqual(set(hub2.state().trust.keys()), {"u1", "u2"})
        self.assertEqual(hub2.state().trust_of("u1")["events"],
                         hub1.state().trust_of("u1")["events"])

    def test_tampered_identity_fails_restart_check(self):
        store = make_store()
        hub1, eng1 = make_hub(store)
        eng1.save(force=True)
        hub1.save(force=True)
        before = hub1.snapshot_four()

        hub2, _ = make_hub(store)
        hub2.identity.facts["name"] = "别人"  # 重启后身份被篡改
        ok, diff = hub2.verify_restart(before)
        self.assertFalse(ok)
        self.assertTrue(diff)


class WiringTest(unittest.TestCase):
    """state_wiring.setup_core：挂到 plugin.amo_core，失败只降级。"""

    class FakeDB:
        def __init__(self):
            self.kv = {}

        def kv_get(self, key, default=None):
            return self.kv.get(key, default)

        def kv_set(self, key, value):
            self.kv[key] = value

    class FakePlugin:
        def __init__(self):
            self.db = WiringTest.FakeDB()

    def test_setup_core_mounts_hub(self):
        plugin = self.FakePlugin()
        hub = state_wiring.setup_core(plugin)
        self.assertIsInstance(hub, SharedCore)
        self.assertIs(plugin.amo_core, hub)
        # 幂等：重复调用返回同一个
        self.assertIs(state_wiring.setup_core(plugin), hub)
        self.assertIs(state_wiring.core_of(plugin), hub)
        out = state_wiring.core_emit(plugin, "user_message", umo="u1", text="hi")
        self.assertEqual(out.get("kind"), "user_message")

    def test_setup_core_without_db_degrades(self):
        class NoDb:
            pass
        plugin = NoDb()
        self.assertIsNone(state_wiring.setup_core(plugin))
        self.assertEqual(state_wiring.core_emit(plugin, "user_message"), {})


if __name__ == "__main__":
    unittest.main()