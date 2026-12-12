# -*- coding: utf-8 -*-
"""别名表：合并不降级、排序、历史/常用/自定义、停用。

    python3 -m pytest tests/test_social_alias.py -q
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
from amo_social.storage.identity_repository import (  # noqa: E402
    ALIAS_CURRENT, ALIAS_CUSTOM, ALIAS_HISTORICAL, ALIAS_PREFERRED,
)
from amo_social.identity.alias_manager import AliasManager  # noqa: E402

ACCOUNT = "amo_self"


class AliasManagerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = SocialDB(self.tmp.name)
        self.repo = IdentityRepository(self.db)
        self.repo.ensure(ACCOUNT, "沫沫", persona_name="沈晓沫", gender="女", age=25)
        self.aliases = AliasManager(self.repo)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_names_start_with_current(self):
        self.repo.add_alias(ACCOUNT, "小沫", ALIAS_PREFERRED)
        self.repo.add_alias(ACCOUNT, "晓沫", ALIAS_HISTORICAL)
        names = self.aliases.names(ACCOUNT)
        self.assertEqual(names[0], "沫沫")
        self.assertIn("小沫", names)
        self.assertIn("晓沫", names)

    def test_merge_preferred_adds_only_new(self):
        added = self.aliases.merge_preferred(ACCOUNT, ["小沫", "沫酱", "沫沫", "小沫"])
        self.assertEqual(sorted(added), sorted(["小沫", "沫酱"]))
        self.assertEqual(self.aliases.classify(ACCOUNT, "小沫"), ALIAS_PREFERRED)
        self.assertEqual(self.aliases.classify(ACCOUNT, "沫沫"), ALIAS_CURRENT)

    def test_custom_survives_preferred_merge(self):
        self.aliases.remember(ACCOUNT, "沫子", ALIAS_CUSTOM)
        self.aliases.merge_preferred(ACCOUNT, ["沫子"])
        self.assertEqual(self.aliases.classify(ACCOUNT, "沫子"), ALIAS_CUSTOM)

    def test_historical_keeps_old_name(self):
        self.repo.apply_external_change(ACCOUNT, "晓沫")
        self.assertEqual(self.aliases.classify(ACCOUNT, "沫沫"), ALIAS_HISTORICAL)
        self.assertEqual(self.aliases.classify(ACCOUNT, "晓沫"), ALIAS_CURRENT)

    def test_longer_alias_wins(self):
        # names() 里 current 永远排第一（面板好读）；真正决定命中的是解析器：
        # 它按长度倒序匹配，所以「沫沫子」不会被「沫沫」抢先。
        from amo_social.identity.identity_resolver import IdentityResolver
        self.repo.add_alias(ACCOUNT, "沫沫子", ALIAS_PREFERRED)
        names = self.aliases.names(ACCOUNT)
        self.assertIn("沫沫子", names)
        match = IdentityResolver().resolve(
            "沫沫子，过来", names=names, current_nickname="沫沫")
        self.assertEqual(match.matched_alias, "沫沫子")

    def test_forget_disables(self):
        self.aliases.remember(ACCOUNT, "沫子", ALIAS_PREFERRED)
        self.assertTrue(self.aliases.forget(ACCOUNT, "沫子"))
        self.assertNotIn("沫子", self.aliases.names(ACCOUNT))

    def test_invalid_aliases_rejected(self):
        for bad in ("", "   ", "@", "！！！", "a" * 40, "a/b"):
            self.assertFalse(self.aliases.is_valid(bad), bad)
        for good in ("小沫", "Amo", "沫酱", "mo-2"):
            self.assertTrue(self.aliases.is_valid(good), good)

    def test_normalize_strips_zero_width_and_at(self):
        self.assertEqual(self.aliases.normalize(" @沫\u200b沫 "), "沫沫")


if __name__ == "__main__":
    unittest.main()
