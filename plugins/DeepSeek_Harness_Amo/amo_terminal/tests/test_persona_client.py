# -*- coding: utf-8 -*-
"""persona_client fail-open 单测（本地 HTTP server + 标准库，无外部依赖）。

宿主机与容器都能跑：
    cd /data/astrbot/plugins/DeepSeek_Harness_Amo_Terminal && python -m pytest tests/test_persona_client.py -q
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def load():
    path = os.path.join(ROOT, "amo_core", "persona_client.py")
    spec = importlib.util.spec_from_file_location("amo_persona_client", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


P = load()

HINT_BODY = {
    "subject_id": "沈心沫",
    "persisted": True,
    "persona": {"trait_count": 14},
    "emotion": {"emotion": "joy", "intensity": 0.7, "mood": "轻快"},
    "expression_hint": {
        "register": "自然、简洁、QQ私聊式普通话",
        "tone": "轻快上扬，可以自然打趣",
        "warmth": "高",
        "pacing": "自然节奏",
        "style": "natural",
        "notes": ["当前语气：轻快上扬，可以自然打趣"],
        "avoid_misread": [],
        "format_forbidden": [],
    },
}
EMOTION_BODY = {
    "subject_id": "沈心沫",
    "persisted": True,
    "emotion": {
        "emotion": "joy",
        "intensity": 0.7,
        "mood": "轻快",
        "source_event_ref": "memory_events:t1",
        "changed_because": "经历 memory_events:t1：被夸了",
        "behavior_effect": {"warmth": "高"},
    },
    "physical": {"fatigue": 0.0},
    "expression_style": {"style": "natural"},
    "recent_transitions": [],
}


class _Handler(BaseHTTPRequestHandler):
    status = 200
    body: dict = {}
    received: list = []

    def _respond(self) -> None:
        payload = json.dumps(self.body, ensure_ascii=False).encode("utf-8")
        self.send_response(self.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:
        _Handler.received.append(("GET", self.path, None))
        if self.path.startswith("/v1/persona/state"):
            self.body = HINT_BODY
        elif self.path.startswith("/v1/emotion/state"):
            self.body = EMOTION_BODY
        else:
            self.status = 404
            self.body = {"detail": "not_found"}
        self._respond()

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else None
        except ValueError:
            payload = None
        _Handler.received.append(("POST", self.path, payload))
        if self.path.startswith("/v1/emotion/apply-experience"):
            self.status = 200
            self.body = {
                "subject_id": "沈心沫",
                "applied": True,
                "result": {"to_emotion": "joy"},
                "emotion": {"emotion": "joy"},
            }
        elif self.path.startswith("/v1/persona/drift"):
            self.status = 200
            self.body = {"applied": True, "audit": {"change_kind": "GROWTH_VERSION"}}
        else:
            self.status = 404
            self.body = {"detail": "not_found"}
        self._respond()

    def log_message(self, *args) -> None:
        pass


class _ServerThread:
    def __init__(self) -> None:
        _Handler.status = 200
        _Handler.body = {}
        _Handler.received = []
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self) -> "_ServerThread":
        self.thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


class PersonaClientTest(unittest.IsolatedAsyncioTestCase):
    def _client(self, base_url: str) -> P.PersonaClient:
        return P.PersonaClient(base_url, "test-token", timeout=2.0, subject_id="沈心沫")

    async def test_success_returns_hint_and_emotion(self) -> None:
        with _ServerThread() as srv:
            client = self._client(f"http://127.0.0.1:{srv.port}")
            hint = await client.get_expression_hint()
            self.assertEqual(hint["tone"], "轻快上扬，可以自然打趣")
            self.assertEqual(hint["source"], "data_platform")
            emo = await client.get_emotion_state()
            self.assertEqual(emo["emotion"]["emotion"], "joy")
            self.assertEqual(emo["source"], "data_platform")
            full = await client.get_persona_state()
            self.assertEqual(full["persona"]["trait_count"], 14)

    async def test_apply_experience_sends_event_ref(self) -> None:
        with _ServerThread() as srv:
            client = self._client(f"http://127.0.0.1:{srv.port}")
            result = await client.apply_experience(
                "memory_events:t1", valence=0.8, arousal=0.7, description="被夸了"
            )
            self.assertTrue(result["applied"])
            posted = [
                p for m, path, p in _Handler.received
                if m == "POST" and "apply-experience" in path
            ]
            self.assertEqual(len(posted), 1)
            self.assertEqual(posted[0]["event_ref"], "memory_events:t1")
            self.assertEqual(posted[0]["valence"], 0.8)

    async def test_drift_sends_trigger_ref(self) -> None:
        with _ServerThread() as srv:
            client = self._client(f"http://127.0.0.1:{srv.port}")
            result = await client.drift_persona(
                "core_temperament",
                {"traits": ["更温柔一点"]},
                trigger_event_ref="memory_events:d1",
                reason="长期相处",
            )
            self.assertTrue(result["applied"])
            posted = [
                p for m, path, p in _Handler.received
                if m == "POST" and "persona/drift" in path
            ]
            self.assertEqual(len(posted), 1)
            self.assertEqual(posted[0]["trigger_event_ref"], "memory_events:d1")

    async def test_fail_open_on_unreachable_route(self) -> None:
        client = self._client("http://127.0.0.1:1")  # 必然拒绝连接
        hint = await client.get_expression_hint()
        self.assertEqual(hint["source"], "neutral_default")
        self.assertEqual(hint["tone"], P.NEUTRAL_EXPRESSION_HINT["tone"])
        emo = await client.get_emotion_state()
        self.assertEqual(emo["source"], "neutral_default")
        self.assertEqual(emo["emotion"]["emotion"], "calm")
        applied = await client.apply_experience("memory_events:x")
        self.assertFalse(applied["applied"])
        drifted = await client.drift_persona("k", {"v": 1}, trigger_event_ref="memory_events:d")
        self.assertFalse(drifted["applied"])

    async def test_fail_open_on_server_error(self) -> None:
        with _ServerThread() as srv:
            _Handler.status = 500
            client = self._client(f"http://127.0.0.1:{srv.port}")
            hint = await client.get_expression_hint()
            self.assertEqual(hint["source"], "neutral_default")
            emo = await client.get_emotion_state()
            self.assertEqual(emo["emotion"]["emotion"], "calm")

    async def test_not_configured_returns_neutral(self) -> None:
        client = P.PersonaClient("", "", subject_id="沈心沫")
        self.assertFalse(client.enabled)
        hint = await client.get_expression_hint()
        self.assertEqual(hint["source"], "neutral_default")
        self.assertEqual(hint["tone"], P.NEUTRAL_EXPRESSION_HINT["tone"])
        emo = await client.get_emotion_state()
        self.assertEqual(emo["emotion"], P.NEUTRAL_EMOTION)

    async def test_neutral_defaults_are_complete(self) -> None:
        for key in ("register", "tone", "warmth", "pacing", "style", "notes",
                    "avoid_misread", "format_forbidden"):
            self.assertIn(key, P.NEUTRAL_EXPRESSION_HINT)
        for key in ("emotion", "intensity", "mood", "source_event_ref",
                    "changed_because", "behavior_effect"):
            self.assertIn(key, P.NEUTRAL_EMOTION)
        self.assertEqual(P.NEUTRAL_EMOTION["emotion"], "calm")
        self.assertEqual(P.NEUTRAL_EMOTION["mood"], "平稳")


if __name__ == "__main__":
    unittest.main()