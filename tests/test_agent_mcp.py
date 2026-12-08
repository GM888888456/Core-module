# -*- coding: utf-8 -*-
"""MCPClientManager 测试：stdio 安全基线（allowlist/denylist/元字符/docker 参数）、
mcp_server.json 配置解析、工具命名 mcp__<server>__<tool>（清洗+sha256）、
工具级 allow/deny 过滤、注册进 ToolRegistry、真实 stdio 子进程端到端、优雅关闭。

断言基于 src/nucleus/terminal/agent/mcp_client.py 真实 API。
"""
import asyncio
import json
import sys
from pathlib import Path

import pytest

from nucleus.terminal.agent.mcp_client import (
    MCP_STDIO_ALLOWLIST,
    MCP_STDIO_DENYLIST,
    MCPClientManager,
    MCPServerConfig,
    MCPServerError,
    mcp_tool_name,
    validate_stdio_command,
)
from nucleus.terminal.tool_registry import ToolRegistry

# ---------------------------------------------------------------------------
# 安全基线（照搬 AstrBot mcp_client.py 头部常量的行为验证）
# ---------------------------------------------------------------------------


class TestStdioSafetyBaseline:
    @pytest.mark.parametrize("cmd", ["python", "python3", "node", "npx", "uv", "uvx",
                                     "deno", "bun", "/usr/bin/python3", "C:\\tools\\node.exe"])
    def test_allowlisted_commands_pass(self, cmd):
        ok, reason = validate_stdio_command(cmd, ["-m", "x"])
        assert ok, reason

    @pytest.mark.parametrize("cmd", ["bash", "sh", "zsh", "curl", "wget", "ssh",
                                     "rm", "sudo", "chmod", "kill", "cmd.exe", "pwsh"])
    def test_denied_commands_rejected(self, cmd):
        ok, reason = validate_stdio_command(cmd)
        assert not ok and "denied" in reason

    def test_unlisted_command_rejected_by_allowlist(self):
        ok, reason = validate_stdio_command("ruby", "server.rb")
        assert not ok and "allowlist" in reason

    def test_empty_allowlist_disables_positive_gate(self):
        # 允许清单置空 = 只靠拒绝清单（可配置放宽的语义）
        ok, _ = validate_stdio_command("ruby", "s.rb", allowlist=frozenset())
        assert ok
        ok2, _ = validate_stdio_command("bash", allowlist=frozenset())
        assert not ok2   # 拒绝清单仍然生效

    @pytest.mark.parametrize("part", ["a;b", "a|b", "a&&b", "a`b", "a<b", "a\nb"])
    def test_shell_metacharacters_rejected(self, part):
        ok, reason = validate_stdio_command("python3", [part])
        assert not ok and "metacharacter" in reason

    def test_docker_denied_args(self):
        ok, reason = validate_stdio_command("docker", ["run", "--privileged", "img"])
        # docker 本身不在允许清单 → 先被 allowlist 拦（两道闸任一即拒）
        assert not ok
        ok2, reason2 = validate_stdio_command(
            "docker", ["run", "--privileged"], allowlist=frozenset({"docker"}))
        assert not ok2 and "docker" in reason2

    def test_allowlist_denylist_constants_match_astrbot(self):
        # 常量本体抽查（生产验证过的清单不被意外缩水）
        assert {"python", "python3", "node", "npx", "uv", "uvx", "deno", "bun"} <= MCP_STDIO_ALLOWLIST
        assert {"bash", "sh", "curl", "rm", "sudo", "chmod", "kill"} <= MCP_STDIO_DENYLIST


# ---------------------------------------------------------------------------
# 工具命名（mcp__<server>__<tool>，清洗 + sha256 防溢出）
# ---------------------------------------------------------------------------


