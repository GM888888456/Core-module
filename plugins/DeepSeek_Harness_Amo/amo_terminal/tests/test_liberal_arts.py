# -*- coding: utf-8 -*-
"""文科知识画像注入（LiberalArtsMixin）单测：纯逻辑，不连库。

覆盖：科目门控（KNOWLEDGE_QA）、渲染（her_view/associations/feeling 进行、
日语 ability/phrases）、trait 行与 canon 两种形态归一、三级 fail-open
（数据平台→快照→canon，全失败返回 []）、TTL 缓存、长字段截断。

    python -m pytest tests/test_liberal_arts.py -q
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from amo_core.liberal_arts import (  # noqa: E402
    LA_SUBJECT_ORDER,
    LiberalArtsMixin,
    _la_norm_traits,
    _la_render_subject,
    _la_subject_hits,
)

CANON_VALUE_HISTORY = {
    "name": "历史",
    "level": "扎实",
    "grounded": ["课本＋剧＋爷爷讲古三路输入"],
    "her_view": "历史不是背年份，是看当时的人怎么做选择；条约在她那里是一张「屈辱清单」。",
    "associations": ["朝代更替 ↔ 家里辈分与家风的变迁", "近代条约 ↔ 「割赔开设」口诀"],
    "feeling": "讲历史时语气会放慢，带点感慨。",
}
CANON_VALUE_JAPANESE = {
    "name": "日语",
    "level": "懂",
    "her_view": "日语给她一种「换了个说法」的松弛感。",
    "associations": ["敬语 ↔ 距离的尺子"],
    "ability": {"recognize": True, "speak_occasionally": True, "understand": True},
    "phrases": [{"jp": "そだね", "meaning": "可不是嘛/是啊"}],
    "feeling": "用日语时带点小小得意。",
}
TRAIT_ROWS = [
    {"key": "knowledge_history", "value": CANON_VALUE_HISTORY},
    {"key": "knowledge_japanese", "value": CANON_VALUE_JAPANESE},
]


class _Stub(LiberalArtsMixin):
    """最小宿主桩：可注入数据平台 trait 行；本地源按 plugin_dir 解析。"""

    def __init__(self, rows=None, plugin_dir=""):
        self.plugin_dir = plugin_dir
        self._data_calls = 0
        self._rows = rows

        outer = self

        class _Mem:
            async def persona_traits(self, bot_id):
                outer._data_calls += 1
                return outer._rows

        self._mem = _Mem() if rows is not None else None

    def _data_mem(self):
        return self._mem

    def _data_bot_id(self):
        return "bot-1"

    def cfg_float(self, key, default):
        return default


class TestSubjectGating(unittest.TestCase):
    def test_history_query_hits_history(self):
        self.assertEqual(_la_subject_hits("三国那些事，朝代为什么会更替？"), ["history"])

    def test_japanese_query_hits_japanese(self):
        self.assertIn("japanese", _la_subject_hits("五十音图到底怎么记？"))

    def test_multi_subject_capped(self):
        hits = _la_subject_hits("三国和唐朝的历史，还有长江的地理")
        self.assertLessEqual(len(hits), 3)

    def test_non_knowledge_query_returns_empty(self):
        self.assertEqual(_la_subject_hits(""), [])
        self.assertEqual(_la_subject_hits("今天吃什么？"), [])
        self.assertEqual(_la_subject_hits("在干嘛呢"), [])


class TestRender(unittest.TestCase):
    def test_history_line_carries_understanding(self):
        line = _la_render_subject("history", CANON_VALUE_HISTORY)
        self.assertIn("【文科·历史】", line)
        self.assertIn("她的看法：历史不是背年份", line)
        self.assertIn("联想：", line)
        self.assertIn("感受：", line)

    def test_japanese_line_carries_ability_and_phrases(self):
        line = _la_render_subject("japanese", CANON_VALUE_JAPANESE)
        self.assertIn("能力：识别/偶尔用/有理解", line)
        self.assertIn("口头禅：そだね", line)

    def test_empty_value_renders_nothing(self):
        self.assertEqual(_la_render_subject("history", {}), "")
        self.assertEqual(_la_render_subject("history", None), "")


class TestNormTraits(unittest.TestCase):
    def test_trait_rows_and_canon_normalize_same(self):
        from_rows = _la_norm_traits(TRAIT_ROWS)
        from_canon = _la_norm_traits({"subjects": {
            "history": CANON_VALUE_HISTORY, "japanese": CANON_VALUE_JAPANESE}})
        self.assertEqual(set(from_rows), set(from_canon))
        self.assertEqual(set(from_rows), {"history", "japanese"})
        self.assertEqual(from_rows["history"]["her_view"], CANON_VALUE_HISTORY["her_view"])

    def test_unknown_subject_keys_ignored(self):
        rows = [{"key": "knowledge_math", "value": {"her_view": "x"}}]
        self.assertEqual(_la_norm_traits(rows), {})


class TestFailOpen(unittest.TestCase):
    def test_all_sources_missing_returns_empty(self):
        env_backup = os.environ.pop("LIBERAL_ARTS_CANON", None)
        try:
            stub = _Stub(rows=None, plugin_dir=tempfile.mkdtemp())
            lines = asyncio.run(stub._liberal_arts_context_lines("三国历史"))
            self.assertEqual(lines, [])
        finally:
            if env_backup is not None:
                os.environ["LIBERAL_ARTS_CANON"] = env_backup

    def test_data_tier_used_and_cached(self):
        stub = _Stub(rows=TRAIT_ROWS)
        first = asyncio.run(stub._liberal_arts_context_lines("三国历史"))
        second = asyncio.run(stub._liberal_arts_context_lines("条约赔款"))
        self.assertTrue(first and "她的看法" in first[0])
        self.assertTrue(second)
        self.assertEqual(stub._data_calls, 1)  # TTL 缓存：第二次不打数据平台

    def test_snapshot_tier_used_when_no_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            snapshot = {"subjects": {"history": CANON_VALUE_HISTORY}}
            with open(os.path.join(tmp, "liberal_arts_snapshot.json"), "w",
                      encoding="utf-8") as fh:
                json.dump(snapshot, fh, ensure_ascii=False)
            stub = _Stub(rows=None, plugin_dir=tmp)
            lines = asyncio.run(stub._liberal_arts_context_lines("历史"))
            self.assertEqual(len(lines), 1)
            self.assertIn("屈辱清单", lines[0])


class TestClip(unittest.TestCase):
    def test_long_her_view_is_clipped(self):
        value = dict(CANON_VALUE_HISTORY)
        value["her_view"] = "长" * 300
        line = _la_render_subject("history", value)
        self.assertLess(len(line), 200)
        self.assertIn("…", line)


if __name__ == "__main__":
    unittest.main()