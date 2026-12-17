# -*- coding: utf-8 -*-
"""Regression tests for the Terminal -> Module-database memory gateway."""

from __future__ import annotations

import ast
import asyncio
import hashlib
import logging
import os
import re
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from amo_core.knowledge import data_platform


def _load_memory_ops_methods():
    source_path = Path(__file__).resolve().parents[1] / "amo_core" / "memory_ops.py"
    tree = ast.parse(source_path.read_text(encoding="utf-8"))
    original = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "MemoryOpsMixin"
    )
    wanted = {
        "_data_platform_write_memory",
        "_data_platform_autonomous_recall",
        "_map_platform_items",
    }
    methods = [
        node for node in original.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name in wanted
    ]
    class_node = ast.ClassDef(
        name="MemoryOpsMixin",
        bases=[],
        keywords=[],
        body=methods,
        decorator_list=[],
    )
    module = ast.fix_missing_locations(ast.Module(body=[class_node], type_ignores=[]))

    def _to_int(value, default=0):
        try:
            return int(value)
        except (TypeError, ValueError):
            return default

    def _to_float(value, default=0.0):
        try:
            return float(value)
        except (TypeError, ValueError):
            return default

    namespace = {
        "__name__": "amo_core.memory_ops_test",
        "__package__": "amo_core",
        "asyncio": asyncio,
        "hashlib": hashlib,
        "re": re,
        "logger": logging.getLogger("amo-memory-test"),
        "to_int": _to_int,
        "to_float": _to_float,
        "_AGENT4_LEGACY_FALLBACK": object(),
    }
    exec(compile(module, str(source_path), "exec"), namespace)
    return namespace["MemoryOpsMixin"]


MemoryOpsMixin = _load_memory_ops_methods()


