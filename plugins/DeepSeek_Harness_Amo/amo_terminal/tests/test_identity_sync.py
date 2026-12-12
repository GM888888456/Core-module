# -*- coding: utf-8 -*-
"""人格改名自动同步的回归测试（2026-12-02）。

覆盖三件容易回退的事：
1. 「姓名：X（别名…）」必须优先于 AstrBot 的 persona.name（旧标签）
2. 共享身份档案能原子写、原样读
3. 出口清洗/自称名单能跟着运行时改名
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from amo_core.persona import parse_persona_identity  # noqa: E402
from amo_core.identity_store import load_identity, save_identity  # noqa: E402
from amo_core.identity_sync import _replace_obj  # noqa: E402
from amo_core.output_sanitizer import role_prefix  # noqa: E402


PERSONA = {
    "name": "沈晓沫",  # AstrBot 的旧标签，不能盖过正文
    "prompt": "姓名：沈心沫（小沫、沫沫、沫酱）\n生日：2001年5月20日\n"
              "* 你就是沈晓沫，不是在扮演沈晓沫。\n",
}


class PersonaIdentityTest(unittest.TestCase):
    def test_name_line_wins_over_label(self):
        name, aliases = parse_persona_identity(PERSONA)
        self.assertEqual(name, "沈心沫")
        self.assertEqual(aliases, ["小沫", "沫沫", "沫酱"])

    def test_without_name_line_falls_back_to_label(self):
        name, aliases = parse_persona_identity({"name": "阿墨", "prompt": "你是阿墨。"})
        self.assertEqual(name, "阿墨")
        self.assertEqual(aliases, [])

    def test_alias_line_still_supported(self):
        name, aliases = parse_persona_identity({
            "name": "助理",
            "prompt": "姓名：苏念\n别名：念念；小念\n",
        })
        self.assertEqual(name, "苏念")
        self.assertIn("念念", aliases)
        self.assertIn("小念", aliases)


class IdentityStoreTest(unittest.TestCase):
    def test_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            plugin_dir = os.path.join(tmp, "plugins", "demo")
            os.makedirs(plugin_dir)
            path = save_identity(plugin_dir, "沈心沫", ["小沫", "沫酱"], old_name="沈晓沫")
            self.assertTrue(path.endswith(os.path.join("plugin_data", "amo_identity.json")))
            data = load_identity(plugin_dir)
            self.assertEqual(data["name"], "沈心沫")
            self.assertEqual(data["aliases"], ["小沫", "沫酱"])
            self.assertEqual(data["old_name"], "沈晓沫")
            self.assertTrue(os.path.isfile(path))


class RolePrefixTest(unittest.TestCase):
    def tearDown(self):
        role_prefix.set_self_names([])

    def test_new_name_is_stripped(self):
        role_prefix.set_self_names(["沈心沫", "小沫"])
        text, info = role_prefix.strip_role_prefixes("沈心沫：在呢")
        self.assertEqual(text, "在呢")
        self.assertEqual(info["prefixes"], 1)
        text, _ = role_prefix.strip_role_prefixes("小沫: 嗯")
        self.assertEqual(text, "嗯")

    def test_old_name_not_stripped_after_rename(self):
        role_prefix.set_self_names(["沈心沫"])
        text, _ = role_prefix.strip_role_prefixes("沈晓沫：这句是正文")
        self.assertEqual(text, "沈晓沫：这句是正文")


class SeedNamesTest(unittest.TestCase):
    def test_seed_fills_runtime_lists(self):
        from amo_core import context as context_mod
        from amo_core import learn as learn_mod
        from amo_core.identity_sync import seed_runtime_names

        class Dummy:
            pass

        seed_runtime_names(Dummy(), "沈心沫", ["小沫", "沫酱"])
        self.assertIn("沈心沫", context_mod.self_call_names())
        self.assertIn("小沫", context_mod.self_call_names())
        self.assertIn("沈心沫", learn_mod.alias_self_names())


class ReplaceObjTest(unittest.TestCase):
    def test_nested(self):
        data = {"name": "沈晓沫", "rows": ["她是沈晓沫", 3]}
        fresh, n = _replace_obj(data, [("沈晓沫", "沈心沫")])
        self.assertEqual(fresh["name"], "沈心沫")
        self.assertEqual(fresh["rows"][0], "她是沈心沫")
        self.assertEqual(fresh["rows"][1], 3)
        self.assertEqual(n, 2)


if __name__ == "__main__":
    unittest.main()
