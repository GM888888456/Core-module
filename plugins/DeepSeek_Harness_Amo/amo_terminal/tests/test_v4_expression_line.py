# -*- coding: utf-8 -*-
"""reply._v4_expression_line × persona_client 协同单测（V4-1 深化④）。

用 astrbot 桩导入真实 amo_core.reply / amo_core.persona_client，monkeypatch
客户端返回（joy / 中性 / 服务不可达 / 关系透传），验证【此刻表达】注入：
  * 非中性情绪 → 注入语气＋情绪行；
  * 中性基线（calm·natural 或 calm·「自然…」适配风格）→ 不注入（不每轮复读）；
  * 客户端不可达 → fail-open 空串，不阻断回复。

宿主机与容器都能跑：
    cd /data/astrbot/plugins/DeepSeek_Harness_Amo_Terminal && python -m pytest tests/test_v4_expression_line.py -q
"""

from __future__ import annotations

import importlib
import os
import sys
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


class _Any:
    """任意属性访问都返回可调用桩（logger.debug(...) 等）。"""

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return self

    def __call__(self, *args, **kwargs):
        return None


def _stub_astrbot() -> None:
    if "astrbot" in sys.modules:
        return

    def _mod(name: str) -> types.ModuleType:
        m = types.ModuleType(name)
        m.__getattr__ = lambda attr: _Any() if not attr.startswith("__") else None
        return m

    sys.modules["astrbot"] = _mod("astrbot")
    sys.modules["astrbot.api"] = _mod("astrbot.api")
    sys.modules["astrbot.api.event"] = _mod("astrbot.api.event")
    sys.modules["astrbot.api.star"] = _mod("astrbot.api.star")


_stub_astrbot()
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

reply_mod = importlib.import_module("amo_core.reply")
client_mod = importlib.import_module("amo_core.persona_client")

ReplyMixin = reply_mod.ReplyMixin


def _patch_client(hint=None, emo=None, hint_exc=None, emo_exc=None, record=None):
    """把 persona_client 的两个入口换成 async 桩，返回还原函数。"""
    original_hint = client_mod.get_expression_hint
    original_emo = client_mod.get_emotion_state

    async def _hint(*args, **kwargs):
        if record is not None:
            record.append(("hint", args, kwargs))
        if hint_exc is not None:
            raise hint_exc
        return hint if hint is not None else dict(client_mod.NEUTRAL_EXPRESSION_HINT)

    async def _emo(*args, **kwargs):
        if record is not None:
            record.append(("emo", args, kwargs))
        if emo_exc is not None:
            raise emo_exc
        return emo if emo is not None else {"emotion": dict(client_mod.NEUTRAL_EMOTION)}

    client_mod.get_expression_hint = _hint
    client_mod.get_emotion_state = _emo

    def restore():
        client_mod.get_expression_hint = original_hint
        client_mod.get_emotion_state = original_emo

    return restore


JOY_HINT = {
    "register": "自然、简洁、QQ私聊式普通话",
    "tone": "轻快上扬，可以自然打趣",
    "warmth": "高",
    "pacing": "自然节奏",
    "style": "撒娇轻快，话里带甜",
    "relationship": "intimate",
    "notes": [],
    "avoid_misread": [],
    "format_forbidden": [],
    "source": "data_platform",
}
JOY_EMO = {
    "emotion": {"emotion": "joy", "intensity": 0.8, "mood": "轻快",
                "source_event_ref": "memory_events:t1", "changed_because": "经历 memory_events:t1"},
    "source": "data_platform",
}
NEUTRAL_ADAPTED_HINT = {
    "tone": "自然放松，直接说重点",
    "style": "自然松弛，有一搭没一搭",  # 数据平台 calm×intimate 适配风格（不再是 "natural"）
    "warmth": "中",
    "pacing": "自然节奏",
    "relationship": "intimate",
    "source": "data_platform",
}
NEUTRAL_EMO = {"emotion": {"emotion": "calm", "intensity": 0.1, "mood": "平稳"}}


class V4ExpressionLineTest(unittest.IsolatedAsyncioTestCase):
    async def test_joy_injects_expression_line(self):
        restore = _patch_client(hint=JOY_HINT, emo=JOY_EMO)
        try:
            line = await ReplyMixin._v4_expression_line(None, "沈心沫")
        finally:
            restore()
        self.assertIn("【此刻表达】", line)
        self.assertIn("轻快上扬", line)          # tone 注入
        self.assertIn("当前情绪轻快", line)       # 情绪中文映射
        self.assertIn("情绪比较强", line)         # intensity 0.8 ≥ 0.75

    async def test_neutral_adapted_style_not_injected(self):
        # calm × intimate 适配风格（「自然松弛…」）属基线 → 不注入（防每轮复读）
        restore = _patch_client(hint=NEUTRAL_ADAPTED_HINT, emo=NEUTRAL_EMO)
        try:
            line = await ReplyMixin._v4_expression_line(None, "沈心沫")
        finally:
            restore()
        self.assertEqual(line, "")

    async def test_neutral_client_fallback_not_injected(self):
        restore = _patch_client(
            hint=dict(client_mod.NEUTRAL_EXPRESSION_HINT),
            emo={"emotion": dict(client_mod.NEUTRAL_EMOTION)},
        )
        try:
            line = await ReplyMixin._v4_expression_line(None, "沈心沫")
        finally:
            restore()
        self.assertEqual(line, "")

    async def test_client_unreachable_fail_open(self):
        restore = _patch_client(hint_exc=ConnectionError("route down"),
                                emo_exc=ConnectionError("route down"))
        try:
            line = await ReplyMixin._v4_expression_line(None, "沈心沫")
        finally:
            restore()
        self.assertEqual(line, "")  # 不阻断回复

    async def test_subject_passthrough(self):
        record: list = []
        restore = _patch_client(hint=JOY_HINT, emo=JOY_EMO, record=record)
        try:
            await ReplyMixin._v4_expression_line(None, "沈心沫")
        finally:
            restore()
        calls = [args for name, args, kwargs in record if name == "hint"]
        self.assertTrue(calls and calls[0] and calls[0][0] == "沈心沫")


if __name__ == "__main__":
    unittest.main()