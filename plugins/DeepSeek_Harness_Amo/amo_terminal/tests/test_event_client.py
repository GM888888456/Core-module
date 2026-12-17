# -*- coding: utf-8 -*-
"""主动记忆事件捕获（event_client）单元测试。

纯逻辑：纠正识别 / dedup_key / 请求体构造 / fail-open / 调度门控。
不依赖网络与 astrbot，宿主机与容器都能跑：
    python -m pytest tests/test_event_client.py -q
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import sys
import unittest
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def load():
    path = os.path.join(ROOT, "amo_core", "event_client.py")
    spec = importlib.util.spec_from_file_location("amo_event_client", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


EC = load()


class FakeEvent:
    def __init__(self, text, umo="qq:10001", private=True, message_id="42"):
        self.message_str = text
        self.unified_msg_origin = umo
        self._private = private
        self.message_obj = (
            SimpleNamespace(message_id=message_id) if message_id else None
        )

    def is_private_chat(self):
        return self._private


# ---------------------------------------------------------------------------
# 用户纠正识别（保守词表）
# ---------------------------------------------------------------------------


class TestCorrectionHeuristic(unittest.TestCase):
    def test_explicit_corrections_detected(self):
        for text in (
            "不对，是老王开的车",
            "你记错了，我是明天走",
            "我的意思是下周三，不是这周三",
            "其实是老周在家做饭",
            "That's wrong, it's Friday",
            "I meant Tuesday",
        ):
            self.assertTrue(EC.looks_like_user_correction(text), text)

    def test_plain_conversation_not_flagged(self):
        for text in (
            "今天天气不错",
            "好的收到",
            "你吃了吗",
            "",
            "其实我觉得这个方案还行",  # 「其实」单独出现不算；词表是「其实是」
        ):
            # 「其实我觉得」含「其实」但不含「其实是」——确认不误报
            if text == "其实我觉得这个方案还行":
                self.assertFalse(EC.looks_like_user_correction(text), text)
            else:
                self.assertFalse(EC.looks_like_user_correction(text), text)


# ---------------------------------------------------------------------------
# dedup_key 防重
# ---------------------------------------------------------------------------


class TestDedupKey(unittest.TestCase):
    def test_message_id_based_key_is_stable(self):
        a = EC.build_turn_dedup_key("qq:10001", "42", "你好")
        b = EC.build_turn_dedup_key("qq:10001", "42", "完全不同的文本")
        self.assertEqual(a, b)  # 同一条消息重复投递 → 同键（平台侧幂等吸收）
        self.assertEqual(a, "turn:qq:10001:42")

    def test_different_messages_different_keys(self):
        a = EC.build_turn_dedup_key("qq:10001", "42", "你好")
        b = EC.build_turn_dedup_key("qq:10001", "43", "你好")
        self.assertNotEqual(a, b)

    def test_fallback_key_uses_text_hash_and_time_bucket(self):
        now = 1_800_000_000.0
        a = EC.build_turn_dedup_key("qq:1", None, "你好", now=now)
        b = EC.build_turn_dedup_key("qq:1", None, "你好", now=now + 60)  # 同桶
        c = EC.build_turn_dedup_key("qq:1", None, "你好", now=now + 900)  # 跨桶
        d = EC.build_turn_dedup_key("qq:2", None, "你好", now=now)
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)
        self.assertNotEqual(a, d)
        self.assertTrue(a.startswith("turn:qq:1:"))


# ---------------------------------------------------------------------------
# 请求体与候选地址
# ---------------------------------------------------------------------------


class TestEventClientCredentials(unittest.TestCase):
    def test_scoped_terminal_token_preferred_over_legacy_shared_token(self):
        old_scoped = os.environ.get("AMO_DATA_API_TOKEN_TERMINAL")
        old_shared = os.environ.get("AMO_DATA_API_TOKEN")
        try:
            os.environ["AMO_DATA_API_TOKEN_TERMINAL"] = "terminal-scoped"
            os.environ["AMO_DATA_API_TOKEN"] = "legacy-shared"
            self.assertEqual(EC.api_token(), "terminal-scoped")
            os.environ.pop("AMO_DATA_API_TOKEN_TERMINAL", None)
            self.assertEqual(EC.api_token(), "legacy-shared")
        finally:
            if old_scoped is None:
                os.environ.pop("AMO_DATA_API_TOKEN_TERMINAL", None)
            else:
                os.environ["AMO_DATA_API_TOKEN_TERMINAL"] = old_scoped
            if old_shared is None:
                os.environ.pop("AMO_DATA_API_TOKEN", None)
            else:
                os.environ["AMO_DATA_API_TOKEN"] = old_shared

    def test_env_file_token_is_loaded_even_when_api_url_is_preconfigured(self):
        import tempfile

        old_files = EC._AMO_ENV_FILES
        old_url = os.environ.get("AMO_DATA_API_URL")
        old_token = os.environ.get("AMO_DATA_API_TOKEN_TERMINAL")
        with tempfile.NamedTemporaryFile(
            "w", suffix=".env", delete=False, encoding="utf-8"
        ) as fh:
            fh.write("AMO_DATA_API_TOKEN_TERMINAL=from-env-file\\n")
            tmp_path = fh.name
        try:
            os.environ["AMO_DATA_API_URL"] = "https://api.example.test"
            os.environ.pop("AMO_DATA_API_TOKEN_TERMINAL", None)
            EC._AMO_ENV_FILES = (tmp_path,)
            EC._load_env_file()
            self.assertEqual(
                os.environ.get("AMO_DATA_API_TOKEN_TERMINAL"), "from-env-file"
            )
        finally:
            EC._AMO_ENV_FILES = old_files
            if old_url is None:
                os.environ.pop("AMO_DATA_API_URL", None)
            else:
                os.environ["AMO_DATA_API_URL"] = old_url
            if old_token is None:
                os.environ.pop("AMO_DATA_API_TOKEN_TERMINAL", None)
            else:
                os.environ["AMO_DATA_API_TOKEN_TERMINAL"] = old_token
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


class TestRequestBuilding(unittest.TestCase):
    def test_event_request_shape_matches_platform_contract(self):
        req = EC.build_event_request(
            "ConversationTurn",
            text="我们决定采用方案B",
            umo="qq:10001",
            message_id="42",
            dedup_key="turn:qq:10001:42",
            owner_entity_id="owner-1",
            captured_at="2026-12-06T00:00:00+00:00",
        )
        self.assertEqual(req["event_type"], "ConversationTurn")
        self.assertEqual(req["source"], "amo_terminal")
        self.assertEqual(req["dedup_key"], "turn:qq:10001:42")
        self.assertEqual(req["owner_entity_id"], "owner-1")
        self.assertEqual(req["entity_ids"], [])
        # payload.text 必须可被平台 extract_candidates 扫描（_TEXT_KEYS 含 text）
        self.assertEqual(req["payload"]["text"], "我们决定采用方案B")
        self.assertEqual(req["payload"]["message_id"], "42")

    def test_candidate_urls_env_override(self):
        os.environ["AMO_DATA_API_URL"] = "http://example.test:9999"
        try:
            self.assertEqual(EC.candidate_urls(), ["http://example.test:9999"])
        finally:
            del os.environ["AMO_DATA_API_URL"]

    def test_candidate_urls_defaults_and_env_file_loading(self):
        import tempfile

        original_files = EC._AMO_ENV_FILES
        # 无 env 文件时：缺省候选地址（bridge/宿主机通用兜底，不含部署专用服务名）
        EC._AMO_ENV_FILES = ("/nonexistent-amo-data.env",)
        try:
            os.environ.pop("AMO_DATA_API_URL", None)
            os.environ.pop("AMO_DATA_API_URLS", None)
            self.assertEqual(EC.candidate_urls(), list(EC.DEFAULT_CANDIDATE_URLS))
            self.assertEqual(EC.candidate_urls()[0], "http://host.docker.internal:8090")
            # AMO_DATA_API_URLS（逗号分隔）整体覆盖候选清单
            os.environ["AMO_DATA_API_URLS"] = "http://a.test:8090, http://b.test:8090"
            self.assertEqual(
                EC.candidate_urls(), ["http://a.test:8090", "http://b.test:8090"]
            )
        finally:
            EC._AMO_ENV_FILES = original_files
            os.environ.pop("AMO_DATA_API_URLS", None)

        # env 文件加载：与 data_platform 同语义（只认 AMO_DATA_ 白名单键）
        with tempfile.NamedTemporaryFile(
            "w", suffix=".env", delete=False, encoding="utf-8"
        ) as fh:
            fh.write("# comment\nAMO_DATA_API_URL=http://envfile.test:8090\nOTHER_KEY=x\n")
            tmp_path = fh.name
        EC._AMO_ENV_FILES = (tmp_path,)
        try:
            os.environ.pop("AMO_DATA_API_URL", None)
            self.assertEqual(EC.candidate_urls(), ["http://envfile.test:8090"])
            self.assertNotIn("OTHER_KEY", os.environ)
        finally:
            EC._AMO_ENV_FILES = original_files
            os.environ.pop("AMO_DATA_API_URL", None)
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


# ---------------------------------------------------------------------------
# fail-open：不可达/无 httpx 时静默返回 None，不抛异常
# ---------------------------------------------------------------------------


class TestFailOpen(unittest.TestCase):
    def test_emit_event_unreachable_returns_none(self):
        async def run():
            return await EC.emit_event(
                "ConversationTurn",
                text="你好",
                umo="qq:10001",
                message_id="42",
                dedup_key="turn:qq:10001:42",
                base_urls=["http://127.0.0.1:1"],  # 端口必被拒绝
                timeout=0.5,
            )

        # 无论 httpx 是否安装、连接是否被拒绝，都必须返回 None 且不抛异常
        self.assertIsNone(asyncio.run(run()))

    def test_emit_wrappers_fail_open(self):
        async def run():
            turn = await EC.emit_conversation_turn(
                "你好", "qq:10001", message_id="42",
                base_urls=["http://127.0.0.1:1"], timeout=0.5,
            )
            correction = await EC.emit_user_correction(
                "不对", "qq:10001", message_id="43",
                base_urls=["http://127.0.0.1:1"], timeout=0.5,
            )
            return turn, correction

        turn, correction = asyncio.run(run())
        self.assertIsNone(turn)
        self.assertIsNone(correction)


# ---------------------------------------------------------------------------
# 调度门控：私聊才捕获、命令/空文本跳过、纠正路由到 UserCorrection
# ---------------------------------------------------------------------------


class TestScheduleTurnCapture(unittest.TestCase):
    def test_group_message_not_scheduled(self):
        event = FakeEvent("群里说的话", private=False)

        async def run():
            return EC.schedule_turn_capture(event)

        self.assertIsNone(asyncio.run(run()))

    def test_empty_and_command_messages_not_scheduled(self):
        async def run():
            return (
                EC.schedule_turn_capture(FakeEvent("")),
                EC.schedule_turn_capture(FakeEvent("   ")),
                EC.schedule_turn_capture(FakeEvent("/money 100")),
            )

        empty, blank, command = asyncio.run(run())
        self.assertIsNone(empty)
        self.assertIsNone(blank)
        self.assertIsNone(command)

    def test_private_turn_schedules_task_and_routes_correction(self):
        calls = []

        async def fake_emit(event_type, **kwargs):
            calls.append((event_type, kwargs.get("dedup_key")))
            return {"created": True}

        original = EC.emit_event
        EC.emit_event = fake_emit
        try:
            async def run():
                normal = FakeEvent("我们决定采用方案B")
                correction = FakeEvent("不对，是老王开的")
                t1 = EC.schedule_turn_capture(normal)
                t2 = EC.schedule_turn_capture(correction)
                await asyncio.gather(t1, t2)
                return t1, t2

            asyncio.run(run())
        finally:
            EC.emit_event = original

        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][0], "ConversationTurn")
        self.assertEqual(calls[0][1], "turn:qq:10001:42")
        self.assertEqual(calls[1][0], "UserCorrection")

    def test_schedule_survives_emit_failure(self):
        async def boom(event_type, **kwargs):
            raise RuntimeError("boom")

        original = EC.emit_event
        EC.emit_event = boom
        try:
            async def run():
                task = EC.schedule_turn_capture(FakeEvent("你好"))
                await task  # 任务内部已兜底，不应向外抛
                return task

            task = asyncio.run(run())
            self.assertIsNotNone(task)
            self.assertTrue(task.done())
            self.assertIsNone(task.exception())
        finally:
            EC.emit_event = original


# ---------------------------------------------------------------------------
# 深化捕获：消息路由（classify_message）——保守词表 + 优先级
# ---------------------------------------------------------------------------


class TestMessageRouting(unittest.TestCase):
    def test_correction_wins_over_weaker_signals(self):
        # 「不对」纠正优先于句中的兴趣/承诺词
        self.assertEqual(
            EC.classify_message("不对，我喜欢的是茶不是咖啡"),
            ("UserCorrection", "correction"),
        )
        self.assertEqual(
            EC.classify_message("你记错了，我答应过的是周末"),
            ("UserCorrection", "correction"),
        )

    def test_promise_before_interest(self):
        self.assertEqual(
            EC.classify_message("我答应你，以后常去你家店里"),
            ("PromiseMade", "promise"),
        )

    def test_interest_detected(self):
        self.assertEqual(
            EC.classify_message("我最近迷上了手冲咖啡"),
            ("InterestExpressed", "interest"),
        )
        self.assertEqual(
            EC.classify_message("我对陶艺很感兴趣"),
            ("InterestExpressed", "interest"),
        )

    def test_schedule_detected(self):
        self.assertEqual(
            EC.classify_message("周末有空去你那儿"),
            ("ScheduleMentioned", "schedule"),
        )
        self.assertEqual(
            EC.classify_message("待会儿再聊"),
            ("ScheduleMentioned", "schedule"),
        )

    def test_emotion_detected(self):
        self.assertEqual(
            EC.classify_message("今天有点难过，不想说话"),
            ("EmotionTriggered", "emotion"),
        )

    def test_plain_message_defaults_to_turn(self):
        self.assertEqual(
            EC.classify_message("今天天气不错"),
            ("ConversationTurn", "turn"),
        )
        self.assertEqual(EC.classify_message(""), ("ConversationTurn", "turn"))

    def test_english_routing(self):
        self.assertEqual(
            EC.classify_message("I promise I'll be there"),
            ("PromiseMade", "promise"),
        )
        self.assertEqual(
            EC.classify_message("I love this song"),
            ("InterestExpressed", "interest"),
        )


# ---------------------------------------------------------------------------
# 请求体 category 与调度路由
# ---------------------------------------------------------------------------


class TestCategoryPayload(unittest.TestCase):
    def test_build_event_request_with_category(self):
        req = EC.build_event_request(
            "InterestExpressed",
            text="我喜欢咖啡",
            umo="qq:1",
            message_id="9",
            dedup_key="turn:qq:1:9",
            category="interest",
        )
        self.assertEqual(req["payload"]["category"], "interest")
        # 无 category 时不写入该键（保持旧请求体形状）
        req2 = EC.build_event_request("ConversationTurn", text="x", umo="qq:1")
        self.assertNotIn("category", req2["payload"])

    def test_schedule_routes_new_event_types(self):
        calls = []

        async def fake_emit(event_type, **kwargs):
            calls.append((event_type, kwargs.get("category")))
            return {"created": True}

        original = EC.emit_event
        EC.emit_event = fake_emit
        try:
            async def run():
                tasks = [
                    EC.schedule_turn_capture(FakeEvent("我答应你以后常去")),
                    EC.schedule_turn_capture(FakeEvent("我迷上了陶艺", message_id="43")),
                    EC.schedule_turn_capture(FakeEvent("周末去你家", message_id="44")),
                    EC.schedule_turn_capture(FakeEvent("有点难过", message_id="45")),
                    EC.schedule_turn_capture(FakeEvent("今天天气不错", message_id="46")),
                ]
                await asyncio.gather(*tasks)

            asyncio.run(run())
        finally:
            EC.emit_event = original

        self.assertEqual(
            calls,
            [
                ("PromiseMade", "promise"),
                ("InterestExpressed", "interest"),
                ("ScheduleMentioned", "schedule"),
                ("EmotionTriggered", "emotion"),
                ("ConversationTurn", "turn"),
            ],
        )

    def test_new_emit_wrappers_fail_open(self):
        async def run():
            results = await asyncio.gather(
                EC.emit_interest_expressed("喜欢咖啡", "qq:1", base_urls=["http://127.0.0.1:1"], timeout=0.5),
                EC.emit_schedule_mentioned("周末去", "qq:1", base_urls=["http://127.0.0.1:1"], timeout=0.5),
                EC.emit_emotion_triggered("难过", "qq:1", base_urls=["http://127.0.0.1:1"], timeout=0.5),
                EC.emit_promise_made("我答应你", "qq:1", base_urls=["http://127.0.0.1:1"], timeout=0.5),
            )
            return results

        self.assertEqual(asyncio.run(run()), [None, None, None, None])


if __name__ == "__main__":
    unittest.main()