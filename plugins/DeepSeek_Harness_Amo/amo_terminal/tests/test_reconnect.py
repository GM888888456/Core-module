# -*- coding: utf-8 -*-
"""2026-12-03：断线补偿。

现场：AstrBot 11:42:58 重启，NapCat 反连到 11:43:28 才回来；他 11:43:26 发的
「群里有几个低等鱼」NapCat 收到了、AstrBot 没收到，插件连 `[来]` 都没有。
这里测：只补「叫她 + 5 分钟以内」的，旧消息、闲聊、自己的消息都不补。
"""
import os
import sys
import time
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from amo_core import reconnect  # noqa: E402

SELF_ID = "3227611198"
HIS_ID = "3261748099"
GROUP = "1055679275"


def group_raw(mid, ts, text="群里有几个低等鱼", at_self=True, uid=HIS_ID, name="墨辞烟"):
    chain = []
    if at_self:
        chain.append({"type": "at", "data": {"qq": SELF_ID}})
    chain.append({"type": "text", "data": {"text": " " + text}})
    return {
        "message_id": mid,
        "time": int(ts),
        "sender": {"user_id": int(uid), "card": name, "nickname": name},
        "message": chain,
    }


class FakeBot:
    def __init__(self):
        self.down = False
        self.history = []
        self.calls = []

    async def call_action(self, action, **kwargs):
        self.calls.append((action, kwargs))
        if action == "get_login_info":
            if self.down:
                raise RuntimeError("websocket closed")
            return {"user_id": int(SELF_ID), "nickname": "晓辞沫"}
        if action in ("get_group_msg_history", "get_friend_msg_history"):
            if self.down:
                raise RuntimeError("websocket closed")
            return {"messages": list(self.history)}
        return {}


class FakeInst:
    def __init__(self, bot):
        self.bot = bot
        self.replayed = []

    def meta(self):
        return types.SimpleNamespace(name="aiocqhttp")

    def get_client(self):
        return self.bot

    async def handle_msg(self, message):
        self.replayed.append(message)


class FakePlugin:
    def __init__(self, inst, umos=None):
        self.context = types.SimpleNamespace(
            platform_manager=types.SimpleNamespace(get_insts=lambda: [inst]))
        self.bot_name = "沈心沫"
        self.bot_aliases = ["晓辞沫", "心沫"]
        umos = list(umos or ["aiocqhttp:GroupMessage:" + GROUP])
        # 会话来源：上一次说话的会话 + 社交圈群名单（插件自己的 messages 表是空的）
        self._last_umo = umos[0]
        groups = []
        for umo in umos:
            parts = str(umo).split(":")
            if len(parts) >= 3 and parts[1] == "GroupMessage":
                groups.append({"id": parts[2]})
        self._kv = {reconnect.ReconnectWatcher.CIRCLE_KEY: {"groups": groups}}
        self.db = types.SimpleNamespace(
            kv_get=lambda key, default=None: self._kv.get(key, default),
            kv_set=lambda key, value: self._kv.__setitem__(key, value),
        )


def make(umos=None):
    bot = FakeBot()
    inst = FakeInst(bot)
    plugin = FakePlugin(inst, umos)
    watcher = reconnect.ReconnectWatcher()
    return bot, inst, plugin, watcher


async def tick(watcher, plugin):
    watcher.last_probe = 0.0          # 绕过 20 秒节流
    return await watcher.tick(plugin)


class SegmentTest(unittest.TestCase):
    def test_segment_text_and_at(self):
        raw = group_raw(1, 1_700_000_000)
        self.assertEqual(reconnect.segment_text(raw), "群里有几个低等鱼")
        self.assertEqual(reconnect.at_targets(raw), {SELF_ID})

    def test_image_placeholder(self):
        raw = {"message_id": 2, "time": 1, "sender": {"user_id": 1},
               "message": [{"type": "image", "data": {}}]}
        self.assertEqual(reconnect.segment_text(raw), "[图片]")

    def test_parse_item_keeps_fields(self):
        item = reconnect.parse_item(group_raw(7, 1_700_000_001), group_id=GROUP)
        self.assertEqual(item["message_id"], "7")
        self.assertEqual(item["uid"], HIS_ID)
        self.assertEqual(item["group_id"], GROUP)
        self.assertEqual(item["text"], "群里有几个低等鱼")


