# -*- coding: utf-8 -*-
"""照片之外的动作类型：主体性同意闸测试（2026-12-06 agency-consent）。

用户口径：「Amo 是主体啊？」——Amo（插件运行时）＝主体：持状态、decide、
consent、知晓；LLM＝语言工具。照片同意闸（test_photo_consent.py）之外，
把同意闸/主体性审计扩展到四类动作：
① 主动消息/发起话题：LLM 的 send=True 只是候选，发送前 Amo 状态层复核
   （_proactive_send_recheck：睡下/他说话/欠回复/静默→作废）；
② 日程/计划变更：只认主人/恋人的话（sender_scope_ok），改完写知晓记忆
   （她不能「不知道自己的日程被改了」）；顺带回归 amo_core 拆分重构时
   self.state.schedule 写错导致整条兜底路径哑掉的 bug；
③ 记忆写入/修订：LLM 没有直写记忆的工具（源码级校验）；
④ 换装/承诺兑现：源码级校验 consent_gate 接线仍在（photo-consent 已修）。
"""

from __future__ import annotations

import importlib.util
import os
import sys
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def _stub_astrbot():
    """桩 astrbot：只补 sys.modules 里缺的子模块（同 test_photo_consent）。"""

    class StubModule(types.ModuleType):
        def __getattr__(self, name):
            if name.startswith("__"):
                raise AttributeError(name)
            if name == "logger":
                import logging
                obj = logging.getLogger("amo_stub")
            else:
                obj = type(name, (), {})
            setattr(self, name, obj)
            return obj

    class Finder:
        def find_module(self, fullname, path=None):
            if fullname == "astrbot" or fullname.startswith("astrbot."):
                if fullname not in sys.modules:
                    return self
            return None

        def load_module(self, fullname):
            if fullname in sys.modules:
                return sys.modules[fullname]
            mod = StubModule(fullname)
            mod.__path__ = []
            sys.modules[fullname] = mod
            return mod

    sys.meta_path.insert(0, Finder())


_stub_astrbot()

import schedule_change as SC  # noqa: E402
from amo_core import human_state as HS  # noqa: E402
from amo_core import ticker as TK  # noqa: E402


# ---------------------------------------------------------------------------
# ① 主动消息：发送前的 Amo 状态复核
# ---------------------------------------------------------------------------