class TestToolNaming:
    def test_basic_naming(self):
        assert mcp_tool_name("weather", "get_now") == "mcp__weather__get_now"

    def test_namespace_sanitized(self):
        name = mcp_tool_name("my-server.v2!", "tool_x")
        assert name == "mcp__my_server_v2__tool_x"

    def test_long_names_sha256_overflow_guard(self):
        long_server = "s" * 80
        name = mcp_tool_name(long_server, "t" * 40)
        assert len(name) <= 72          # 截断 + sha256 后缀有界
        assert name != "mcp__%s__%s" % (long_server, "t" * 40)
        # 同名输入稳定（可复现）
        assert name == mcp_tool_name(long_server, "t" * 40)

    def test_empty_server_falls_back(self):
        assert mcp_tool_name("", "t") == "mcp__server__t"


# ---------------------------------------------------------------------------
# 配置解析（mcp_server.json mcpServers 条目）
# ---------------------------------------------------------------------------


class TestServerConfig:
    def test_from_dict_stdio_entry(self):
        cfg = MCPServerConfig.from_dict("fs", {
            "command": "python3", "args": ["-m", "mcp_fs"],
            "env": {"K": "V"}, "disabled": False,
        })
        assert cfg.transport == "stdio" and cfg.enabled is True
        assert cfg.command == "python3" and cfg.args == ("-m", "mcp_fs")
        assert cfg.env == {"K": "V"}

    def test_disabled_flag_and_url_transport(self):
        cfg = MCPServerConfig.from_dict("remote", {"url": "http://x/sse", "disabled": True})
        assert cfg.enabled is False and cfg.transport == "sse" and cfg.url == "http://x/sse"

    def test_type_key_alias(self):
        cfg = MCPServerConfig.from_dict("t", {"type": "streamable_http", "url": "http://x"})
        assert cfg.transport == "streamable_http"

    def test_manager_load_config_counts_and_missing_file(self, tmp_path):
        reg = ToolRegistry()
        missing = MCPClientManager(tools=reg, config_path=tmp_path / "mcp_server.json")
        assert missing.load_config() == 0   # 文件缺失 = 0（不抛）

        path = tmp_path / "mcp_server.json"
        path.write_text(json.dumps({"mcpServers": {
            "a": {"command": "python3", "args": ["s.py"]},
            "b": {"command": "node", "args": ["s.js"], "disabled": True},
        }}), encoding="utf-8")
        mgr = MCPClientManager(tools=reg, config_path=path)
        assert mgr.load_config() == 2
        assert mgr.server_configs()["b"].enabled is False

    def test_invalid_json_raises(self, tmp_path):
        path = tmp_path / "bad.json"
        path.write_text("{not json", encoding="utf-8")
        mgr = MCPClientManager(tools=ToolRegistry(), config_path=path)
        with pytest.raises(ValueError):
            mgr.load_config()


# ---------------------------------------------------------------------------
# 工具级过滤 + 注册（用 client_factory 桩掉子进程，聚焦管理逻辑）
# ---------------------------------------------------------------------------


class _StubClient:
    """桩 MCP 客户端：返回脚本化 tools/list 与 tools/call 结果。"""

    def __init__(self, config, tools=None, call_results=None):
        self.config = config
        self._tools = tools or []
        self._call_results = call_results or {}
        self.connected = True
        self.closed = False

    async def connect(self, timeout_s=30.0):
        self.connected = True

    async def list_tools(self, timeout_s=30.0):
        return list(self._tools)

    async def call_tool(self, name, arguments=None, timeout_s=120.0):
        return self._call_results.get(name, (True, "stub:%s" % name))

    async def close(self):
        self.connected = False
        self.closed = True


def _stub_manager(tmp_path, servers, tools_by_server, *, allowlist=None, denylist=None,
                  **cfg_extra):
    reg = ToolRegistry()
    path = tmp_path / "mcp_server.json"
    path.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
    clients = {}

    def factory(config):
        client = _StubClient(config, tools=tools_by_server.get(config.name, []))
        clients[config.name] = client
        return client

    mgr = MCPClientManager(tools=reg, config_path=path, allowlist=allowlist,
                           denylist=denylist, client_factory=factory)
    mgr.load_config()
    return mgr, reg, clients