class ForMeTest(unittest.TestCase):
    def test_at_counts(self):
        item = reconnect.parse_item(group_raw(1, 1), group_id=GROUP)
        self.assertTrue(reconnect.is_for_me(item, SELF_ID, ["晓辞沫"]))

    def test_plain_group_chatter_is_not_for_me(self):
        item = reconnect.parse_item(group_raw(1, 1, text="今天吃什么", at_self=False), group_id=GROUP)
        self.assertFalse(reconnect.is_for_me(item, SELF_ID, ["晓辞沫"]))

    def test_name_in_text_counts(self):
        item = reconnect.parse_item(group_raw(1, 1, text="晓辞沫在吗", at_self=False), group_id=GROUP)
        self.assertTrue(reconnect.is_for_me(item, SELF_ID, ["晓辞沫"]))

    def test_private_always_for_me(self):
        raw = group_raw(1, 1, at_self=False, text="干嘛呢")
        item = reconnect.parse_item(raw, friend_id=HIS_ID)
        self.assertTrue(reconnect.is_for_me(item, SELF_ID, []))


class WatcherTest(unittest.IsolatedAsyncioTestCase):
    async def test_first_tick_only_records_state(self):
        bot, inst, plugin, watcher = make()
        self.assertEqual(await tick(watcher, plugin), 0)
        self.assertTrue(watcher.ok)
        self.assertEqual(inst.replayed, [])

    async def test_replays_message_missed_during_outage(self):
        bot, inst, plugin, watcher = make()
        await tick(watcher, plugin)                     # 连上
        bot.down = True
        await tick(watcher, plugin)                     # 掉线
        self.assertFalse(watcher.ok)
        bot.down = False
        now = time.time()
        watcher.down_since = now - 120
        bot.history = [group_raw(1001, now - 60)]
        self.assertEqual(await tick(watcher, plugin), 1)
        self.assertEqual(len(inst.replayed), 1)
        msg = inst.replayed[0]
        self.assertEqual(msg.message_str, "群里有几个低等鱼")
        self.assertEqual(msg.group.group_id, GROUP)
        self.assertEqual(msg.message_id, "1001")

    async def test_old_and_plain_messages_are_not_replayed(self):
        bot, inst, plugin, watcher = make()
        await tick(watcher, plugin)
        bot.down = True
        await tick(watcher, plugin)
        bot.down = False
        now = time.time()
        watcher.down_since = now - 900
        bot.history = [
            group_raw(2001, now - 600),                             # 太旧
            group_raw(2002, now - 30, text="今天吃什么", at_self=False),  # 没叫她
        ]
        self.assertEqual(await tick(watcher, plugin), 0)
        self.assertEqual(inst.replayed, [])

    async def test_same_message_only_once(self):
        bot, inst, plugin, watcher = make()
        await tick(watcher, plugin)
        now = time.time()
        bot.history = [group_raw(3001, now - 30)]
        watcher.down_since = now - 120
        watcher.ok = False
        self.assertEqual(await tick(watcher, plugin), 1)
        watcher.down_since = now - 120
        watcher.ok = False
        self.assertEqual(await tick(watcher, plugin), 0)
        self.assertEqual(len(inst.replayed), 1)

    async def test_private_history_is_replayed(self):
        bot, inst, plugin, watcher = make(umos=["aiocqhttp:FriendMessage:" + HIS_ID])
        await tick(watcher, plugin)
        bot.down = True
        await tick(watcher, plugin)
        bot.down = False
        now = time.time()
        watcher.down_since = now - 90
        raw = group_raw(4001, now - 40, at_self=False, text="在吗")
        bot.history = [raw]
        self.assertEqual(await tick(watcher, plugin), 1)
        self.assertEqual(inst.replayed[0].session_id, HIS_ID)

    async def test_replay_cap(self):
        bot, inst, plugin, watcher = make()
        await tick(watcher, plugin)
        bot.down = True
        await tick(watcher, plugin)
        bot.down = False
        now = time.time()
        watcher.down_since = now - 200
        bot.history = [group_raw(5000 + i, now - 20 - i) for i in range(5)]
        self.assertEqual(await tick(watcher, plugin), reconnect.MAX_REPLAY)
        self.assertEqual(len(inst.replayed), reconnect.MAX_REPLAY)


if __name__ == "__main__":
    unittest.main()
