# -*- coding: utf-8 -*-
"""SocialCore 接线：名字来源、对账、身份行只发一次、用户改名指令。"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from amo_social.core import SocialCore  # noqa: E402
from amo_social.identity.nickname_manager import parse_rename_request  # noqa: E402

ACCOUNT = "3227611198"


class FakeBot:
    def __init__(self, nickname="晓辞沫"):
        self.nickname = nickname
        self.calls = []

    async def call_action(self, action, **params):
        self.calls.append((action, dict(params)))
        if action == "get_login_info":
            return {"retcode": 0, "data": {"user_id": ACCOUNT, "nickname": self.nickname}}
        if action == "set_qq_profile":
            self.nickname = str(params.get("nickname") or "")
            return {"retcode": 0, "data": None}
        return {"retcode": 0, "data": None}


class FakeDB:
    def __init__(self, folder):
        self.path = os.path.join(folder, "amo_forever.db")


class FakePlatform:
    def __init__(self, name, client):
        self._name = name
        self._client = client

    def meta(self):
        return type("Meta", (), {"name": self._name})()

    def get_client(self):
        return self._client


class FakeContext:
    def __init__(self, insts):
        self.platform_manager = type("PM", (), {"platform_insts": insts})()


class FakePlugin:
    def __init__(self, folder, bot=None):
        self.db = FakeDB(folder)
        self.persona_name = "沈晓沫"
        self.bot_name = "沈晓沫"
        self.bot_aliases = ["晓沫", "沫沫"]
        self._self_nickname = "晓辞沫"
        self._social_self_uid = ACCOUNT
        self._social_bot = bot
        self.admin_uids = set()
        self.context = FakeContext([])

    def cfg_bool(self, key, default=False):
        return default

    def cfg_int(self, key, default=0):
        return default

    def cfg_str(self, key, default=""):
        return default

    def _lover_aliases(self):
        return {}


class SocialCoreTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.bot = FakeBot()
        self.plugin = FakePlugin(self.tmp.name, self.bot)
        self.core = SocialCore(self.plugin, data_dir=self.tmp.name)

    def tearDown(self):
        self.core.db.close()
        self.tmp.cleanup()

    def test_identity_names_bootstrap_from_observation(self):
        names = self.core.identity_names()
        self.assertEqual(names[0], "晓辞沫")
        self.assertIn("沫沫", names)
        self.assertIn("晓沫", names)
        identity = self.core.manager.identity(ACCOUNT)
        self.assertEqual(identity.persona_name, "沈晓沫")

    async def test_tick_syncs_qq_nickname_and_persona(self):
        result = await self.core.tick(force=True)
        self.assertTrue(result["ok"])
        self.assertEqual(self.bot.calls[0][0], "get_login_info")
        identity = self.core.manager.identity(ACCOUNT)
        self.assertEqual(identity.current_nickname, "晓辞沫")
        self.assertEqual(identity.persona_name, "沈晓沫")
        self.assertIn("沫沫", self.core.manager.names(ACCOUNT))

    async def test_identity_line_only_once(self):
        await self.core.tick(force=True)
        self.bot.nickname = "沫沫"
        await self.core.tick(force=True)
        line = self.core.identity_line(ACCOUNT, "沫沫", "沈晓沫", text="沫沫，在吗")
        self.assertIn("晓辞沫", line)
        self.assertIn("沫沫", line)
        again = self.core.identity_line(ACCOUNT, "沫沫", "沈晓沫", text="沫沫，在吗")
        self.assertEqual(again, "")

    async def test_identity_line_for_historical_alias(self):
        await self.core.tick(force=True)
        self.bot.nickname = "沫沫"
        await self.core.tick(force=True)
        self.core.identity_repo.mark_all_notified(ACCOUNT)
        line = self.core.identity_line(ACCOUNT, "沫沫", "沈晓沫",
                                       text="我觉得晓辞沫那个名字挺好听")
        self.assertIn("以前的名字", line)

    async def test_change_avatar_through_core(self):
        await self.core.tick(force=True)
        result = await self.core.change_avatar(b"fakepng")
        self.assertTrue(result["ok"])
        posts = [c for c in self.bot.calls if c[0] == "set_qq_avatar"]
        self.assertEqual(len(posts), 1)
        self.assertTrue(str(posts[0][1].get("file") or "").startswith("base64://"))
        # 换完就把计时归零
        self.assertLess(self.core.avatar_age_days(), 1)

    async def test_avatar_age_falls_back_to_identity(self):
        await self.core.tick(force=True)
        days = self.core.avatar_age_days()
        self.assertIsNotNone(days)
        self.assertLess(days, 1)

    async def test_change_nickname_through_core(self):
        await self.core.tick(force=True)
        result = await self.core.change_nickname("沫沫", source="self_initiated",
                                                 reason="想换")
        self.assertTrue(result.ok)
        self.assertEqual(self.bot.nickname, "沫沫")
        identity = self.core.manager.identity(ACCOUNT, refresh=True)
        self.assertEqual(identity.current_nickname, "沫沫")
        self.assertEqual(identity.identity_version, 2)

    async def test_client_falls_back_to_platform(self):
        self.plugin._social_bot = None
        client = FakeBot("晓辞沫")
        self.plugin.context = FakeContext([FakePlatform("webchat", object()),
                                           FakePlatform("aiocqhttp", client)])
        resolved = await self.core._client()
        self.assertIs(resolved, client)

    async def test_self_uid_falls_back_to_identity_db(self):
        await self.core.tick(force=True)
        self.plugin._social_self_uid = ""
        self.plugin._self_nickname_uid = ""
        self.core._account_id = ""
        self.assertEqual(self.core.self_uid, ACCOUNT)

    def test_parse_rename_request(self):
        cases = {
            "改名叫沫沫": "沫沫",
            "把你名字改成小沫吧": "小沫",
            "换一个昵称叫沫酱": "沫酱",
            "改天叫上他一起": "",
            "今天吃什么": "",
            "改名叫": "",
        }
        for text, expected in cases.items():
            self.assertEqual(parse_rename_request(text), expected, text)


if __name__ == "__main__":
    unittest.main()
