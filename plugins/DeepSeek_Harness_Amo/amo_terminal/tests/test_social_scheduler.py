# -*- coding: utf-8 -*-
"""自主调度：预算、判重、隐私、点赞/评论、改名下限。"""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from amo_social.core import SocialCore  # noqa: E402
from amo_social.scheduler.social_decision import Decision, NicknameDecision  # noqa: E402

ACCOUNT = "3227611198"


class FakeBot:
    def __init__(self, nickname="晓辞沫"):
        self.nickname = nickname
        self.calls = []
        self.my_feeds = []
        self.friend_feeds = []

    async def call_action(self, action, **params):
        self.calls.append((action, dict(params)))
        if action == "get_login_info":
            return {"retcode": 0, "data": {"user_id": ACCOUNT, "nickname": self.nickname}}
        if action == "set_qq_profile":
            self.nickname = str(params.get("nickname") or "")
            return {"retcode": 0, "data": None}
        if action == "send_qzone_msg":
            feed = {"tid": "new-tid", "content": params.get("content"),
                    "time": 1700000200, "comment_num": 0, "is_private": False, "images": []}
            self.my_feeds.insert(0, feed)
            return {"retcode": 0, "data": {"tid": "new-tid", "time": 1700000200}}
        if action == "get_qzone_msg_list":
            return {"retcode": 0, "data": {"total": len(self.my_feeds),
                                           "msglist": self.my_feeds}}
        if action == "get_qzone_feeds":
            return {"retcode": 0, "data": {"feeds": self.friend_feeds, "has_more": False,
                                           "next_cursor": None}}
        if action == "get_qzone_msg_detail":
            return {"retcode": 0, "data": {"tid": params.get("tid"), "comments": []}}
        return {"retcode": 0, "data": None}


class FakeDB:
    def __init__(self, folder):
        self.path = os.path.join(folder, "amo_forever.db")


class FakePlugin:
    def __init__(self, folder, bot):
        self.db = FakeDB(folder)
        self.persona_name = "沈晓沫"
        self.bot_name = "沈晓沫"
        self.bot_aliases = ["沫沫"]
        self._self_nickname = "晓辞沫"
        self._social_self_uid = ACCOUNT
        self._social_bot = bot
        self.admin_uids = set()
        self.state = None

    def cfg_bool(self, key, default=False):
        if key in ("social_enabled", "social_scheduler_enabled", "social_autopost_enabled",
                   "social_interact_enabled", "social_nickname_autonomy"):
            return True
        return default

    def cfg_int(self, key, default=0):
        return default

    def cfg_str(self, key, default=""):
        return default

    def _lover_aliases(self):
        return {}


class FakeDecision:
    def __init__(self, publish=None, interact=None, nickname=None):
        self.publish = publish or Decision("skip", "", "没想发", 0.2)
        self.interact = interact or Decision("skip", "", "没兴趣", 0.1)
        self.nickname = nickname or NicknameDecision(False, "", "不想换", 0.1)

    async def decide_publish(self, identity, life_lines):
        return self.publish

    async def decide_interaction(self, feed, identity):
        return self.interact

    async def decide_nickname(self, identity, life_lines, days_since=None):
        return self.nickname


class SchedulerTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.bot = FakeBot()
        self.plugin = FakePlugin(self.tmp.name, self.bot)
        self.core = SocialCore(self.plugin, data_dir=self.tmp.name)
        self.core.sync.reset_throttle()

    def tearDown(self):
        self.core.db.close()
        self.tmp.cleanup()

    def reset_timers(self):
        scheduler = self.core.scheduler
        scheduler._last_publish_check = 0
        scheduler._last_interact_check = 0
        scheduler._last_nickname_check = 0

    async def bootstrap(self):
        await self.core.sync.sync(ACCOUNT, persona_name="沈晓沫", force=True)

    async def test_publish_success_and_daily_budget(self):
        await self.bootstrap()
        self.core.decision = FakeDecision(
            publish=Decision("publish", "今天路过花溪，晚霞很好看。", "晚霞", 0.9))
        result = await self.core.scheduler.tick()
        self.assertEqual(result["publish"]["status"], "published")
        sends = [c for c in self.bot.calls if c[0] == "send_qzone_msg"]
        self.assertEqual(len(sends), 1)
        self.reset_timers()
        second = await self.core.scheduler.tick()
        self.assertEqual(second["publish"]["skipped"], "daily_max")

    async def test_publish_skips_low_confidence(self):
        await self.bootstrap()
        self.core.decision = FakeDecision(
            publish=Decision("publish", "随便发一句", "手痒", 0.4))
        result = await self.core.scheduler.tick()
        self.assertEqual(result["publish"]["action"], "skip")
        self.assertEqual([c for c in self.bot.calls if c[0] == "send_qzone_msg"], [])

    async def test_publish_privacy_blocked(self):
        await self.bootstrap()
        self.core.decision = FakeDecision(
            publish=Decision("publish", "他的电话是 13800138000", "记一下", 0.95))
        result = await self.core.scheduler.tick()
        self.assertEqual(result["publish"]["status"], "rejected")
        self.assertEqual([c for c in self.bot.calls if c[0] == "send_qzone_msg"], [])

    async def test_like_friend_feed_once(self):
        await self.bootstrap()
        self.core.social_repo.upsert_feed({
            "external_feed_id": "feed-key-1", "uin": "10002", "nickname": "好友",
            "tid": "post-1", "content": "今天拍到了晚霞", "published_ts": int(time.time()),
        })
        self.core.decision = FakeDecision(interact=Decision("like", "", "好看", 0.8))
        result = await self.core.scheduler.tick()
        likes = [c for c in self.bot.calls if c[0] == "like_qzone"]
        self.assertEqual(len(likes), 1)
        self.assertEqual(result["interactions"][0]["action"], "like")
        self.reset_timers()
        await self.core.scheduler.tick()
        self.assertEqual(len([c for c in self.bot.calls if c[0] == "like_qzone"]), 1)

    async def test_comment_friend_feed(self):
        await self.bootstrap()
        self.core.social_repo.upsert_feed({
            "external_feed_id": "feed-key-1", "uin": "10002", "nickname": "好友",
            "tid": "post-1", "content": "今天拍到了晚霞", "published_ts": int(time.time()),
        })
        self.core.decision = FakeDecision(interact=Decision("comment", "这晚霞真好看", "想接一句", 0.8))
        result = await self.core.scheduler.tick()
        self.assertEqual(result["interactions"][0]["action"], "comment")
        self.assertEqual([c for c in self.bot.calls if c[0] == "comment_qzone"][0][1]["content"],
                         "这晚霞真好看")

    async def test_advertisement_feed_is_skipped_without_model(self):
        await self.bootstrap()
        self.core.social_repo.upsert_feed({
            "external_feed_id": "advertisement_outlink_0", "uin": "", "nickname": "",
            "tid": "", "content": "广告 关闭 高爆传奇", "published_ts": int(time.time()),
        })
        self.core.decision = FakeDecision(interact=Decision("like", "", "手滑", 0.99))
        result = await self.core.scheduler.tick()
        self.assertEqual(result["interactions"][0]["skipped"], "ad_or_empty")
        self.assertEqual([c for c in self.bot.calls if c[0] == "like_qzone"], [])

    async def test_own_feed_is_skipped(self):
        await self.bootstrap()
        self.core.social_repo.upsert_feed({
            "external_feed_id": "own-1", "uin": ACCOUNT, "nickname": "晓辞沫",
            "tid": "own-post", "content": "我自己发的说说", "published_ts": int(time.time()),
        })
        self.core.decision = FakeDecision(interact=Decision("like", "", "自己赞自己", 0.9))
        result = await self.core.scheduler.tick()
        self.assertEqual(result["interactions"][0]["skipped"], "own_feed")
        self.assertEqual([c for c in self.bot.calls if c[0] == "like_qzone"], [])

    async def test_nickname_can_change_any_time(self):
        """2026-12-04 用户口径：昵称跟名字不一样，随时能换，没有天数下限。"""
        await self.bootstrap()
        self.core.decision = FakeDecision(
            nickname=NicknameDecision(True, "沫沫", "想换个更短的", 0.9))
        result = await self.core.scheduler.tick()
        self.assertEqual(result["nickname"]["status"], "changed")
        self.assertEqual(self.bot.nickname, "沫沫")
        # 同一天接着再换一次也得能换（request_id 不能再把一天锁成一次）
        self.reset_timers()
        self.core.decision = FakeDecision(
            nickname=NicknameDecision(True, "沫酱", "又想换了", 0.9))
        second = await self.core.scheduler.tick()
        self.assertEqual(second["nickname"]["status"], "changed")
        self.assertEqual(self.bot.nickname, "沫酱")

    async def test_nickname_floor_only_when_configured(self):
        """留一个 opt-in 的硬下限：只有显式配了 >0 天才拦。"""
        await self.bootstrap()
        self.core.db.execute(
            "UPDATE amo_identity_events SET created_ts=? WHERE event_type='identity_created'",
            (time.time() - 3 * 86400,))
        self.core.db.commit()
        real = self.plugin.cfg_int
        self.plugin.cfg_int = lambda key, default=0: 45 if key == "social_nickname_min_days" else real(key, default)
        self.core.decision = FakeDecision(
            nickname=NicknameDecision(True, "沫沫", "想换", 0.9))
        result = await self.core.scheduler.tick()
        self.assertEqual(result["nickname"]["skipped"], "floor")
        self.assertEqual(self.bot.nickname, "晓辞沫")

    async def test_nickname_invalid_is_not_applied(self):
        await self.bootstrap()
        self.core.db.execute(
            "UPDATE amo_identity_events SET created_ts=? WHERE event_type='identity_created'",
            (time.time() - 100 * 86400,))
        self.core.db.commit()
        self.core.decision = FakeDecision(
            nickname=NicknameDecision(True, "官方客服", "想当客服", 0.99))
        result = await self.core.scheduler.tick()
        self.assertEqual(result["nickname"]["skipped"], "invalid")
        self.assertEqual(self.bot.nickname, "晓辞沫")


if __name__ == "__main__":
    unittest.main()
