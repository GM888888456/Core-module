# -*- coding: utf-8 -*-
"""QQ 空间：action 名/参数、动态解析、判重、隐私、回读确认。

不连真 QQ，只验证我们发给 NapCat 的东西和它源码里的 schema 一致。
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from amo_social.storage import SocialDB, SocialRepository  # noqa: E402
from amo_social.qzone import (  # noqa: E402
    CommentManager, FeedPublisher, FeedReader, LikeManager, PrivacyFilter,
    QZoneAdapter, QZoneError, html_to_text, normalize_feed,
)

ACCOUNT = "3227611198"


class FakeOneBot:
    def __init__(self):
        self.calls = []
        self.friend_feeds = [{
            "uin": 10002, "nickname": "好友", "time": 1700000000, "appid": 311,
            "key": "feed-key-1", "html": "<div>今天拍到了晚霞</div>",
            "tid": "post-1", "content": "今天拍到了晚霞", "content_complete": True,
            "images": [], "like_count": 2, "comment_count": 1,
        }]
        self.my_feeds = [{"tid": "old-tid", "content": "旧的", "time": 1690000000,
                          "comment_num": 0, "is_private": False, "images": []}]
        self.comments = [{"uin": 10002, "name": "好友", "time": 1700000100,
                          "content": "好看", "comment_id": "c1", "replies": []}]

    async def call_action(self, action, **params):
        self.calls.append((action, dict(params)))
        if action == "get_qzone_feeds":
            return {"retcode": 0, "data": {"feeds": self.friend_feeds, "has_more": False,
                                           "next_cursor": None}}
        if action == "get_qzone_msg_list":
            return {"retcode": 0, "data": {"total": len(self.my_feeds),
                                           "msglist": self.my_feeds, "total_known": True}}
        if action == "get_qzone_msg_detail":
            return {"retcode": 0, "data": {"tid": params.get("tid"), "content": "x",
                                           "comment_num": len(self.comments),
                                           "comments": self.comments}}
        if action == "send_qzone_msg":
            feed = {"tid": "new-tid", "content": params.get("content"),
                    "time": 1700000200, "comment_num": 0, "is_private": False,
                    "images": params.get("images") or []}
            self.my_feeds.insert(0, feed)
            return {"retcode": 0, "data": {"tid": "new-tid", "time": 1700000200}}
        if action == "comment_qzone":
            return {"retcode": 0, "data": {"comment_id": "new-comment"}}
        if action == "like_qzone":
            return {"retcode": 0, "data": None}
        if action in ("unlike_qzone", "delete_qzone_msg", "set_qzone_profile"):
            return {"retcode": 0, "data": None}
        if action == "get_qzone_profile":
            return {"retcode": 0, "data": {"name": "我的空间", "description": "记录生活"}}
        return {"retcode": 0, "data": None}


class AdapterSchemaTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = FakeOneBot()
        self.adapter = QZoneAdapter(lambda: self.bot)

    def last(self):
        return self.bot.calls[-1]

    async def test_get_feeds_params(self):
        await self.adapter.get_feeds(page_num=2, count=5)
        action, params = self.last()
        self.assertEqual(action, "get_qzone_feeds")
        self.assertEqual(params, {"page_num": 2, "count": 5})
        await self.adapter.get_feeds(page_num=1, count=10, cursor="abc")
        self.assertEqual(self.last()[1]["cursor"], "abc")

    async def test_my_feeds_and_detail(self):
        await self.adapter.get_my_feeds(pos=0, num=10)
        self.assertEqual(self.last()[0], "get_qzone_msg_list")
        await self.adapter.get_feed_detail("post-1", target_uin="10002")
        self.assertEqual(self.last(), ("get_qzone_msg_detail",
                                       {"tid": "post-1", "target_uin": "10002",
                                        "pos": 0, "num": 20}))

    async def test_like_params(self):
        await self.adapter.like_feed({"tid": "post-1", "uin": "10002",
                                      "published_ts": 1700000000})
        self.assertEqual(self.last(), ("like_qzone", {"tid": "post-1", "target_uin": "10002",
                                                      "abstime": 1700000000}))

    async def test_comment_and_reply_params(self):
        await self.adapter.comment_feed({"tid": "post-1", "uin": "10002"}, "好看")
        self.assertEqual(self.last(), ("comment_qzone", {"tid": "post-1",
                                                         "target_uin": "10002",
                                                         "content": "好看"}))
        await self.adapter.comment_feed(
            {"tid": "post-1", "uin": "10002"}, "谢谢",
            reply_to={"comment_id": "c1", "comment_uin": "10002",
                      "reply_uin": "10002", "reply_name": "好友"})
        action, params = self.last()
        self.assertEqual(action, "comment_qzone")
        self.assertEqual(params["comment_id"], "c1")
        self.assertEqual(params["comment_uin"], "10002")
        self.assertEqual(params["reply_uin"], "10002")

    async def test_publish_and_delete_params(self):
        await self.adapter.publish_feed("今天天气不错", images=["base64://x"])
        action, params = self.last()
        self.assertEqual(action, "send_qzone_msg")
        self.assertEqual(params["content"], "今天天气不错")
        self.assertEqual(params["ugc_right"], 1)
        self.assertEqual(params["images"], ["base64://x"])
        await self.adapter.delete_feed("post-1")
        self.assertEqual(self.last(), ("delete_qzone_msg", {"tid": "post-1"}))

    async def test_error_is_raised(self):
        class Bad:
            async def call_action(self, action, **params):
                return {"retcode": 100, "message": "权限不足"}
        adapter = QZoneAdapter(lambda: Bad())
        with self.assertRaises(QZoneError):
            await adapter.get_feeds()


class FeedParsingTest(unittest.TestCase):
    def test_html_to_text(self):
        self.assertEqual(html_to_text("<div>晚霞 &amp; 风</div>"), "晚霞 & 风")

    def test_normalize_feed_uses_key_and_content(self):
        feed = normalize_feed(FakeOneBot().friend_feeds[0])
        self.assertEqual(feed["external_feed_id"], "feed-key-1")
        self.assertEqual(feed["tid"], "post-1")
        self.assertEqual(feed["content"], "今天拍到了晚霞")
        self.assertEqual(feed["published_ts"], 1700000000)

    def test_normalize_feed_falls_back_to_html(self):
        feed = normalize_feed({"uin": 1, "time": 2, "html": "<b>只有 HTML</b>"})
        self.assertEqual(feed["external_feed_id"], "1:2")
        self.assertEqual(feed["content"], "只有 HTML")

    def test_advertisement_is_dropped(self):
        self.assertEqual(normalize_feed({"key": "advertisement_outlink_0",
                                         "content": "广告"}), {})
        self.assertEqual(normalize_feed({"uin": "", "tid": "", "content": "空"}), {})


class PrivacyTest(unittest.TestCase):
    def setUp(self):
        self.privacy = PrivacyFilter(extra_words=["公司名"])

    def test_public_text_passes(self):
        for text in ("今天路过花溪，晚霞很好看。", "买了一杯冰美式，太甜了。"):
            self.assertTrue(self.privacy.check(text).ok, text)

    def test_private_text_blocked(self):
        cases = [
            "他跟我说今晚不回来",
            "我的 QQ 是 123456789",
            "今天花了 38 块",
            "家庭住址在观山湖",
            "验证码 8888",
            "https://example.com/a",
            "公司名的事不能发",
            "",
        ]
        for text in cases:
            self.assertFalse(self.privacy.check(text).ok, text)

    def test_private_source_blocked(self):
        self.assertFalse(self.privacy.check("今天很开心", source_is_private=True).ok)


class FeedReaderTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = SocialDB(self.tmp.name)
        self.repo = SocialRepository(self.db)
        self.bot = FakeOneBot()
        self.reader = FeedReader(QZoneAdapter(lambda: self.bot), self.repo)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    async def test_poll_stores_and_dedupes(self):
        first = await self.reader.poll()
        self.assertTrue(first["ok"])
        self.assertEqual(first["new"], 1)
        second = await self.reader.poll()
        self.assertEqual(second["new"], 0)

    async def test_missing_tid_does_not_break(self):
        self.bot.friend_feeds.append({"uin": 1, "time": 5, "html": "<i>无 tid</i>"})
        result = await self.reader.poll()
        self.assertEqual(result["new"], 2)


class PublisherTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = SocialDB(self.tmp.name)
        self.repo = SocialRepository(self.db)
        self.bot = FakeOneBot()
        self.adapter = QZoneAdapter(lambda: self.bot)
        self.publisher = FeedPublisher(self.adapter, self.repo,
                                       account_id_provider=lambda: ACCOUNT,
                                       verify_attempts=1, verify_interval=0)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    async def test_publish_and_verify(self):
        result = await self.publisher.publish("今天拍到了晚霞", source="amo")
        self.assertTrue(result.ok)
        self.assertEqual(result.status, "published")
        self.assertEqual(result.tid, "new-tid")
        actions = [name for name, _ in self.bot.calls]
        self.assertIn("send_qzone_msg", actions)
        self.assertIn("get_qzone_msg_list", actions)

    async def test_duplicate_content_blocked(self):
        await self.publisher.publish("同一句话", request_id="r1")
        again = await self.publisher.publish("同一句话", request_id="r2")
        self.assertFalse(again.ok)
        self.assertEqual(again.status, "duplicate")
        sends = [c for c in self.bot.calls if c[0] == "send_qzone_msg"]
        self.assertEqual(len(sends), 1)

    async def test_privacy_rejected(self):
        result = await self.publisher.publish("他跟我说今晚不回来")
        self.assertFalse(result.ok)
        self.assertEqual(result.status, "rejected")

    async def test_verify_failed_when_not_visible(self):
        self.bot.call_action = self._hiding_call_action
        result = await self.publisher.publish("发出去但没回来")
        self.assertTrue(result.ok)
        self.assertEqual(result.status, "verify_failed")

    async def _hiding_call_action(self, action, **params):
        self.bot.calls.append((action, dict(params)))
        if action == "send_qzone_msg":
            return {"retcode": 0, "data": {"tid": "ghost", "time": 1}}
        if action == "get_qzone_msg_list":
            return {"retcode": 0, "data": {"total": 0, "msglist": []}}
        return {"retcode": 0, "data": None}


class InteractionTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = SocialDB(self.tmp.name)
        self.repo = SocialRepository(self.db)
        self.bot = FakeOneBot()
        self.adapter = QZoneAdapter(lambda: self.bot)
        self.likes = LikeManager(self.adapter, self.repo, account_id_provider=lambda: ACCOUNT)
        self.comments = CommentManager(self.adapter, self.repo,
                                       account_id_provider=lambda: ACCOUNT)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    async def test_like_is_idempotent(self):
        feed = {"external_feed_id": "feed-key-1", "tid": "post-1", "uin": "10002",
                "published_ts": 1700000000}
        first = await self.likes.like(feed)
        second = await self.likes.like(feed)
        self.assertTrue(first.ok)
        self.assertEqual(second.status, "duplicate")
        likes = [c for c in self.bot.calls if c[0] == "like_qzone"]
        self.assertEqual(len(likes), 1)

    async def test_comment_and_dedupe(self):
        feed = {"external_feed_id": "feed-key-1", "tid": "post-1", "uin": "10002"}
        first = await self.comments.comment(feed, "好看")
        second = await self.comments.comment(feed, "好看")
        self.assertTrue(first.ok)
        self.assertEqual(first.external_id, "new-comment")
        self.assertEqual(second.status, "duplicate")
        sends = [c for c in self.bot.calls if c[0] == "comment_qzone"]
        self.assertEqual(len(sends), 1)

    async def test_reply_passes_parent_comment(self):
        feed = {"external_feed_id": "feed-key-1", "tid": "post-1", "uin": "10002"}
        result = await self.comments.reply(feed, {"comment_id": "c1", "uin": "10002"}, "谢谢")
        self.assertTrue(result.ok)
        action, params = self.bot.calls[-1]
        self.assertEqual(action, "comment_qzone")
        self.assertEqual(params["comment_id"], "c1")
        self.assertEqual(params["comment_uin"], "10002")


if __name__ == "__main__":
    unittest.main()
