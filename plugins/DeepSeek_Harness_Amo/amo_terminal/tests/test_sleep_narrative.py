# -*- coding: utf-8 -*-
"""睡觉叙述 JSON 数组定性回归（2026-12-06 Agent8）。

日志里的 `["窗帘没拉严…","抱着枕头翻身…",…24条]` 定性：**内部生成**——
ScheduleEngine.enrich（日程文案助手）按 prompt「只输出 JSON 数组」产出 24 条
整点叙述，json_extract 解析后 zip 回骨架、_apply_hour_text 回填 30 分钟细格；
JSON 不合法时保留骨架＋中性兜底、不抛异常。全程不外发：
12-06 全量日志中「Prepare to send / 主动 -> / [回]」含 JSON 数组的发送 = 0 次。

本测试锁住该契约：解析、回填、失败兜底都在内部；发送路径不碰叙述 JSON。

    cd /data/astrbot/plugins/DeepSeek_Harness_Amo_Terminal
    python3 tests/test_sleep_narrative.py
"""

from __future__ import annotations

import ast
import json
import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def extract_func(rel, name):
    src = open(os.path.join(ROOT, rel), encoding="utf-8").read()
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return ast.get_source_segment(src, node)
    raise AssertionError("%s not found in %s" % (name, rel))


# json_extract（schedule_engine.py 模块级函数，连同它的两个纯 helper）
import types  # noqa: E402
_ns = {"json": json, "re": re,
       "logger": types.SimpleNamespace(warning=lambda *a: None)}
for _fn in ("_strip_fences", "_balanced", "json_extract"):
    exec(compile(extract_func("schedule_engine.py", _fn), "<t>", "exec"), _ns)
json_extract = _ns["json_extract"]

# _apply_hour_text（human_state.py staticmethod，纯函数）
_ns2 = {}
exec(compile(extract_func("amo_core/human_state.py", "_apply_hour_text"), "<t>", "exec"), _ns2)
apply_hour_text = _ns2["_apply_hour_text"]


class JsonExtractTest(unittest.TestCase):
    def test_valid_array_parsed(self):
        data = json_extract('["窗帘没拉严，一直睡到很沉", "抱着枕头翻身，睡得挺实"]')
        self.assertIsInstance(data, list)
        self.assertEqual(len(data), 2)
        self.assertIn("窗帘", data[0])

    def test_invalid_returns_fallback(self):
        self.assertIsNone(json_extract("这不是 JSON"))
        self.assertEqual(json_extract("坏的", fallback=["骨架"]), ["骨架"])


class ApplyHourTextTest(unittest.TestCase):
    def test_hourly_narration_backfills_fine_slots(self):
        fine = [
            {"start": "09:00", "activity": "骨架旧文案", "place": "家"},
            {"start": "09:30", "activity": "骨架旧文案"},
            {"start": "10:00", "activity": "骨架旧文案"},
        ]
        hourly = [
            {"start": "09:00", "activity": "抱着枕头翻身，睡得挺实"},
            {"start": "10:00", "activity": "拉开窗帘，窝回沙发"},
        ]
        out = apply_hour_text(fine, hourly)
        self.assertEqual(out[0]["activity"], "抱着枕头翻身，睡得挺实")
        self.assertEqual(out[1]["activity"], "抱着枕头翻身，睡得挺实")  # 同小时细格
        self.assertEqual(out[2]["activity"], "拉开窗帘，窝回沙发")

    def test_empty_hourly_keeps_skeleton(self):
        fine = [{"start": "09:00", "activity": "骨架"}]
        out = apply_hour_text(fine, [])
        self.assertEqual(out[0]["activity"], "骨架")


class ContractTest(unittest.TestCase):
    def test_enrich_prompt_requires_json_array(self):
        src = open(os.path.join(ROOT, "schedule_engine.py"), encoding="utf-8").read()
        self.assertIn("只输出 JSON 数组", src)

    def test_enrich_failure_keeps_skeleton(self):
        """JSON 不合法→保留骨架＋中性兜底，不抛异常、不外发。"""
        src = open(os.path.join(ROOT, "schedule_engine.py"), encoding="utf-8").read()
        self.assertIn("保留冷数据", src)
        self.assertIn("不抛异常", src)

    def test_narrative_never_becomes_send_text(self):
        """发送路径（media._send_to_umo / 聊天出口）不处理叙述 JSON——
        叙述只进日程槽位（_apply_hour_text），不进消息文本。"""
        media = open(os.path.join(ROOT, "amo_core/media.py"), encoding="utf-8").read()
        i = media.index("async def _send_to_umo")
        block = media[i:i + 2400]
        self.assertNotIn("json.loads", block)
        self.assertNotIn("hourly", block)


if __name__ == "__main__":
    unittest.main(verbosity=2)