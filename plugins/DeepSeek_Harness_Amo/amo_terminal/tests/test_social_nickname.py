# -*- coding: utf-8 -*-
"""改昵称：校验 / 成功 / 失败 / 超时 / 重名 / 幂等 / 恢复。"""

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
    ALIAS_CURRENT, ALIAS_HISTORICAL, STATUS_DONE, STATUS_FAILED, STATUS_PENDING,
    STATUS_VERIFY_FAILED,
)
from amo_social.identity.identity_manager import IdentityManager  # noqa: E402
from amo_social.identity.nickname_manager import NicknameManager  # noqa: E402

ACCOUNT = "3227611198"


class FakeProfile:
    def __init__(self, nickname="晓沫", uid=ACCOUNT):
        self.uid = uid
        self.nickname = nickname
        self.fail = False
        self.ignore_set = False
        self.hide_login = False
        self.calls = []

    async def get_login_info(self):
        if self.hide_login:
            return "", ""
        return self.uid, self.nickname

    async def set_nickname(self, nickname):
        self.calls.append(nickname)
        if self.fail:
            raise RuntimeError("network down")
        if not self.ignore_set:
            self.nickname = nickname


class NicknameManagerTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = SocialDB(self.tmp.name)
        self.repo = IdentityRepository(self.db)
        self.manager = IdentityManager(self.repo)
        self.manager.ensure(ACCOUNT, "晓沫", gender="女", age=25)
        self.client = FakeProfile()
        self.nick = NicknameManager(self.manager, self.client, verify_interval=0)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    async def test_validate_rules(self):
        for good in ("沫沫", "小沫", "Amo-2", "沈晓沫"):
            self.assertTrue(NicknameManager.validate(good)[0], good)
        for bad in ("", "沫", "a" * 20, "沫\n沫", "沫沫😀", "加微信12345678", "官方客服"):
            self.assertFalse(NicknameManager.validate(bad)[0], bad)

    async def test_change_success(self):
        result = await self.nick.change(ACCOUNT, "沫沫", source="self_initiated",
                                        reason="想换个名字", request_id="r1")
        self.assertTrue(result.ok)
        self.assertEqual(result.status, "changed")
        self.assertEqual(self.client.calls, ["沫沫"])
        identity = self.repo.get(ACCOUNT)
        self.assertEqual(identity.current_nickname, "沫沫")
        self.assertEqual(identity.identity_version, 2)
        self.assertEqual(identity.gender, "女")
        self.assertEqual(identity.age, 25)
        self.assertEqual(self.repo.alias_types(ACCOUNT).get("晓沫"), ALIAS_HISTORICAL)
        self.assertEqual(self.repo.alias_types(ACCOUNT).get("沫沫"), ALIAS_CURRENT)
        self.assertEqual(self.repo.events(ACCOUNT, status=STATUS_DONE)[0]["new_value"], "沫沫")

    async def test_api_failure_keeps_local_and_pending(self):
        self.client.fail = True
        result = await self.nick.change(ACCOUNT, "沫沫", source="self_initiated")
        self.assertFalse(result.ok)
        self.assertEqual(result.status, STATUS_PENDING)
        self.assertEqual(self.repo.get(ACCOUNT).current_nickname, "晓沫")
        pending = self.repo.pending_events(ACCOUNT)
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["new_value"], "沫沫")

    async def test_success_but_unchanged_is_verify_failed(self):
        self.client.ignore_set = True
        result = await self.nick.change(ACCOUNT, "沫沫", source="self_initiated")
        self.assertFalse(result.ok)
        self.assertEqual(result.status, STATUS_VERIFY_FAILED)
        self.assertEqual(self.repo.get(ACCOUNT).current_nickname, "晓沫")
        self.assertEqual(self.repo.events(ACCOUNT)[0]["status"], STATUS_VERIFY_FAILED)

    async def test_unavailable_does_not_write_event(self):
        self.client.hide_login = True
        result = await self.nick.change(ACCOUNT, "沫沫", source="self_initiated")
        self.assertEqual(result.status, "unavailable")
        self.assertEqual(self.repo.pending_events(ACCOUNT), [])

    async def test_same_nickname_is_noop(self):
        result = await self.nick.change(ACCOUNT, "晓沫", source="self_initiated")
        self.assertTrue(result.ok)
        self.assertEqual(result.status, "noop")
        self.assertEqual(self.client.calls, [])
        self.assertEqual(self.repo.get(ACCOUNT).identity_version, 1)

    async def test_duplicate_request_id(self):
        first = await self.nick.change(ACCOUNT, "沫沫", source="self_initiated",
                                       request_id="same")
        second = await self.nick.change(ACCOUNT, "沫酱", source="self_initiated",
                                        request_id="same")
        self.assertTrue(first.ok)
        self.assertEqual(second.status, "duplicate")
        self.assertEqual(self.client.calls, ["沫沫"])
        self.assertEqual(self.repo.get(ACCOUNT).current_nickname, "沫沫")

    async def test_recover_pending_when_qq_already_changed(self):
        self.client.fail = True
        await self.nick.change(ACCOUNT, "沫沫", source="self_initiated")
        self.client.fail = False
        self.client.nickname = "沫沫"      # QQ 那边其实成功了
        results = await self.nick.recover_pending(ACCOUNT)
        self.assertEqual(results[0].status, "recovered")
        self.assertEqual(self.repo.get(ACCOUNT).current_nickname, "沫沫")
        self.assertEqual(self.repo.get(ACCOUNT).identity_version, 2)

    async def test_recover_pending_times_out(self):
        self.client.fail = True
        result = await self.nick.change(ACCOUNT, "沫沫", source="self_initiated")
        event = self.repo.get_event(result.event_id)
        self.db.execute("UPDATE amo_identity_events SET created_ts=? WHERE id=?",
                        (0, event["id"]))
        self.db.commit()
        self.nick.pending_ttl = 1
        results = await self.nick.recover_pending(ACCOUNT)
        self.assertEqual(results[0].status, STATUS_FAILED)
        self.assertEqual(self.repo.get(ACCOUNT).current_nickname, "晓沫")


if __name__ == "__main__":
    unittest.main()