def test_env_file_fills_missing_credentials_even_when_url_is_already_set(tmp_path, monkeypatch):
    env_file = tmp_path / "amo_data.env"
    env_file.write_text(
        "AMO_DATA_API_TOKEN=from-file-token\n"
        "AMO_DATA_OWNER_ENTITY_ID=11111111-1111-4111-8111-111111111111\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(data_platform, "_AMO_ENV_FILE", str(env_file))
    monkeypatch.setenv("AMO_DATA_API_URL", "https://memory.example.test")
    monkeypatch.delenv("AMO_DATA_API_TOKEN", raising=False)
    monkeypatch.delenv("AMO_DATA_OWNER_ENTITY_ID", raising=False)

    data_platform._load_env_file()

    assert os.environ["AMO_DATA_API_URL"] == "https://memory.example.test"
    assert os.environ["AMO_DATA_API_TOKEN"] == "from-file-token"
    assert os.environ["AMO_DATA_OWNER_ENTITY_ID"] == "11111111-1111-4111-8111-111111111111"


def test_from_env_prefers_terminal_specific_token_and_owner(monkeypatch):
    monkeypatch.setenv("AMO_DATA_API_URL", "https://memory.example.test")
    monkeypatch.setenv("AMO_DATA_API_TOKEN", "shared-token")
    monkeypatch.setenv("AMO_DATA_API_TOKEN_TERMINAL", "terminal-token")
    monkeypatch.setenv("AMO_DATA_OWNER_ENTITY_ID", "11111111-1111-4111-8111-111111111111")
    monkeypatch.setenv("AMO_DATA_OWNER_ENTITY_ID_TERMINAL", "22222222-2222-4222-8222-222222222222")
    gateway = data_platform.AmoDataGateway.from_env(timeout=1.5)
    assert gateway.token == "terminal-token"
    assert gateway.owner_entity_id == "22222222-2222-4222-8222-222222222222"
    assert gateway.timeout == 1.5


class _FakeClient:
    def __init__(self):
        self.calls = []

    async def _request(self, method, path, *, json):
        self.calls.append((method, path, json))
        return {"evidence": {"items": [{"body": "一条已锚定的长期记忆"}]}}


class _FakeGateway:
    def __init__(self, owner):
        self.owner_entity_id = owner
        self.client = _FakeClient()

    @asynccontextmanager
    async def _client(self):
        yield self.client

    @staticmethod
    def _resolve_group_entity_id(group_id):
        assert group_id == "group-42"
        return "33333333-3333-4333-8333-333333333333"


def test_private_autonomous_recall_sends_owner_entity_anchor():
    gateway = _FakeGateway("22222222-2222-4222-8222-222222222222")
    mixin = object.__new__(MemoryOpsMixin)

    result = asyncio.run(
        mixin._data_platform_autonomous_recall(
            gateway, "user-1", "问问以前的事情", "private", "", 6
        )
    )

    assert result == [{"body": "一条已锚定的长期记忆"}]
    method, path, payload = gateway.client.calls[0]
    assert method == "POST"
    assert path == "/v1/memory/retrieve"
    assert payload["owner_entity_id"] == gateway.owner_entity_id
    assert payload["scope_type"] == "PRIVATE"


def test_group_autonomous_recall_sends_registered_group_anchor():
    gateway = _FakeGateway("22222222-2222-4222-8222-222222222222")
    mixin = object.__new__(MemoryOpsMixin)

    result = asyncio.run(
        mixin._data_platform_autonomous_recall(
            gateway, "user-1", "群里以前说过什么", "group", "group-42", 6
        )
    )

    assert result == [{"body": "一条已锚定的长期记忆"}]
    payload = gateway.client.calls[0][2]
    assert payload["owner_entity_id"] == "33333333-3333-4333-8333-333333333333"
    assert payload["scope_type"] == "GROUP"


def test_terminal_memory_write_uses_external_gateway_and_stable_source_ref(monkeypatch):
    calls = []

    class FakeGateway:
        enabled = True

        async def create_memory(self, entry, *, scope_type, source_ref, scope_entity_id):
            calls.append((entry, scope_type, source_ref, scope_entity_id))
            return {"id": "memory-1"}

    fake = FakeGateway()
    monkeypatch.setattr(
        data_platform.AmoDataGateway,
        "from_env",
        classmethod(lambda cls, **kwargs: fake),
    )
    mixin = object.__new__(MemoryOpsMixin)
    content = "用户已经完成大学阶段学习，后续计划继续深造。"

    first = asyncio.run(
        mixin._data_platform_write_memory(
            "relationship-user",
            content,
            kind="education",
            tier=2,
            scope="private",
            metadata={"life_stage": "UNIVERSITY"},
        )
    )
    second = asyncio.run(
        mixin._data_platform_write_memory(
            "relationship-user",
            content,
            kind="education",
            tier=2,
            scope="private",
            metadata={"life_stage": "UNIVERSITY"},
        )
    )

    assert first is True and second is True
    assert len(calls) == 2
    entry, scope_type, source_ref, scope_entity_id = calls[0]
    assert scope_type == "private"
    assert scope_entity_id == "relationship-user"
    assert source_ref.startswith("terminal:memory:")
    assert calls[1][2] == source_ref
    assert entry["category"] == "life_history.education"
    assert entry["metadata"]["domain"] == "life_history.education"
    assert entry["metadata"]["life_track"] == "EDUCATION"
    assert entry["metadata"]["event_category"] == "EDUCATION_TRANSITION"



def test_terminal_preserves_quarantined_lifecycle_label_in_context():
    items = MemoryOpsMixin._map_platform_items(
        [{
            "body": "这条记忆存在争议，不能当成确定事实。",
            "title": "争议记忆",
            "verification": "DISPUTED",
            "epistemic_status": "DISPUTED",
            "lifecycle_state": "QUARANTINED",
            "confidence": 0.4,
            "source_uri": "memory://disputed/1",
        }],
        autonomous=True,
    )
    assert len(items) == 1
    assert items[0]["lifecycle_state"] == "QUARANTINED"
    assert items[0]["content"].startswith("【待核实/存在争议")
