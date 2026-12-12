# -*- coding: utf-8 -*-
"""爱称识别回归测试（2026-12-06，Agent005）。

背景：爱称按人存（kv ``lover_pet_names[uid]``），群友名单是空的——群友喊
「沫酱」她认不出。2026-12-06 补了两层：
1. 数据：用户给的爱称（沫酱/沫子/心沫/小沫/憨憨/宝）写进墨辞烟 uid 的
   ``lover_pet_names``（插件本地 kv，amo_forever.db）；
2. 代码：``HER_OWN_PET_NAMES`` 总表 + ``pet_name_hits()``，任何人喊都认得，
   上下文注入【爱称】标注；憨憨/宝是恋人专用，外人喊时注明专属。

守住：总表内容、命中判定（含群友场景）、_pet_names_of_me 读新 kv、
context.py 真的接了标注、线上 kv 写入在位。
"""

from __future__ import annotations

import importlib.util
import os
import sqlite3
import sys
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def load_context_isolated():
    """把 context.py 装进一个空壳包里跑：.shared/.core_rules 用 stub，
    .context_budget 用真模块（它本身是独立的）。不污染 sys.modules 里的
    真 amo_core 包。"""
    pkg = types.ModuleType("petname_pkg")
    pkg.__path__ = []
    sys.modules["petname_pkg"] = pkg

    shared = types.ModuleType("petname_pkg.shared")
    sys.modules["petname_pkg.shared"] = shared

    core_rules = types.ModuleType("petname_pkg.core_rules")
    core_rules.core_parts = lambda **kw: []
    core_rules.looks_abstract = lambda text: False
    # 2026-12-06：liberal-arts 给 context.py 加了 looks_knowledge_qa 导入，
    # 桩里补上（否则 petname_pkg 隔离导入当场 ImportError）。
    core_rules.looks_knowledge_qa = lambda text: False
    sys.modules["petname_pkg.core_rules"] = core_rules

    spec = importlib.util.spec_from_file_location(
        "petname_pkg.context_budget", os.path.join(ROOT, "amo_core/context_budget.py"))
    budget = importlib.util.module_from_spec(spec)
    sys.modules["petname_pkg.context_budget"] = budget
    spec.loader.exec_module(budget)

    spec = importlib.util.spec_from_file_location(
        "petname_pkg.context", os.path.join(ROOT, "amo_core/context.py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules["petname_pkg.context"] = module
    spec.loader.exec_module(module)
    return module


CTX = load_context_isolated()


def read(path):
    with open(os.path.join(ROOT, path), encoding="utf-8") as handle:
        return handle.read()


class FakeDB:
    def __init__(self, store):
        self._store = store

    def kv_get(self, key, default=None):
        return self._store.get(key, default)


class Host(CTX.ContextMixin):
    def __init__(self, store):
        self.db = FakeDB(store)


class MasterTableTest(unittest.TestCase):
    def test_table_has_user_given_names(self):
        self.assertEqual(
            CTX.HER_OWN_PET_NAMES,
            ("沫酱", "沫子", "心沫", "小沫", "憨憨", "宝"))

    def test_lover_only_marked(self):
        self.assertEqual(CTX.HER_OWN_PET_NAMES_LOVER_ONLY, ("憨憨", "宝"))
        for w in CTX.HER_OWN_PET_NAMES_LOVER_ONLY:
            self.assertIn(w, CTX.HER_OWN_PET_NAMES)


class PetNameHitsTest(unittest.TestCase):
    def test_group_friend_calling_mojiang_recognized(self):
        # 群友名单是空的也没关系：总表按词认，不看 uid
        hits, lover_only = CTX.pet_name_hits("沫酱在吗")
        self.assertIn("沫酱", hits)
        self.assertEqual(lover_only, [])

    def test_lover_only_words_hit_and_flagged(self):
        hits, lover_only = CTX.pet_name_hits("憨憨过来")
        self.assertIn("憨憨", hits)
        self.assertIn("憨憨", lover_only)
        hits, lover_only = CTX.pet_name_hits("宝，在干嘛")
        self.assertIn("宝", hits)
        self.assertIn("宝", lover_only)

    def test_no_false_hit_on_plain_text(self):
        hits, lover_only = CTX.pet_name_hits("今天天气不错，吃饭了没")
        self.assertEqual(hits, [])
        self.assertEqual(lover_only, [])

    def test_empty_input(self):
        self.assertEqual(CTX.pet_name_hits(""), ([], []))
        self.assertEqual(CTX.pet_name_hits(None), ([], []))


class PetNamesOfMeTest(unittest.TestCase):
    def test_reads_new_kv_for_lover(self):
        store = {"lover_pet_names": {
            "3261748099": ["沫酱", "沫子", "心沫", "小沫", "憨憨", "宝",
                           "tt", "咋", "F", "妈妈"],
        }}
        host = Host(store)
        line = host._pet_names_of_me("3261748099")
        # 旧过滤规则不变（咋/妈妈被滤掉），取前 3 个干净的
        self.assertEqual(line, "沫酱、沫子、心沫")

    def test_group_friend_has_empty_list(self):
        # 群友没有按人名单——这正是总表存在的原因
        store = {"lover_pet_names": {"3261748099": ["沫酱"]}}
        host = Host(store)
        self.assertEqual(host._pet_names_of_me("888888"), "")


class WiringTest(unittest.TestCase):
    def test_context_builder_uses_master_table(self):
        src = read("amo_core/context.py")
        self.assertIn("_pet_hits, _pet_hits_lover_only = pet_name_hits(", src,
                      "上下文没接爱称总表识别")
        self.assertIn("*([_pet_hit_line] if _pet_hit_line else [])", src,
                      "【爱称】标注没进 parts")

    def test_annotation_wording(self):
        src = read("amo_core/context.py")
        self.assertIn("爱称总表", src)
        self.assertIn("专属爱称", src, "恋人专用（憨憨/宝）没有标注")


LIVE_DB = "/data/astrbot/plugin_data/Astrbot_Amo_forever/amo_forever.db"
LIVE_UID = "3261748099"  # 墨辞烟（profiles relation=相恋）


@unittest.skipUnless(os.path.exists(LIVE_DB), "线上库不在（CI 环境）")
class LiveKvTest(unittest.TestCase):
    def test_lover_pet_names_written(self):
        import json
        conn = sqlite3.connect("file:%s?mode=ro" % LIVE_DB, uri=True)
        row = conn.execute(
            "select value from kv where key='lover_pet_names'").fetchone()
        conn.close()
        store = json.loads(row[0]) if row and row[0] else {}
        names = [str(x) for x in (store.get(LIVE_UID) or [])]
        for w in ("沫酱", "沫子", "心沫", "小沫", "憨憨", "宝"):
            self.assertIn(w, names, "线上 kv 缺爱称：%s" % w)
        # 总表词排在最前（_pet_names_of_me 只取前 3 个干净的）
        self.assertEqual(names[:6], ["沫酱", "沫子", "心沫", "小沫", "憨憨", "宝"])


if __name__ == "__main__":
    unittest.main()