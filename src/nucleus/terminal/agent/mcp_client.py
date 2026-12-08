# -*- coding: utf-8 -*-
"""MCPClientManager：MCP 外部工具接入（对齐 AstrBot func_tool_manager MCP 部分）。

对齐 AstrBot（core/agent/mcp_client.py + core/provider/func_tool_manager.py）：

- 配置形态 ``{"mcpServers": {...}}``（mcp_server.json，func_tool_manager.py:528）；
- **安全基线照搬**（mcp_client.py 头部常量，生产验证过）：stdio 命令允许清单 /
  拒绝清单 / shell 元字符正则拦截 / docker 参数黑名单；
- 工具命名 ``mcp__<server_namespace>__<tool>``（命名空间清洗 + sha256 防溢出，
  MCPTool :917）；
- 重连错误口径（session terminated / 断管 / 读超时 → 重连一次再试，
  call_tool_with_reconnect :433 同语义）。

NEXORA 化：

- stdio 传输用**最小 MCP 客户端**（newline-delimited JSON-RPC 2.0：
  initialize 握手 → tools/list → tools/call），纯 stdlib 无 mcp SDK 依赖；
- sse/streamable_http 传输首版**不支持**（显式报 unsupported，不静默）——
  纯逻辑层无网络硬依赖纪律；
- 子进程**仅在显式调用时启动**：load_config 不启动、connect_server 是显式
  入口、init_all 由宿主（AgentHub）显式决定后台化、工具调用触发惰性重连。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from ..tool_registry import ToolRegistry, ToolSpec

# ---------------------------------------------------------------------------
# 安全基线（照搬 AstrBot mcp_client.py 头部常量，生产验证过）
# ---------------------------------------------------------------------------

#: stdio 命令允许清单（AstrBot _DEFAULT_STDIO_COMMAND_ALLOWLIST 原值）
MCP_STDIO_ALLOWLIST = frozenset({
    "python", "python3", "py", "node", "npx", "npm", "pnpm", "yarn",
    "bun", "bunx", "deno", "uv", "uvx",
})

#: stdio 命令拒绝清单（AstrBot _DENIED_STDIO_COMMANDS 原值）
MCP_STDIO_DENYLIST = frozenset({
    "bash", "sh", "zsh", "fish", "cmd", "cmd.exe", "powershell",
    "powershell.exe", "pwsh", "pwsh.exe", "osascript", "open", "curl",
    "wget", "nc", "netcat", "telnet", "ssh", "scp", "rm", "mv", "cp", "dd",
    "mkfs", "sudo", "su", "chmod", "chown", "kill", "killall", "shutdown",
    "reboot", "poweroff", "halt",
})

#: shell 元字符拦截（AstrBot _SHELL_META_RE 原值）
SHELL_META_RE = re.compile(r"[\r\n\x00;&|<>`$]")

#: docker 参数黑名单（AstrBot _DENIED_DOCKER_ARGS 原值）
DENIED_DOCKER_ARGS = frozenset({
    "--privileged", "--pid=host", "--network=host", "--net=host", "--ipc=host",
})

#: 重连错误消息口径（AstrBot _MCP_RECONNECT_ERROR_MESSAGES + 断管/超时形态）
MCP_RECONNECT_ERROR_MESSAGES = ("session terminated", "session was terminated",
                                "closed stdout", "timeout", "timed out")

#: MCP 工具名长度上限（OpenAI function name 惯例；超限 sha256 缩写防溢出）
MCP_TOOL_NAME_LIMIT = 64

#: MCP 协议版本（initialize 握手）
MCP_PROTOCOL_VERSION = "2024-11-05"


def validate_stdio_command(command: str, args: Sequence[str] = (), *,
                           allowlist: frozenset = MCP_STDIO_ALLOWLIST,
                           denylist: frozenset = MCP_STDIO_DENYLIST) -> Tuple[bool, str]:
    """stdio 命令安全校验（返回 (通过?, 原因)）。

    三道闸（AstrBot 同序）：shell 元字符拦截 → 拒绝清单 → 允许清单；
    docker 参数黑名单附加校验。命令名取 basename（Windows 路径反斜杠归一）。
    """
    cmd = str(command or "").strip()
    if not cmd:
        return False, "empty command"
    norm = cmd.replace("\\", "/")
    base = norm.rsplit("/", 1)[-1]
    stem = base[:-4] if base.lower().endswith(".exe") else base
    # 1) shell 元字符：命令与参数里出现即拒（不经 shell 展开也防注入形态）
    for part in (cmd,) + tuple(str(a) for a in args or ()):
        if SHELL_META_RE.search(part):
            return False, "shell metacharacter in command/args"
    # 2) 拒绝清单
    if base in denylist or stem in denylist:
        return False, "command denied: %s" % base
    # 3) 允许清单（非空才强制；空 = 只靠拒绝清单）
    if allowlist and base not in allowlist and stem not in allowlist:
        return False, "command not in allowlist: %s" % base
    # 4) docker 参数黑名单
    if stem == "docker":
        for a in tuple(str(x) for x in args or ()):
            if a in DENIED_DOCKER_ARGS:
                return False, "denied docker arg: %s" % a
    return True, "ok"


def mcp_tool_name(server: str, tool: str) -> str:
    """``mcp__<server_namespace>__<tool>`` 命名（AstrBot MCPTool 同构）。

    命名空间清洗（非 [0-9A-Za-z_] → _）；超 64 字符时 sha256 缩写防溢出
    （AstrBot「命名空间清洗 + sha256 防溢出」同语义）。
    """
    ns = re.sub(r"[^0-9A-Za-z_]+", "_", str(server or "")).strip("_") or "server"
    full = "mcp__%s__%s" % (ns, tool)
    if len(full) <= MCP_TOOL_NAME_LIMIT:
        return full
    digest = hashlib.sha256(full.encode("utf-8")).hexdigest()[:8]
    return "mcp__%s__%s__%s" % (ns[:24], str(tool)[:24], digest)


class MCPServerError(RuntimeError):
    """MCP 客户端/服务器错误（消息口径参与重连判定）。"""


# ---------------------------------------------------------------------------
# 服务器配置（mcp_server.json mcpServers 条目）
# ---------------------------------------------------------------------------


@dataclass
class MCPServerConfig:
    """对齐 AstrBot mcp_server.json 的 mcpServers 条目。"""

    name: str
    transport: str = "stdio"          # stdio / sse / streamable_http
    command: str = ""
    args: tuple = ()
    url: str = ""
    env: Dict[str, str] = field(default_factory=dict)
    enabled: bool = True
    tool_allowlist: Optional[tuple] = None   # None = 不启用工具级白名单
    tool_denylist: tuple = ()                # 工具级黑名单（与白名单叠加）

    @classmethod
    def from_dict(cls, name: str, d: Mapping[str, Any]) -> "MCPServerConfig":
        """mcpServers 条目解析（transport 兼容 type/transport 两键；
        disabled → enabled 取反，对齐 MCP 配置惯例）。"""
        data = dict(d or {})
        transport = str(data.get("transport") or data.get("type") or "").strip()
        url = str(data.get("url") or "")
        if not transport:
            transport = "stdio" if data.get("command") else ("sse" if url else "stdio")
        return cls(
            name=str(name),
            transport=transport,
            command=str(data.get("command") or ""),
            args=tuple(str(a) for a in (data.get("args") or [])),
            url=url,
            env={str(k): str(v) for k, v in (data.get("env") or {}).items()},
            enabled=not bool(data.get("disabled", False)),
            tool_allowlist=tuple(str(t) for t in data["toolAllowlist"])
            if data.get("toolAllowlist") is not None else None,
            tool_denylist=tuple(str(t) for t in (data.get("toolDenylist") or [])),
        )

    def to_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"transport": self.transport, "enabled": self.enabled}
        if self.command:
            out["command"] = self.command
            out["args"] = list(self.args)
        if self.url:
            out["url"] = self.url
        if self.env:
            out["env"] = dict(self.env)
        if self.tool_allowlist is not None:
            out["toolAllowlist"] = list(self.tool_allowlist)
        if self.tool_denylist:
            out["toolDenylist"] = list(self.tool_denylist)
        return out


# ---------------------------------------------------------------------------
# 最小 stdio MCP 客户端（newline-delimited JSON-RPC 2.0）
# ---------------------------------------------------------------------------


class StdioMCPClient:
    """stdio 传输的最小 MCP 客户端：initialize 握手 → tools/list → tools/call。

    纯 stdlib（asyncio.create_subprocess_exec + stdin/stdout 行协议），
    不依赖 mcp SDK；服务器 stdout 的日志噪音行按「非本请求响应」跳过。
    """

    def __init__(self, config: MCPServerConfig, *, allowlist: frozenset = MCP_STDIO_ALLOWLIST,
                 denylist: frozenset = MCP_STDIO_DENYLIST) -> None:
        self.config = config
        self._allowlist = allowlist
        self._denylist = denylist
        self._proc: Optional[asyncio.subprocess.Process] = None
        self._next_id = 1
        self._initialized = False

    @property
    def connected(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    async def connect(self, timeout_s: float = 30.0) -> None:
        """启动子进程并跑 MCP initialize 握手（**显式调用才启动**）。"""
        ok, reason = validate_stdio_command(self.config.command, self.config.args,
                                            allowlist=self._allowlist, denylist=self._denylist)
        if not ok:
            raise MCPServerError("stdio command rejected: %s (%s)" % (self.config.command, reason))
        if self.connected:
            return
        env = dict(os.environ)
        env.update(self.config.env)
        try:
            self._proc = await asyncio.create_subprocess_exec(
                self.config.command, *self.config.args,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                env=env,
            )
        except (OSError, ValueError) as exc:
            raise MCPServerError("cannot spawn MCP server: %s" % exc) from exc
        try:
            await self._request("initialize", {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "nexora", "version": "1.0"},
            }, timeout_s)
            self._write({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
            self._initialized = True
        except Exception:
            await self.close()
            raise

    async def list_tools(self, timeout_s: float = 30.0) -> List[Dict[str, Any]]:
        result = await self._request("tools/list", {}, timeout_s)
        tools = result.get("tools") if isinstance(result, Mapping) else None
        return [t for t in (tools or []) if isinstance(t, Mapping)]

    async def call_tool(self, name: str, arguments: Optional[Mapping[str, Any]] = None,
                        timeout_s: float = 120.0) -> Tuple[bool, str]:
        """调用工具 → (ok, 文本结果)。isError → ok=False（消息即错误文本）。"""
        result = await self._request("tools/call", {
            "name": str(name), "arguments": dict(arguments or {}),
        }, timeout_s)
        if not isinstance(result, Mapping):
            return True, str(result)
        is_error = bool(result.get("isError"))
        texts: List[str] = []
        for part in result.get("content") or []:
            if isinstance(part, Mapping) and part.get("type") == "text":
                texts.append(str(part.get("text") or ""))
        return (not is_error), ("\n".join(texts) or json.dumps(result, ensure_ascii=False)[:2000])

    async def close(self) -> None:
        """优雅关闭：terminate → 限时 wait → kill 兜底。"""
        proc, self._proc = self._proc, None
        self._initialized = False
        if proc is None:
            return
        try:
            if proc.returncode is None:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=2.0)
                except asyncio.TimeoutError:
                    proc.kill()
                    await asyncio.wait_for(proc.wait(), timeout=2.0)
        except (ProcessLookupError, OSError):
            pass

    # -- 行协议 ------------------------------------------------------------------

    def _write(self, payload: Dict[str, Any]) -> None:
        if self._proc is None or self._proc.stdin is None:
            raise MCPServerError("server not connected")
        self._proc.stdin.write((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))

    async def _request(self, method: str, params: Mapping[str, Any],
                       timeout_s: float) -> Any:
        if self._proc is None or self._proc.stdout is None:
            raise MCPServerError("server not connected (method=%s)" % method)
        rid = self._next_id
        self._next_id += 1
        self._write({"jsonrpc": "2.0", "id": rid, "method": method, "params": dict(params)})
        try:
            await self._proc.stdin.drain()
        except (ConnectionError, BrokenPipeError) as exc:
            raise MCPServerError("server stdin broken: %s" % exc) from exc
        deadline = time.monotonic() + float(timeout_s)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise MCPServerError("timeout waiting for %s response" % method)
            try:
                line = await asyncio.wait_for(self._proc.stdout.readline(), timeout=remaining)
            except asyncio.TimeoutError:
                raise MCPServerError("timeout waiting for %s response" % method)
            if not line:
                raise MCPServerError("server closed stdout (method=%s)" % method)
            try:
                msg = json.loads(line.decode("utf-8", errors="replace"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue  # stdout 日志噪音：跳过（合规服务器不该有，容错）
            if not isinstance(msg, Mapping) or msg.get("id") != rid:
                continue  # 通知/他人响应：跳过
            if "error" in msg:
                err = msg.get("error") if isinstance(msg.get("error"), Mapping) else {}
                raise MCPServerError("MCP error %s: %s" % (err.get("code"), err.get("message")))
            return msg.get("result")


def _is_reconnect_error(exc: BaseException) -> bool:
    """断连/超时类错误 → 值得重连一次（AstrBot _is_mcp_reconnect_error 首版子集）。"""
    if isinstance(exc, (asyncio.TimeoutError, ConnectionError, BrokenPipeError)):
        return True
    text = str(exc).lower()
    return any(m in text for m in MCP_RECONNECT_ERROR_MESSAGES)


# ---------------------------------------------------------------------------
# MCPClientManager
# ---------------------------------------------------------------------------


class MCPClientManager:
    """MCP 接入管理：配置加载、显式初始化、工具统一注册进 ToolRegistry
    （tags=("mcp", server_name)）、断连重连、优雅关闭。

    纪律：``load_config`` 只读文件不启动子进程；``connect_server``/``init_all``
    是显式启动入口（init_all 失败不抛、汇总返回——AstrBot MCPInitSummary
    语义）；工具调用触发惰性重连（显式调用点）。
    """

    def __init__(
        self,
        *,
        tools: ToolRegistry,
        config_path: Path,
        allowlist: frozenset = MCP_STDIO_ALLOWLIST,
        denylist: frozenset = MCP_STDIO_DENYLIST,
        client_factory: Optional[Any] = None,
        init_timeout_s: float = 180.0,
        tool_timeout_s: float = 120.0,
    ) -> None:
        self.tools = tools
        self.config_path = Path(config_path)
        self.allowlist = allowlist
        self.denylist = denylist
        self._client_factory = client_factory or (lambda cfg: StdioMCPClient(cfg))
        self.init_timeout_s = float(init_timeout_s)
        self.tool_timeout_s = float(tool_timeout_s)
        self._configs: Dict[str, MCPServerConfig] = {}
        self._clients: Dict[str, StdioMCPClient] = {}
        self._statuses: Dict[str, str] = {}
        self._registered: Dict[str, List[str]] = {}   # server → 已注册工具名

    # -- 配置 ------------------------------------------------------------------

    def load_config(self) -> int:
        """加载 ``{"mcpServers": {...}}`` 配置，返回 server 数（文件缺失 = 0）。"""
        if not self.config_path.exists():
            self._configs = {}
            return 0
        try:
            data = json.loads(self.config_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            raise ValueError("invalid MCP config file %s: %s" % (self.config_path, exc)) from exc
        servers = data.get("mcpServers") if isinstance(data, Mapping) else None
        if not isinstance(servers, Mapping):
            servers = {}
        self._configs = {str(name): MCPServerConfig.from_dict(str(name), entry)
                         for name, entry in servers.items()}
        return len(self._configs)

    def server_configs(self) -> Dict[str, MCPServerConfig]:
        return dict(self._configs)

    def statuses(self) -> Dict[str, str]:
        return dict(self._statuses)

    def mcp_tool_specs(self) -> List[ToolSpec]:
        """已注册的 MCP 工具 ToolSpec（按注册顺序）。"""
        out: List[ToolSpec] = []
        for names in self._registered.values():
            for n in names:
                spec = self.tools.get(n)
                if spec is not None:
                    out.append(spec)
        return out

    # -- 连接与初始化 ----------------------------------------------------------------

    async def connect_server(self, name: str, timeout_s: Optional[float] = None) -> str:
        """显式连接单个 server：stdio 校验 → 握手 → tools/list → 注册工具。

        返回状态字符串（"ok" / "error: ..." / "unsupported: ..."）；
        失败不抛（汇总语义），但校验拒绝与协议错误落 statuses。
        """
        config = self._configs.get(str(name))
        if config is None:
            status = "error: unknown server %s" % name
            self._statuses[str(name)] = status
            return status
        if not config.enabled:
            status = "skipped: disabled"
            self._statuses[str(name)] = status
            return status
        if config.transport != "stdio":
            # 首版只支持 stdio（纯逻辑层无网络硬依赖；sse/http 显式报不支持）
            status = "unsupported: transport %s (首版仅 stdio)" % config.transport
            self._statuses[str(name)] = status
            return status
        timeout = float(timeout_s or self.init_timeout_s)
        try:
            client = self._client_factory(config)
            await client.connect(timeout_s=timeout)
            raw_tools = await client.list_tools(timeout_s=min(timeout, 60.0))
            self._clients[str(name)] = client
            registered = self._register_tools(str(name), config, raw_tools)
            status = "ok (%d tools)" % len(registered)
            self._statuses[str(name)] = status
            return status
        except Exception as exc:  # noqa: BLE001 - 汇总语义：单服失败不阻断其余
            await self._close_client(str(name))
            status = "error: %s: %s" % (type(exc).__name__, exc)
            self._statuses[str(name)] = status
            return status

    def _register_tools(self, server: str, config: MCPServerConfig,
                        raw_tools: List[Mapping[str, Any]]) -> List[str]:
        """tools/list → ToolSpec 注册进 ToolRegistry（工具级 allow/deny 过滤）。"""
        registered: List[str] = []
        allow = config.tool_allowlist
        deny = set(config.tool_denylist)
        for raw in raw_tools:
            tool_name = str(raw.get("name") or "")
            if not tool_name or tool_name in deny:
                continue
            if allow is not None and tool_name not in allow:
                continue
            full_name = mcp_tool_name(server, tool_name)
            input_schema = raw.get("inputSchema")
            spec = ToolSpec(
                name=full_name,
                description=str(raw.get("description") or ""),
                parameters_schema=dict(input_schema) if isinstance(input_schema, Mapping) else None,
                handler=self._make_handler(server, tool_name),
                timeout_s=self.tool_timeout_s,
                tags=("mcp", str(server)),
                async_mode=True,
            )
            self.tools.register(spec)
            registered.append(full_name)
        # 刷新本服注册记录（重连覆盖旧名）
        self._registered[str(server)] = registered
        return registered

    def _make_handler(self, server: str, tool_name: str):
        """工具 handler：惰性连接 + 重连一次（call_tool_with_reconnect 同语义）。"""

        async def handler(event_view: Optional[Mapping[str, Any]] = None, **args: Any) -> str:
            return await self.call_tool(server, tool_name, args)

        return handler

    async def init_all(self, timeout_s: Optional[float] = None) -> Dict[str, str]:
        """初始化全部启用 server（显式调用；失败不阻断——MCPInitSummary 语义）。"""
        summary: Dict[str, str] = {}
        for name, config in self._configs.items():
            summary[name] = await self.connect_server(name, timeout_s=timeout_s)
        return summary

    # -- 调用与重连 ------------------------------------------------------------------

    async def call_tool(self, server: str, tool: str,
                        arguments: Optional[Mapping[str, Any]] = None) -> str:
        """调用 MCP 工具（惰性连接；断连/超时类错误重连一次再试）。"""
        server = str(server)
        client = self._clients.get(server)
        if client is None or not client.connected:
            status = await self.connect_server(server)
            if not status.startswith("ok"):
                raise MCPServerError("mcp server %s unavailable: %s" % (server, status))
            client = self._clients.get(server)
        if client is None:  # pragma: no cover - 防御位
            raise MCPServerError("mcp server %s unavailable after connect" % server)
        try:
            ok, text = await client.call_tool(tool, arguments, timeout_s=self.tool_timeout_s)
            if not ok:
                raise MCPServerError(text[:300] or "mcp tool error")
            return text
        except Exception as exc:  # noqa: BLE001
            if _is_reconnect_error(exc):
                await self._close_client(server)
                status = await self.connect_server(server)
                if not status.startswith("ok"):
                    raise MCPServerError(
                        "mcp server %s reconnect failed: %s" % (server, status)) from exc
                client = self._clients.get(server)
                if client is None:  # pragma: no cover
                    raise MCPServerError("mcp server %s reconnect produced no client" % server)
                ok, text = await client.call_tool(tool, arguments, timeout_s=self.tool_timeout_s)
                if not ok:
                    raise MCPServerError(text[:300] or "mcp tool error") from exc
                return text
            raise

    async def _close_client(self, server: str) -> None:
        client = self._clients.pop(str(server), None)
        if client is not None:
            try:
                await client.close()
            except Exception:  # noqa: BLE001
                pass

    # -- 关闭 ------------------------------------------------------------------------

    async def shutdown(self) -> None:
        """优雅关闭：注销 MCP 工具（避免悬空 handler）+ 关闭全部子进程。"""
        for server, names in self._registered.items():
            for n in names:
                spec = self.tools.get(n)
                if spec is not None and "mcp" in spec.tags:
                    self.tools.unregister(n)
        self._registered.clear()
        for server in list(self._clients):
            await self._close_client(server)
        self._statuses.clear()


__all__ = [
    "MCP_STDIO_ALLOWLIST", "MCP_STDIO_DENYLIST", "SHELL_META_RE",
    "DENIED_DOCKER_ARGS", "MCP_RECONNECT_ERROR_MESSAGES", "MCP_TOOL_NAME_LIMIT",
    "MCP_PROTOCOL_VERSION", "validate_stdio_command", "mcp_tool_name",
    "MCPServerError", "MCPServerConfig", "StdioMCPClient", "MCPClientManager",
]