# -*- coding: utf-8 -*-
"""情景经历记忆客户端（amo_core/episodic_client.py）的测试。

纯逻辑 + 注入假 HTTP 客户端，不触真实数据平台：
- from_env / enabled 配置判定（含 env 文件加载、超时钳制）；
- record/retrieve 成功路径的请求形态（路径/参数/请求体）；
- **fail-open 硬边界**：未配置、连接异常、HTTP 错误、非字典响应、
  空标题/空查询——一律静默跳过（None/[]），绝不抛错阻断对话。
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import sys
import tempfile
import unittest


def load():
    here = os.path.dirname(os.path.abspath(__file__))
    root = os.path.dirname(here)
    spec = importlib.util.spec_from_file_location(
        "amo_episodic_client", os.path.join(root, "amo_core", "episodic_client.py")
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


EC = load()


class FakeResponse:
    def __init__(self, status_code=200, payload=None, content=b"{}", text=""):
        self.status_code = status_code
        self._payload = payload
        self.content = content
        self.text = text or ("{}" if content else "")

    def json(self):
        if self._payload is None:
            raise ValueError("no json body")
        return self._payload


class FakeClient:
    """按 (method, path) 约定行为：异常/状态码/响应体。"""

    def __init__(self, behavior=None):
        self.behavior = behavior or {}
        self.calls: list[tuple[str, str, dict]] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None

    async def post(self, path, **kwargs):
        self.calls.append(("post", path, kwargs))
        return self._respond("post", path)

    async def get(self, path, **kwargs):
        self.calls.append(("get", path, kwargs))
        return self._respond("get", path)

    def _respond(self, method, path):
        behavior = self.behavior.get((method, path), self.behavior.get((method, "*")))
        if isinstance(behavior, BaseException):
            raise behavior
        if isinstance(behavior, int):
            return FakeResponse(status_code=behavior, content=b"")
        if isinstance(behavior, FakeResponse):
            return behavior
        return FakeResponse(payload=behavior if behavior is not None else {"ok": True})


def factory_for(client):
    def factory(base_url, token, timeout=8.0):
        return client

    return factory


def client_for(behavior=None, **kwargs):
    fake = FakeClient(behavior)
    client = EC.EpisodicClient(
        "http://platform.test", "token-x",
        "22222222-2222-2222-2222-222222222222",
        client_factory=factory_for(fake), **kwargs,
    )
    return client, fake


class ConfigTests(unittest.TestCase):
    def test_from_env_and_enabled(self):
        env = {
            "AMO_DATA_API_URL": "http://platform.test/",
            "AMO_DATA_API_TOKEN": "tok",
            "AMO_DATA_OWNER_ENTITY_ID": "22222222-2222-2222-2222-222222222222",
        }
        saved = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        try:
            client = EC.EpisodicClient.from_env()
            self.assertTrue(client.enabled)
            self.assertEqual(client.base_url, "http://platform.test")  # 尾斜杠被去掉
            self.assertEqual(client.timeout, 8.0)
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_disabled_without_full_config(self):
        client = EC.EpisodicClient("http://platform.test", "", "")
        self.assertFalse(client.enabled)

    def test_timeout_clamped(self):
        self.assertEqual(EC.EpisodicClient(timeout=0.1).timeout, 1.0)
        self.assertEqual(EC.EpisodicClient(timeout=1000).timeout, 60.0)
        self.assertEqual(EC.EpisodicClient(timeout="bad").timeout, 8.0)

    def test_env_file_loader(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_file = os.path.join(tmp, "amo_data.env")
            with open(env_file, "w", encoding="utf-8") as fh:
                fh.write("# comment\nAMO_DATA_API_URL=http://from.file\nOTHER_KEY=x\n")
            original = EC._ENV_FILE_CANDIDATES
            EC._ENV_FILE_CANDIDATES = (env_file,)
            os.environ.pop("AMO_DATA_API_URL", None)
            try:
                EC._load_env()
                self.assertEqual(os.environ.get("AMO_DATA_API_URL"), "http://from.file")
                self.assertNotIn("OTHER_KEY", os.environ)  # 只认 AMO_DATA_*/AMO_EPISODIC_* 前缀
            finally:
                EC._ENV_FILE_CANDIDATES = original
                os.environ.pop("AMO_DATA_API_URL", None)

    def test_env_file_loader_missing_file_no_raise(self):
        original = EC._ENV_FILE_CANDIDATES
        EC._ENV_FILE_CANDIDATES = ("/nonexistent/amo_data.env",)
        try:
            EC._load_env()  # 不得抛错
        finally:
            EC._ENV_FILE_CANDIDATES = original


class RecordTests(unittest.TestCase):
    def test_record_success_sends_full_payload(self):
        client, fake = client_for()
        result = asyncio.run(client.record(
            "周末去咖啡店",
            why="想找个安静地方看书",
            choice={"value": "% Arabica", "epistemic_status": "USER_STATED"},
            feeling="比预期安静",
            stages=[{"stage": "act", "started_at": "2026-12-05T08:40:00+00:00"}],
            source_pointers=[{"source_table": "memory_items", "source_id": "x"}],
            domain="daily_life",
        ))
        self.assertIsInstance(result, dict)
        self.assertEqual(len(fake.calls), 1)
        method, path, kwargs = fake.calls[0]
        self.assertEqual((method, path), ("post", "/v1/episodic/record"))
        payload = kwargs["json"]
        self.assertEqual(payload["title"], "周末去咖啡店")
        self.assertEqual(payload["owner_entity_id"],
                         "22222222-2222-2222-2222-222222222222")
        self.assertEqual(payload["why"], "想找个安静地方看书")
        self.assertEqual(payload["choice"]["epistemic_status"], "USER_STATED")
        self.assertEqual(payload["stages"][0]["stage"], "act")
        self.assertEqual(payload["source_pointers"][0]["source_id"], "x")
        self.assertEqual(payload["domain"], "daily_life")
        self.assertFalse(payload["model_synthesized"])

    def test_record_model_synthesized_flag(self):
        client, fake = client_for()
        asyncio.run(client.record("重构的经历", why="x", model_synthesized=True))
        self.assertTrue(fake.calls[0][2]["json"]["model_synthesized"])

    def test_record_dedup_key_passthrough(self):
        client, fake = client_for()
        asyncio.run(client.record("去咖啡店", why="想看书", dedup_key="turn:xyz"))
        payload = fake.calls[0][2]["json"]
        self.assertEqual(payload["dedup_key"], "turn:xyz")
        # 模块级入口同样透传
        client2, fake2 = client_for()
        EC.set_default_client(client2)
        try:
            asyncio.run(EC.record_experience("去咖啡店", why="想看书",
                                             dedup_key="turn:xyz2"))
            self.assertEqual(fake2.calls[0][2]["json"]["dedup_key"], "turn:xyz2")
        finally:
            EC.set_default_client(None)
        # 未提供时不带该键（平台按非幂等处理）
        client3, fake3 = client_for()
        asyncio.run(client3.record("去咖啡店", why="想看书"))
        self.assertNotIn("dedup_key", fake3.calls[0][2]["json"])

    def test_record_fail_open_on_connection_error(self):
        client, _ = client_for({("post", "*"): ConnectionError("refused")})
        self.assertIsNone(asyncio.run(client.record("t", why="w")))

    def test_record_fail_open_on_http_error(self):
        client, _ = client_for({("post", "*"): 500})
        self.assertIsNone(asyncio.run(client.record("t", why="w")))

    def test_record_fail_open_on_non_dict_response(self):
        client, _ = client_for({("post", "*"): FakeResponse(payload=None, content=b"[]")})
        # json() 抛 ValueError -> 也被 fail-open 吞掉
        self.assertIsNone(asyncio.run(client.record("t", why="w")))

    def test_record_empty_title_skips_http(self):
        client, fake = client_for()
        self.assertIsNone(asyncio.run(client.record("   ", why="w")))
        self.assertEqual(fake.calls, [])

    def test_record_disabled_returns_none(self):
        client = EC.EpisodicClient("", "", "")
        self.assertIsNone(asyncio.run(client.record("t", why="w")))


class RetrieveTests(unittest.TestCase):
    def test_retrieve_success_filters_non_dict_items(self):
        client, fake = client_for({
            ("get", "*"): {"items": [{"id": "1", "title": "a"}, "junk", None], "count": 2},
        })
        items = asyncio.run(client.retrieve("咖啡店", subject_id="subj-1", limit=5))
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["title"], "a")
        method, path, kwargs = fake.calls[0]
        self.assertEqual((method, path), ("get", "/v1/episodic/retrieve"))
        params = kwargs["params"]
        self.assertEqual(params["query"], "咖啡店")
        self.assertEqual(params["subject_id"], "subj-1")
        self.assertEqual(params["limit"], 5)

    def test_retrieve_limit_clamped(self):
        client, fake = client_for()
        asyncio.run(client.retrieve("q", limit=999))
        self.assertEqual(fake.calls[0][2]["params"]["limit"], 50)
        asyncio.run(client.retrieve("q", limit=0))
        self.assertEqual(fake.calls[1][2]["params"]["limit"], 1)

    def test_retrieve_fail_open_on_errors(self):
        for behavior in (TimeoutError("slow"), 503):
            client, _ = client_for({("get", "*"): behavior})
            self.assertEqual(asyncio.run(client.retrieve("q")), [])

    def test_retrieve_empty_query_skips_http(self):
        client, fake = client_for()
        self.assertEqual(asyncio.run(client.retrieve("  ")), [])
        self.assertEqual(fake.calls, [])

    def test_retrieve_disabled_returns_empty(self):
        client = EC.EpisodicClient("", "", "")
        self.assertEqual(asyncio.run(client.retrieve("q")), [])


class ModuleLevelFailOpenTests(unittest.TestCase):
    def test_module_helpers_never_raise(self):
        class BrokenClient:
            async def record(self, *a, **k):
                raise RuntimeError("boom")

            async def retrieve(self, *a, **k):
                raise RuntimeError("boom")

        original = EC._default_client
        EC._default_client = BrokenClient()
        try:
            self.assertIsNone(asyncio.run(EC.record_experience("t", why="w")))
            self.assertEqual(asyncio.run(EC.retrieve_episodes("q")), [])
        finally:
            EC._default_client = original

    def test_set_default_client_roundtrip(self):
        original = EC._default_client
        try:
            client, _ = client_for()
            EC.set_default_client(client)
            self.assertIs(EC.get_default_client(), client)
        finally:
            EC.set_default_client(original)


class TurnPipelineTests(unittest.TestCase):
    """【A】Agent4 轮次级事件管线接口（memory_ops.py 依赖的形态）。"""

    ENV_KEYS = (
        "AMO_DATA_API_URL",
        "AMO_DATA_API_TOKEN",
        "AMO_DATA_OWNER_ENTITY_ID",
        "AMO_EPISODIC_RECORD_ENABLED",
        "AMO_EPISODIC_TIMEOUT",
    )

    def _clean_env(self):
        saved = {k: os.environ.get(k) for k in self.ENV_KEYS}
        for k in self.ENV_KEYS:
            os.environ.pop(k, None)
        # 客户端还会从 amo_data.env 文件读白名单配置（生产存在
        # /AstrBot/data/amo_data.env）；测试须同时屏蔽，否则「未配置」
        # 假设不成立（Agent6 QA 修复：env 文件泄漏导致 fail-open 用例误报）。
        saved_files = getattr(EC, "_ENV_FILE_CANDIDATES", None)
        if saved_files is not None:
            EC._ENV_FILE_CANDIDATES = ()

        def _restore(s=saved, f=saved_files):
            for k, v in s.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            if f is not None:
                EC._ENV_FILE_CANDIDATES = f

        self.addCleanup(_restore)

    def test_build_episode_payload_shape_and_dedup(self):
        body = EC.build_episode_payload(
            user_message="帮我看看天气", bot_reply="今天晴",
            why="request", process="用户：帮我看看天气", uid="u1", umo="g1",
            scope="group", group_id="g1", owner_entity_id="  ",
        )
        self.assertEqual(body["event_type"], "ConversationTurn")
        self.assertTrue(body["dedup_key"].startswith("turn:"))
        self.assertIsNone(body["owner_entity_id"])  # 空白属主 -> None
        self.assertEqual(body["payload"]["user_message"], "帮我看看天气")
        self.assertEqual(body["payload"]["scope"], "group")

    def test_turn_dedup_key_deterministic(self):
        import types

        fixed_time = types.SimpleNamespace(
            time=lambda: 1700000000.0, strftime=lambda fmt: "2026-12-06T00:00:00+0000"
        )
        original = EC.time
        EC.time = fixed_time
        try:
            a = EC._turn_dedup_key("g1", "你好", "吃了没")
            b = EC._turn_dedup_key("g1", "你好", "吃了没")
            self.assertEqual(a, b)
            self.assertNotEqual(a, EC._turn_dedup_key("g2", "你好", "吃了没"))
        finally:
            EC.time = original

    def test_record_episode_fail_open_when_unconfigured(self):
        self._clean_env()
        result = asyncio.run(
            EC.record_episode(user_message="你好", bot_reply="吃了没")
        )
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "episodic_not_configured")

    def test_is_enabled_respects_explicit_disable(self):
        self._clean_env()
        os.environ["AMO_DATA_API_URL"] = "http://platform.test"
        os.environ["AMO_DATA_API_TOKEN"] = "tok"
        os.environ["AMO_EPISODIC_RECORD_ENABLED"] = "0"
        try:
            self.assertFalse(EC.is_enabled())
        finally:
            os.environ.pop("AMO_EPISODIC_RECORD_ENABLED", None)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()