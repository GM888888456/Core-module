# -*- coding: utf-8 -*-
"""Regression tests for the Terminal -> Module-database memory gateway."""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from types import SimpleNamespace

from amo_core.knowledge import data_platform
from amo_core.memory_ops import MemoryOpsMixin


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
