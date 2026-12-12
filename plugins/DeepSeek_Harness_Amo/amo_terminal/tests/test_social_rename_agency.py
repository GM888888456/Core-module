# -*- coding: utf-8 -*-
"""改名主体性 + 骂人机制回归测试（2026-12-06，Agent005）。

背景：``_social_apply_user_rename`` 原来是 admin/lover 白名单 → 直接
``core.change_nickname``，没有「她愿不愿意」；非白名单静默 ``return False``，
外人指挥改名连个回音都没有。用户口径：喜欢就改、不喜欢就不改（甚至骂回去）；
外人直接骂回。骂人机制本体在 ``hostility.py``（一直在跑），但示范全是
文明词冷嘲，小模型照抄示范，所以「记得她能骂、从没见过她骂」。

守住六件事：
1. owner（admin/lover）提的名字她喜欢 → 真改；
2. owner 提的名字她看不上（脏/土）→ 不改，且回一句骂的；
3. 非 owner 提改名 → 不改，直接骂回（不静默）；
4. 同一会话骂回有冷却，不变成复读机；
5. 骂人示范里有真脏字、授权里有「脏字要真说出口」、人格里有 baseline 带刺；
6. 开关关掉时退回旧行为（owner 直接改 / 非 owner 静默），方便回滚。
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from amo_core.social_link import SocialLinkMixin, judge_rename, SNUB_STRANGER_LINES  # noqa: E402


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, path))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def read(path):
    with open(os.path.join(ROOT, path), encoding="utf-8") as handle:
        return handle.read()


HOSTILITY = load("amo_hostility_agency_test", "amo_core/hostility.py")


def sent_text(thing):
    """从 send() 收到的对象取纯文本：容器里是 MessageChain（整体 str 是 repr，
    拿去 assertIn 纯文本列表必挂），测试桩里是纯字符串。两种都取到真正的文本。"""
    text = getattr(thing, "text", None)
    if isinstance(text, str):
        return text
    getter = getattr(thing, "get_plain_text", None)
    if callable(getter):
        return getter()
    chain = getattr(thing, "chain", None)
    if chain:
        return "".join(getattr(comp, "text", "") for comp in chain)
    return str(thing)


class FakeCore:
    def __init__(self):
        self.calls = []

    async def change_nickname(self, name, source="", reason=""):
        self.calls.append((name, source, reason))
        return type("R", (), {"status": "ok", "reason": ""})()


class FakeEvent:
    def __init__(self, text, uid="900001", umo="GroupId:12345"):
        self.message_str = text
        self._uid = uid
        self.unified_msg_origin = umo
        self.sent = []

    def get_self_id(self):
        return "self-uid"

    def is_private_chat(self):
        return False

    async def send(self, thing):
        self.sent.append(thing)


class Host(SocialLinkMixin):
    def __init__(self, core=None, cfg=None, admin=()):
        self._core = core if core is not None else FakeCore()
        self._lover = {"阿墨": "owner-uid"}
        self.admin_uids = set(admin)
        self._cfg = dict(cfg or {})
        self.spawned = []

    def cfg_bool(self, key, default=False):
        return self._cfg.get(key, default)

    def cfg_int(self, key, default=0):
        return self._cfg.get(key, default)

    def _canonical_uid(self, event):
        return str(getattr(event, "_uid", "") or "")

    def _lover_aliases(self):
        return dict(self._lover)

    def _social_core(self):
        return self._core

    def _spawn(self, coro):
        self.spawned.append(coro)
        return None


class JudgeRenameTest(unittest.TestCase):
    def test_taste_name_is_welcome(self):
        for name in ("墨辞雪", "雪沫", "月璃"):
            willing, line, verdict = judge_rename(name)
            self.assertTrue(willing, name)
            self.assertEqual(verdict, "like", name)
            self.assertTrue(line)

    def test_neutral_name_grudgingly_ok(self):
        willing, line, verdict = judge_rename("团团")
        self.assertTrue(willing)
        self.assertEqual(verdict, "ok")

    def test_vulgar_name_refused_with_snark(self):
        for name in ("傻逼沫", "丑八怪", "骚货"):
            willing, line, verdict = judge_rename(name)
            self.assertFalse(willing, name)
            self.assertEqual(verdict, "vulgar", name)
            self.assertTrue(line)

    def test_tacky_name_refused(self):
        willing, line, verdict = judge_rename("铁柱")
        self.assertFalse(willing)
        self.assertEqual(verdict, "tacky")
        self.assertTrue(line)

    def test_empty_name_refused(self):
        willing, _line, verdict = judge_rename("")
        self.assertFalse(willing)
        self.assertEqual(verdict, "vulgar")


class OwnerWillingnessTest(unittest.IsolatedAsyncioTestCase):
    async def test_owner_good_name_changes(self):
        host = Host()
        event = FakeEvent("改名叫墨辞雪", uid="owner-uid")
        host._social_note_message(event)
        await asyncio.gather(*host.spawned)
        self.assertEqual(len(host._core.calls), 1)
        self.assertEqual(host._core.calls[0][0], "墨辞雪")
        self.assertEqual(host._core.calls[0][1], "user_requested")
        # 愿意改就直接改，不另发一句
        self.assertEqual(event.sent, [])

    async def test_owner_bad_name_not_changed_but_snarked(self):
        host = Host()
        event = FakeEvent("改名叫丑八怪", uid="owner-uid")
        host._social_note_message(event)
        await asyncio.gather(*host.spawned)
        # 她看不上 → 不改
        self.assertEqual(host._core.calls, [])
        # 但要骂回去（回一句拒绝的话）
        self.assertEqual(len(event.sent), 1)
        self.assertTrue(str(event.sent[0]).strip())

    async def test_admin_uid_also_owner(self):
        host = Host(admin={"admin-uid"})
        event = FakeEvent("改名叫团团", uid="admin-uid")
        host._social_note_message(event)
        await asyncio.gather(*host.spawned)
        self.assertEqual(len(host._core.calls), 1)

    async def test_switch_off_falls_back_to_blind_apply(self):
        host = Host(cfg={"social_rename_will": False})
        event = FakeEvent("改名叫丑八怪", uid="owner-uid")
        host._social_note_message(event)
        await asyncio.gather(*host.spawned)
        # 开关关了 → 旧行为：愿意不愿意都改
        self.assertEqual(len(host._core.calls), 1)
        self.assertEqual(event.sent, [])


class StrangerSnubTest(unittest.IsolatedAsyncioTestCase):
    async def test_stranger_rename_snarked_not_applied(self):
        host = Host()
        event = FakeEvent("改名叫小甜甜", uid="900001")
        host._social_note_message(event)
        await asyncio.gather(*host.spawned)
        self.assertEqual(host._core.calls, [])
        self.assertEqual(len(event.sent), 1)
        self.assertIn(sent_text(event.sent[0]), SNUB_STRANGER_LINES)

    async def test_snub_has_cooldown(self):
        host = Host()
        first = FakeEvent("改名叫小甜甜", uid="900001")
        host._social_note_message(first)
        await asyncio.gather(*host.spawned)
        host.spawned.clear()
        second = FakeEvent("改名叫小甜甜", uid="900001")
        host._social_note_message(second)
        await asyncio.gather(*host.spawned)
        # 同一会话 30 秒内第二次 → 不再骂（防复读机/刷屏）
        self.assertEqual(second.sent, [])
        self.assertEqual(len(first.sent), 1)

    async def test_snub_switch_off_is_silent(self):
        host = Host(cfg={"social_snub_strangers": False})
        event = FakeEvent("改名叫小甜甜", uid="900001")
        host._social_note_message(event)
        await asyncio.gather(*host.spawned)
        self.assertEqual(host._core.calls, [])
        self.assertEqual(event.sent, [])


class SwearingMechanismTest(unittest.TestCase):
    def test_samples_carry_real_profanity(self):
        # 病根：示范全是文明词，小模型照抄 → 永远看不到她骂人
        joined = "".join(HOSTILITY._SAMPLES["辱骂"]) + "".join(HOSTILITY._SAMPLES["他闹你"])
        self.assertRegex(joined, r"(傻逼|妈的|滚蛋|放屁|臭)")

    def test_authorization_demands_real_profanity(self):
        self.assertIn("脏字要真说出口", HOSTILITY._RULES)
        hint = HOSTILITY.build_hint({"level": 2, "kind": "辱骂"}, True)
        self.assertIn("可以凶", hint)
        self.assertIn("「", hint)

    def test_level_still_gates_authorization(self):
        self.assertEqual(HOSTILITY.build_hint({"level": 0, "kind": ""}, True), "")

    def test_persona_has_baseline_thorn(self):
        core = read("amo_core/persona_core.py")
        self.assertIn("嘴上带刺", core)
        self.assertIn("滚", core)
        self.assertIn("妈的", core)


if __name__ == "__main__":
    unittest.main()