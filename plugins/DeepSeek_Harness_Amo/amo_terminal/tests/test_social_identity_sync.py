# -*- coding: utf-8 -*-
"""身份对账：首次建立 / 外部改名 / 节流 / 人格别名 / pending 恢复。"""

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
from amo_social.storage.identity_repository import (  # noqa: E402
    ALIAS_HISTORICAL, ALIAS_PREFERRED, EVENT_EXTERNAL_CHANGE,
)
from amo_social.identity.identity_manager import IdentityManager  # noqa: E402
from amo_social.identity.identity_sync import IdentitySync  # noqa: E402
from amo_social.identity.nickname_manager import NicknameManager  # noqa: E402

ACCOUNT = "3227611198"


class FakeProfile:
    def __init__(self, nickname="晓辞沫", uid=ACCOUNT):
        self.uid = uid
        self.nickname = nickname
        self.hide_login = False
        self.fail = False
        self.calls = []

    async def get_login_info(self):
        if self.hide_login:
            return "", ""
        return self.uid, self.nickname

    async def set_nickname(self, nickname):
        self.calls.append(nickname)
        if self.fail:
            raise RuntimeError("boom")
        self.nickname = nickname


class IdentitySyncTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = SocialDB(self.tmp.name)
        self.repo = IdentityRepository(self.db)
        self.manager = IdentityManager(self.repo)
        self.client = FakeProfile()
        self.nick = NicknameManager(self.manager, self.client, verify_interval=0)
        self.sync = IdentitySync(self.manager, self.nick, self.client, min_interval=0)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    async def test_bootstrap_and_persona_aliases(self):
        result = await self.sync.sync(ACCOUNT, persona_name="沈晓沫",
                                      persona_aliases=["晓沫", "沫沫"])
        self.assertTrue(result["ok"])
        self.assertIn("bootstrap", result["actions"])
        identity = self.repo.get(ACCOUNT)
        self.assertEqual(identity.current_nickname, "晓辞沫")
        self.assertEqual(identity.persona_name, "沈晓沫")
        types = self.repo.alias_types(ACCOUNT)
        self.assertEqual(types.get("沈晓沫"), ALIAS_PREFERRED)
        self.assertEqual(types.get("沫沫"), ALIAS_PREFERRED)

    async def test_external_rename_is_recorded(self):
        await self.sync.sync(ACCOUNT, persona_name="沈晓沫")
        self.client.nickname = "沫沫"
        result = await self.sync.sync(ACCOUNT, force=True)
        self.assertIn("external_change", result["actions"])
        identity = self.repo.get(ACCOUNT)
        self.assertEqual(identity.current_nickname, "沫沫")
        self.assertEqual(identity.identity_version, 2)
        self.assertEqual(self.repo.alias_types(ACCOUNT).get("晓辞沫"), ALIAS_HISTORICAL)
        self.assertTrue(self.repo.events(ACCOUNT, event_types=[EVENT_EXTERNAL_CHANGE]))

    async def test_no_change_is_noop(self):
        await self.sync.sync(ACCOUNT)
        result = await self.sync.sync(ACCOUNT, force=True)
        self.assertEqual(result["actions"], [])
        self.assertEqual(self.repo.get(ACCOUNT).identity_version, 1)

    async def test_throttle(self):
        self.sync.min_interval = 600
        await self.sync.sync(ACCOUNT)
        result = await self.sync.sync(ACCOUNT)
        self.assertEqual(result["action"], "throttled")

    async def test_unavailable_is_not_fatal(self):
        self.client.hide_login = True
        result = await self.sync.sync(ACCOUNT)
        self.assertFalse(result["ok"])
        self.assertIsNone(self.repo.get(ACCOUNT))

    async def test_pending_recovers_through_sync(self):
        await self.sync.sync(ACCOUNT)
        self.client.fail = True
        await self.nick.change(ACCOUNT, "沫沫", source="self_initiated")
        self.client.fail = False
        self.client.nickname = "沫沫"
        result = await self.sync.sync(ACCOUNT, force=True)
        self.assertIn("recover_pending", result["actions"])
        self.assertEqual(self.repo.get(ACCOUNT).current_nickname, "沫沫")

    async def test_persona_update_does_not_touch_attrs(self):
        self.manager.set_attrs(ACCOUNT, gender="女", age=25) if self.repo.get(ACCOUNT) else None
        await self.sync.sync(ACCOUNT, persona_name="沈晓沫", force=True)
        self.repo.set_attrs(ACCOUNT, age=25, gender="女")
        await self.sync.sync(ACCOUNT, persona_name="沈晓沫", force=True)
        identity = self.repo.get(ACCOUNT)
        self.assertEqual(identity.gender, "女")
        self.assertEqual(identity.age, 25)


if __name__ == "__main__":
    unittest.main()