class TestToolRegistration:
    def test_tools_registered_with_mcp_tags_and_schema(self, tmp_path):
        mgr, reg, _ = _stub_manager(
            tmp_path,
            {"srv": {"command": "python3", "args": ["s.py"]}},
            {"srv": [
                {"name": "echo", "description": "回显",
                 "inputSchema": {"type": "object", "properties": {"t": {"type": "string"}}}},
                {"name": "add", "description": "加法"},
            ]},
        )

        async def scenario():
            summary = await mgr.init_all()
            return summary

        summary = asyncio.run(scenario())
        assert summary["srv"].startswith("ok")
        echo = reg.get("mcp__srv__echo")
        assert echo is not None
        assert "mcp" in echo.tags and "srv" in echo.tags
        assert echo.parameters_schema["properties"]["t"]["type"] == "string"
        assert echo.parameters_schema is not None   # inputSchema → parameters_schema
        assert reg.get("mcp__srv__add").parameters_schema is None  # 无 inputSchema → None
        assert [s.name for s in mgr.mcp_tool_specs()] == ["mcp__srv__echo", "mcp__srv__add"]

    def test_tool_level_allowlist_and_denylist(self, tmp_path):
        mgr, reg, _ = _stub_manager(
            tmp_path,
            {"srv": {"command": "python3", "args": ["s.py"],
                     "toolAllowlist": ["echo", "secret"], "toolDenylist": ["secret"]}},
            {"srv": [{"name": "echo"}, {"name": "secret"}, {"name": "other"}]},
        )
        summary = asyncio.run(mgr.init_all())
        assert summary["srv"] == "ok (1 tools)"   # allowlist 交集 denylist → 只剩 echo
        assert reg.get("mcp__srv__echo") is not None
        assert reg.get("mcp__srv__secret") is None
        assert reg.get("mcp__srv__other") is None

    def test_unsupported_transport_reported_not_spawned(self, tmp_path):
        mgr, reg, clients = _stub_manager(
            tmp_path, {"remote": {"url": "http://x/mcp"}}, {})
        summary = asyncio.run(mgr.init_all())
        assert summary["remote"].startswith("unsupported")
        assert clients == {}          # 未启动任何子进程（纯逻辑层纪律）
        assert reg.list(tag="mcp") == []

    def test_disabled_server_skipped(self, tmp_path):
        mgr, reg, clients = _stub_manager(
            tmp_path, {"off": {"command": "python3", "args": ["s.py"], "disabled": True}},
            {"off": [{"name": "t"}]})
        summary = asyncio.run(mgr.init_all())
        assert summary["off"] == "skipped: disabled"
        assert clients == {}

    def test_connect_failure_summarized_not_raised(self, tmp_path):
        mgr, reg, _ = _stub_manager(
            tmp_path, {"broken": {"command": "python3", "args": ["s.py"]}},
            {"broken": [{"name": "t"}]})

        def bad_factory(config):
            class BadClient(_StubClient):
                async def connect(self, timeout_s=30.0):
                    raise MCPServerError("stdio command rejected: boom")
            return BadClient(config)

        mgr._client_factory = bad_factory
        summary = asyncio.run(mgr.init_all())   # 失败不抛（MCPInitSummary 语义）
        assert summary["broken"].startswith("error:")
        assert mgr.statuses()["broken"].startswith("error:")

    def test_call_tool_routes_to_client(self, tmp_path):
        mgr, reg, clients = _stub_manager(
            tmp_path, {"srv": {"command": "python3", "args": ["s.py"]}},
            {"srv": [{"name": "echo"}]})

        async def scenario():
            await mgr.init_all()
            return await mgr.call_tool("srv", "echo", {"t": "hi"})

        text = asyncio.run(scenario())
        assert text == "stub:echo"

    def test_shutdown_unregisters_tools_and_closes_clients(self, tmp_path):
        mgr, reg, clients = _stub_manager(
            tmp_path, {"srv": {"command": "python3", "args": ["s.py"]}},
            {"srv": [{"name": "echo"}]})

        async def scenario():
            await mgr.init_all()
            assert reg.get("mcp__srv__echo") is not None
            await mgr.shutdown()
            return reg.get("mcp__srv__echo"), clients["srv"].closed

        spec_after, client_closed = asyncio.run(scenario())
        assert spec_after is None        # 工具注销（避免悬空 handler）
        assert client_closed is True     # 子进程优雅关闭


