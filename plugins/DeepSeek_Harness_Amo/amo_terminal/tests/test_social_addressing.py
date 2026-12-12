# -*- coding: utf-8 -*-
"""受话解析：开发方案里的 8 个场景 + 同名群友 + @ 别人 + 不误触发。

注意：这里验证的是「识别」，不是「要不要回」。命中 call 也只是一种信号，
回不回仍由现有群聊链路决定。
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

from amo_social.storage import SocialDB, IdentityRepository  # noqa: E402
from amo_social.identity.identity_manager import IdentityManager  # noqa: E402
from amo_social.identity.identity_resolver import IdentityResolver  # noqa: E402

ACCOUNT = "amo_self"
SELF_UID = "3227611198"

NAMES = ["沫沫", "晓沫", "小沫"]


class ResolverTableTest(unittest.TestCase):
    """纯解析，不碰数据库。"""

    def setUp(self):
        self.resolver = IdentityResolver()

    def resolve(self, text, **kwargs):
        params = dict(names=NAMES, current_nickname="沫沫", identity_version=2,
                      alias_types={"沫沫": "current", "晓沫": "historical", "小沫": "preferred"})
        params.update(kwargs)
        return self.resolver.resolve(text, **params)

    def test_plan_table(self):
        cases = [
            ("沫沫，在吗？", "call"),
            ("沫沫你怎么看？", "call"),
            ("晓沫，出来玩", "call"),
            ("小沫，吃饭了", "call"),
            ("我觉得沫沫很可爱", "mention"),
            ("她叫沫沫", "mention"),
            ("沫沫和晓沫谁好看", "mention"),
            ("你们觉得沫沫怎么样", "mention"),
        ]
        for text, expected in cases:
            match = self.resolve(text)
            self.assertTrue(match.matched, text)
            self.assertEqual(match.kind, expected, "%s -> %s (%s)" % (text, match.kind, match.reason))

    def test_vocative_with_suffix(self):
        self.assertTrue(self.resolve("沫沫今天干什么呢？").is_call)
        self.assertTrue(self.resolve("沫沫").is_call)
        self.assertEqual(self.resolve("沫沫真好").kind, "mention")

    def test_alias_type_and_current_flag(self):
        old = self.resolve("晓沫，出来玩")
        self.assertEqual(old.alias_type, "historical")
        self.assertFalse(old.is_current_nickname)
        new = self.resolve("沫沫，在吗")
        self.assertEqual(new.alias_type, "current")
        self.assertTrue(new.is_current_nickname)
        self.assertEqual(new.identity_version, 2)

    def test_no_name_no_match(self):
        match = self.resolve("今天天气不错")
        self.assertFalse(match.matched)
        self.assertEqual(match.kind, "none")

    def test_same_name_member_is_not_call(self):
        match = self.resolve("沫沫今天不在", sender_uid="999", sender_name="沫沫")
        self.assertTrue(match.matched)
        self.assertEqual(match.kind, "mention")
        self.assertTrue(match.same_name_risk)

    def test_at_self_is_call(self):
        match = self.resolve("你看这个", at_uids=[SELF_UID], self_uid=SELF_UID)
        self.assertTrue(match.is_call)
        self.assertEqual(match.match_position, "at")

    def test_at_other_is_not_call(self):
        match = self.resolve("沫沫在吗", at_uids=["10001"], self_uid=SELF_UID)
        self.assertTrue(match.matched)
        self.assertEqual(match.kind, "mention")
        self.assertEqual(match.reason, "at_other_uid")

    def test_summon_mid_sentence(self):
        self.assertTrue(self.resolve("我想叫沫沫过来").is_call)


class ManagerIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = SocialDB(self.tmp.name)
        self.repo = IdentityRepository(self.db)
        self.repo.ensure(ACCOUNT, "沫沫", gender="女", age=25)
        self.repo.add_alias(ACCOUNT, "晓沫", "historical")
        self.repo.add_alias(ACCOUNT, "小沫", "preferred")
        self.manager = IdentityManager(self.repo)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_manager_resolves_with_db_names(self):
        match = self.manager.resolve("小沫，吃饭了", ACCOUNT)
        self.assertTrue(match.is_call)
        self.assertEqual(match.alias_type, "preferred")

    def test_cache_invalidated_on_change(self):
        self.manager.identity(ACCOUNT)
        self.manager.names(ACCOUNT)
        change = self.repo.apply_external_change(ACCOUNT, "晓沫")
        self.manager.emit_change(change, source="external_change")
        self.assertEqual(self.manager.identity(ACCOUNT).current_nickname, "晓沫")
        self.assertEqual(self.manager.names(ACCOUNT)[0], "晓沫")
        match = self.manager.resolve("晓沫，在吗", ACCOUNT)
        self.assertTrue(match.is_current_nickname)

    def test_change_callback_fires_and_clears(self):
        seen = []
        self.manager.on_change(lambda event: seen.append(event.new_nickname))
        change = self.repo.apply_external_change(ACCOUNT, "沫酱")
        self.manager.emit_change(change)
        self.assertEqual(seen, ["沫酱"])

    def test_identity_hit_does_not_force_reply(self):
        # 这里只证明解析结果带的是 call/mention 信号，没有「必须回复」的字段/副作用
        match = self.manager.resolve("你们觉得沫沫怎么样", ACCOUNT)
        self.assertEqual(match.kind, "mention")
        self.assertFalse(hasattr(match, "must_reply"))


if __name__ == "__main__":
    unittest.main()
