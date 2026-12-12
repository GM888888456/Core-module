# -*- coding: utf-8 -*-
"""身份库：建库 / 别名升降级 / 版本号 / 事件 / 持久化。"""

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
    ALIAS_CURRENT, ALIAS_CUSTOM, ALIAS_HISTORICAL, ALIAS_PREFERRED,
    EVENT_NICKNAME_CHANGED, STATUS_DONE, STATUS_PENDING, STATUS_VERIFY_FAILED,
)

ACCOUNT = "3227611198"


class IdentityRepositoryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = SocialDB(self.tmp.name)
        self.repo = IdentityRepository(self.db)

    def tearDown(self):
        try:
            self.db.close()
        finally:
            self.tmp.cleanup()

    def test_bootstrap_creates_identity_and_current_alias(self):
        identity = self.repo.ensure(ACCOUNT, "晓辞沫", persona_name="沈晓沫",
                                    gender="女", age=25)
        self.assertEqual(identity.current_nickname, "晓辞沫")
        self.assertEqual(identity.identity_version, 1)
        self.assertEqual(identity.persona_name, "沈晓沫")
        self.assertEqual(identity.gender, "女")
        self.assertEqual(identity.age, 25)
        types = self.repo.alias_types(ACCOUNT)
        self.assertEqual(types.get("晓辞沫"), ALIAS_CURRENT)

    def test_ensure_twice_does_not_reset_attrs(self):
        self.repo.ensure(ACCOUNT, "晓辞沫", gender="女", age=25)
        self.repo.set_attrs(ACCOUNT, gender="女", age=26)
        again = self.repo.ensure(ACCOUNT, "晓辞沫", gender="", age=None)
        self.assertEqual(again.age, 26)
        self.assertEqual(again.gender, "女")

    def test_nickname_change_bumps_version_and_keeps_attrs(self):
        self.repo.ensure(ACCOUNT, "晓沫", gender="女", age=25)
        change = self.repo.apply_external_change(ACCOUNT, "沫沫")
        self.assertTrue(change.changed)
        self.assertEqual(change.old_nickname, "晓沫")
        self.assertEqual(change.new_nickname, "沫沫")
        self.assertEqual(change.identity_version, 2)
        identity = self.repo.get(ACCOUNT)
        self.assertEqual(identity.current_nickname, "沫沫")
        self.assertEqual(identity.gender, "女")
        self.assertEqual(identity.age, 25)
        types = self.repo.alias_types(ACCOUNT)
        self.assertEqual(types.get("沫沫"), ALIAS_CURRENT)
        self.assertEqual(types.get("晓沫"), ALIAS_HISTORICAL)

    def test_change_to_same_nickname_is_noop(self):
        self.repo.ensure(ACCOUNT, "沫沫")
        change = self.repo.apply_external_change(ACCOUNT, "沫沫")
        self.assertFalse(change.changed)
        self.assertEqual(self.repo.get(ACCOUNT).identity_version, 1)

    def test_pending_event_only_commits_when_success(self):
        self.repo.ensure(ACCOUNT, "晓沫")
        event = self.repo.begin_change(ACCOUNT, "沫沫", source="self_initiated",
                                       reason="想换个名字", request_id="req-1")
        self.assertEqual(event["status"], STATUS_PENDING)
        self.assertEqual(self.repo.get(ACCOUNT).current_nickname, "晓沫")
        failed = self.repo.finish_change(event["id"], status=STATUS_VERIFY_FAILED,
                                         reason="QQ 实际昵称没变")
        self.assertFalse(failed.changed)
        self.assertEqual(self.repo.get(ACCOUNT).current_nickname, "晓沫")
        self.assertEqual(self.repo.get(ACCOUNT).identity_version, 1)

    def test_pending_then_confirm_commits_once(self):
        self.repo.ensure(ACCOUNT, "晓沫")
        event = self.repo.begin_change(ACCOUNT, "沫沫", source="self_initiated",
                                       request_id="req-2")
        done = self.repo.finish_change(event["id"], status=STATUS_DONE, actual_nickname="沫沫")
        self.assertTrue(done.changed)
        self.assertEqual(done.identity_version, 2)
        again = self.repo.finish_change(event["id"], status=STATUS_DONE, actual_nickname="沫沫")
        self.assertFalse(again.changed)
        self.assertEqual(self.repo.get(ACCOUNT).identity_version, 2)
        self.assertEqual(len(self.repo.events(ACCOUNT)), 2)

    def test_request_id_is_idempotent(self):
        self.repo.ensure(ACCOUNT, "晓沫")
        first = self.repo.begin_change(ACCOUNT, "沫沫", source="self_initiated",
                                       request_id="same-request")
        second = self.repo.begin_change(ACCOUNT, "沫沫", source="self_initiated",
                                        request_id="same-request")
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(len(self.repo.events(ACCOUNT, event_types=[EVENT_NICKNAME_CHANGED])), 1)

    def test_event_notice_is_delivered_once(self):
        self.repo.ensure(ACCOUNT, "晓沫")
        self.repo.apply_external_change(ACCOUNT, "沫沫")
        notices = self.repo.undisclosed_events(ACCOUNT)
        self.assertEqual(len(notices), 1)
        self.assertEqual(notices[0]["old_value"], "晓沫")
        self.repo.mark_notified(notices[0]["id"])
        self.assertEqual(self.repo.undisclosed_events(ACCOUNT), [])

    def test_alias_types_are_stable_across_reopen(self):
        self.repo.ensure(ACCOUNT, "晓沫", gender="女", age=25)
        self.repo.add_alias(ACCOUNT, "小沫", ALIAS_PREFERRED, source="persona")
        self.repo.add_alias(ACCOUNT, "沫沫", ALIAS_CUSTOM, source="user")
        self.repo.apply_external_change(ACCOUNT, "沫沫")
        path = self.db.path
        self.db.close()
        db2 = SocialDB(self.tmp.name)
        repo2 = IdentityRepository(db2)
        identity = repo2.get(ACCOUNT)
        self.assertEqual(identity.current_nickname, "沫沫")
        self.assertEqual(identity.identity_version, 2)
        types = repo2.alias_types(ACCOUNT)
        self.assertEqual(types.get("沫沫"), ALIAS_CURRENT)
        self.assertEqual(types.get("晓沫"), ALIAS_HISTORICAL)
        self.assertEqual(types.get("小沫"), ALIAS_PREFERRED)
        db2.close()
        self.assertTrue(os.path.exists(path))

    def test_custom_alias_is_not_downgraded(self):
        self.repo.ensure(ACCOUNT, "晓沫")
        self.repo.add_alias(ACCOUNT, "沫子", ALIAS_CUSTOM, source="user")
        self.repo.add_alias(ACCOUNT, "沫子", ALIAS_PREFERRED, source="persona")
        self.assertEqual(self.repo.alias_types(ACCOUNT).get("沫子"), ALIAS_CUSTOM)

    def test_disable_alias(self):
        self.repo.ensure(ACCOUNT, "晓沫")
        self.repo.add_alias(ACCOUNT, "沫子", ALIAS_PREFERRED)
        self.assertTrue(self.repo.disable_alias(ACCOUNT, "沫子"))
        aliases = [item.alias for item in self.repo.aliases(ACCOUNT)]
        self.assertNotIn("沫子", aliases)


if __name__ == "__main__":
    unittest.main()