# ---------------------------------------------------------------------------
# 真实 stdio 子进程端到端（最小 MCP 服务器脚本；python3 在允许清单内）
# ---------------------------------------------------------------------------

_MCP_SERVER_SCRIPT = '''
import json, sys

def respond(obj):
    sys.stdout.write(json.dumps(obj) + "\\n")
    sys.stdout.flush()

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    try:
        msg = json.loads(line)
    except Exception:
        continue
    rid = msg.get("id")
    method = msg.get("method", "")
    if method == "initialize":
        respond({"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "test-mcp", "version": "0.1"}}})
    elif method == "notifications/initialized":
        pass
    elif method == "tools/list":
        respond({"jsonrpc": "2.0", "id": rid, "result": {"tools": [
            {"name": "echo", "description": "回显",
             "inputSchema": {"type": "object",
                             "properties": {"text": {"type": "string"}},
                             "required": ["text"]}},
            {"name": "boom", "description": "总是失败",
             "inputSchema": {"type": "object", "properties": {}}}]}})
    elif method == "tools/call":
        params = msg.get("params", {})
        name = params.get("name")
        args = params.get("arguments", {})
        if name == "echo":
            respond({"jsonrpc": "2.0", "id": rid, "result": {
                "content": [{"type": "text", "text": "echo:" + str(args.get("text", ""))}],
                "isError": False}})
        elif name == "boom":
            respond({"jsonrpc": "2.0", "id": rid, "result": {
                "content": [{"type": "text", "text": "boom failed"}], "isError": True}})
        else:
            respond({"jsonrpc": "2.0", "id": rid,
                     "error": {"code": -32601, "message": "unknown tool"}})
    elif rid is not None:
        respond({"jsonrpc": "2.0", "id": rid, "result": {}})
'''


class TestRealStdioE2E:
    """真子进程跑通 initialize → tools/list → tools/call 全链路。"""

    def test_full_stdio_lifecycle(self, tmp_path):
        script = tmp_path / "mini_mcp.py"
        script.write_text(_MCP_SERVER_SCRIPT, encoding="utf-8")
        reg = ToolRegistry()
        cfg_path = tmp_path / "mcp_server.json"
        cfg_path.write_text(json.dumps({"mcpServers": {
            "mini": {"command": "python3", "args": [str(script)]},
        }}), encoding="utf-8")
        mgr = MCPClientManager(tools=reg, config_path=cfg_path, init_timeout_s=20.0,
                               tool_timeout_s=15.0)
        assert mgr.load_config() == 1

        async def scenario():
            summary = await mgr.init_all(timeout_s=20.0)
            echo_spec = reg.get("mcp__mini__echo")
            assert echo_spec is not None
            # 经 ToolExecutor 真实执行（超时 + 错误分类同链）
            from nucleus.terminal.tool_registry import ToolExecutor
            executor = ToolExecutor(reg)
            result = await executor.execute("mcp__mini__echo", {}, text="你好")
            boom = await executor.execute("mcp__mini__boom", {})
            await mgr.shutdown()
            return summary, result, boom

        summary, result, boom = asyncio.run(scenario())
        assert summary["mini"].startswith("ok")
        assert "2 tools" in summary["mini"]
        assert result.ok and result.output == "echo:你好"
        assert not boom.ok and boom.error_kind != ""   # isError → 失败结果（分类落账）
        assert reg.get("mcp__mini__echo") is None      # shutdown 已注销