class TestProactiveSendRecheck(unittest.TestCase):
    """LLM 的 send=True 只是候选；发之前 Amo 状态层再核一遍。"""

    def _make(self, *, sleeping=False, just_talked=False, pending=False,
              quiet=False):
        obj = object.__new__(TK.TickerMixin)
        obj.cfg_str = lambda key, default=None: "23:30-07:30"
        obj._sleeping_now = lambda: sleeping
        obj._proactive_user_just_talked = lambda profile, now: just_talked
        obj._pending_still_blocking = lambda uid, profile, now: pending
        real_quiet = TK.quiet_now
        TK.quiet_now = lambda spec: quiet
        self.addCleanup(setattr, TK, "quiet_now", real_quiet)
        return obj

    def test_clear_passes(self):
        why = self._make()._proactive_send_recheck({"uid": "u1"})
        self.assertEqual(why, "")

    def test_sleeping_blocks(self):
        why = self._make(sleeping=True)._proactive_send_recheck({"uid": "u1"})
        self.assertTrue(why)
        self.assertIn("睡", why)

    def test_quiet_hours_block(self):
        why = self._make(quiet=True)._proactive_send_recheck({"uid": "u1"})
        self.assertTrue(why)

    def test_user_just_talked_blocks(self):
        why = self._make(just_talked=True)._proactive_send_recheck({"uid": "u1"})
        self.assertTrue(why)

    def test_pending_blocks(self):
        why = self._make(pending=True)._proactive_send_recheck({"uid": "u1"})
        self.assertTrue(why)

    def test_wired_into_maybe_proactive(self):
        """复核闸必须接在 _maybe_proactive 的发送路径上（源码级）。"""
        path = os.path.join(ROOT, "amo_core", "ticker.py")
        with open(path, "r", encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn("_proactive_send_recheck", src)
        # 调用点在 _maybe_proactive 体内（decide_proactive 之后、发送之前）
        body = src.split("async def _maybe_proactive", 1)[1]
        body = body.split("async def ", 1)[0]
        self.assertIn("_proactive_send_recheck(profile)", body)


# ---------------------------------------------------------------------------
# ② 日程/计划变更：谁的话算数＋改完她要知道
# ---------------------------------------------------------------------------

class _FakeEvent:
    def __init__(self, private=False, lover=False, admin=False, broken=False):
        self._private = private
        self._lover = lover
        self._admin = admin
        self._broken = broken

    def is_private_chat(self):
        if self._broken:
            raise RuntimeError("no session type")
        return self._private

    def is_admin(self):
        return self._admin

    @property
    def amo_sender_is_lover(self):
        return self._lover


class TestSenderScope(unittest.TestCase):
    def test_private_ok(self):
        self.assertTrue(SC.sender_scope_ok(_FakeEvent(private=True)))

    def test_group_lover_ok(self):
        self.assertTrue(SC.sender_scope_ok(_FakeEvent(lover=True)))

    def test_group_admin_ok(self):
        self.assertTrue(SC.sender_scope_ok(_FakeEvent(admin=True)))

    def test_group_stranger_blocked(self):
        """群里无关人的话只当聊天，不改她的日程（11-22 上班纠偏事故同根）。"""
        self.assertFalse(SC.sender_scope_ok(_FakeEvent()))

    def test_unknown_session_falls_open(self):
        """判不出会话类型时按旧行为放行，不误伤主链路。"""
        self.assertTrue(SC.sender_scope_ok(_FakeEvent(broken=True)))


class _StubDB:
    def __init__(self, items=None):
        self.items = list(items or [])
        self.kv = {}
        self.saved = []
        self.memory_writes = []

    def kv_get(self, key, default=None):
        return self.kv.get(key, default)

    def kv_set(self, key, value):
        self.kv[key] = value

    def get_schedule(self, day):
        return list(self.items)

    def save_schedule(self, day, items):
        self.saved.append((day, list(items)))

    def list_profiles(self, limit=1):
        return [{"uid": "u1"}]

    async def _write_memory_checked(self, uid, content, kind="fact", tier=1,
                                    scope="private", group_id="", metadata=None):
        self.memory_writes.append({"uid": uid, "content": content, "kind": kind})
        return True


class _StubPlugin:
    def __init__(self, db):
        self.db = db

    async def _write_memory_checked(self, uid, content, kind="fact", tier=1,
                                    scope="private", group_id="", metadata=None):
        return await self.db._write_memory_checked(uid, content, kind, tier,
                                                   scope, group_id, metadata)


class TestScheduleChangeAwareness(unittest.TestCase):
    """兜底改日程路径：只认主人的话＋改完写知晓记忆（她不能无感）。"""

    def _state(self, items):
        db = _StubDB(items)
        plugin = _StubPlugin(db)
        state = object.__new__(HS.HumanState)
        state.p = plugin
        state.db = db
        state.schedule = {}
        return state, db

    def _patch_detect(self, tc, change, new_items):
        tc.addCleanup(setattr, HS, "detect_schedule_change",
                      HS.detect_schedule_change)
        tc.addCleanup(setattr, HS, "apply_sched_change", HS.apply_sched_change)
        tc.addCleanup(setattr, SC, "hold_change", SC.hold_change)
        HS.detect_schedule_change = lambda text: change
        HS.apply_sched_change = lambda items, ch, now, **kw: new_items
        SC.hold_change = lambda change, items, now: (True, "")

    def test_applies_and_she_knows(self):
        import asyncio
        day = HS._clock_now().date().isoformat()
        items = [{"start": "09:00", "end": "10:00", "activity": "逛商场",
                  "place": "商场", "category": "play"}]
        state, db = self._state(items)
        change = {"activity": "往他那儿去", "place": "他那儿",
                  "category": "rest", "kind": "visit"}
        new_items = items + [{"start": "10:00", "end": "10:30",
                              "activity": "往他那儿去", "place": "他那儿",
                              "category": "rest"}]
        self._patch_detect(self, change, new_items)
        asyncio.run(state._apply_user_schedule_change("private:u1", "过来吧"))
        # 日程真改了（回归：重构后 self.state.schedule 曾让整条路径哑掉）
        self.assertTrue(db.saved, "兜底路径应真的改日程")
        # Amo 知晓：改完写进她的记忆，不是无感改她的状态
        self.assertEqual(len(db.memory_writes), 1)
        self.assertIn("往他那儿去", db.memory_writes[0]["content"])
        self.assertEqual(db.memory_writes[0]["kind"], "event")

    def test_hold_rejected_no_change_no_memory(self):
        import asyncio
        state, db = self._state(
            [{"start": "09:00", "end": "10:00", "activity": "上班",
              "place": "公司", "category": "work"}])
        change = {"activity": "按他说的换个地方", "place": "外面",
                  "category": "rest", "kind": "outing"}
        self._patch_detect(self, change, None)
        SC.hold_change = lambda change, items, now: (False, "上班时段不挪")
        asyncio.run(state._apply_user_schedule_change("group:g1", "去超市"))
        self.assertFalse(db.saved)
        self.assertFalse(db.memory_writes)

    def test_wired_with_scope_gate_in_main(self):
        """main.py 的兜底调用必须先过 sender_scope_ok（源码级）。"""
        path = os.path.join(ROOT, "main.py")
        with open(path, "r", encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn("sender_scope_ok", src)
        gate_at = src.index("sender_scope_ok")
        call_at = src.index("_apply_user_schedule_change(",
                            src.index("_maybe_user_move"))
        self.assertLess(gate_at, call_at)


# ---------------------------------------------------------------------------
# ③ 记忆写入/修订：LLM 没有直写入口（源码级审计断言）
# ---------------------------------------------------------------------------

class TestMemoryNoLLMDirectWrite(unittest.TestCase):
    def test_no_llm_tool_writes_memory(self):
        """全部 LLM 工具清单里不得出现记忆写入/修订类工具。"""
        path = os.path.join(ROOT, "main.py")
        with open(path, "r", encoding="utf-8") as fh:
            src = fh.read()
        tools = []
        for line in src.splitlines():
            line = line.strip()
            if line.startswith("@filter.llm_tool"):
                tools.append(line)
        self.assertTrue(tools, "应能扫到 LLM 工具清单")
        joined = "\n".join(tools).lower()
        for banned in ("memory", "remember", "forget", "knowledge", "schedule"):
            self.assertNotIn(banned, joined)

    def test_memory_write_gated_by_prepare(self):
        """写记忆必须过 _mem_prepare 闸（Amo 名下，不是 LLM 直写）。"""
        path = os.path.join(ROOT, "amo_core", "memory_ops.py")
        with open(path, "r", encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn("_mem_prepare", src)


# ---------------------------------------------------------------------------
# ④ 换装/承诺兑现：consent_gate 接线仍在（源码级回归）
# ---------------------------------------------------------------------------

class TestOutfitPromiseWiring(unittest.TestCase):
    def test_consent_gate_still_wired(self):
        checks = {
            os.path.join(ROOT, "amo_core", "vitals.py"):
                ["consent_gate", "register_consent", "note_action"],
            os.path.join(ROOT, "amo_core", "media.py"):
                ["consent_gate", "consent_blocked", "note_action"],
            os.path.join(ROOT, "draw_engine.py"):
                ["consent_gate", "register_consent"],
        }
        for path, needles in checks.items():
            with open(path, "r", encoding="utf-8") as fh:
                src = fh.read()
            for needle in needles:
                self.assertIn(needle, src, "%s 缺 %s" % (path, needle))

    def test_settle_outfit_reply_mediated(self):
        """「她嘴里说换好了」仍由 Amo 核状态后才真换（私聊＋在家＋本轮请求）。"""
        path = os.path.join(ROOT, "amo_core", "misc.py")
        with open(path, "r", encoding="utf-8") as fh:
            src = fh.read()
        body = src.split("async def _settle_outfit_reply", 1)[1]
        body = body.split("def ", 1)[0]
        self.assertIn("amo_outfit_request", body)
        self.assertIn("is_private_chat", body)
        self.assertIn("at_home", body)
        self.assertIn("_change_outfit_now", body)

    def test_subject_principle_documented(self):
        """consent_gate 模块注释里必须有主体性审计矩阵（防后人再把 LLM 当主体）。"""
        path = os.path.join(ROOT, "amo_core", "consent_gate.py")
        with open(path, "r", encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn("主体性审计矩阵", src)
        self.assertIn("Amo＝主体", src)
        self.assertIn("LLM＝语言工具", src)


if __name__ == "__main__":
    unittest.main(verbosity=2)