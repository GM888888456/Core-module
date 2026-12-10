# -*- coding: utf-8 -*-
"""Plugin System 插件系统（方案 4.7）：清单发现、生命周期、隔离、权限、审计。

能力对照（方案 4.7）：
- 清单发现与版本检查                       → discover + PluginManifest + API 版本兼容检查
- 安装、启用、停用、卸载                    → install/enable/disable/uninstall 状态机
- 生命周期回调                             → initialize/start/stop/cleanup（duck-typed，AstrBot 风格可映射）
- 命令、工具、事件和 Provider 扩展          → PluginContext.commands/tools/events/providers
- 配置管理                                 → plugin_settings 表持久化 + get/set
- 权限申请和调用审计                        → 声明式权限 + audit_records 全量审计
- 插件崩溃隔离与超时                        → 异常捕获 + 线程/协程超时 + 连续崩溃自动停用
- API 版本兼容检查                         → min_api_version / api_version 对比
- 插件签名或来源校验机制                    → checksum(sha256) + 可注入签名验证器 + origin 记录
- 插件依赖关系检查                          → 版本区间（>=x,<y,==x）解析与满足检查

跨平台可移植能力子集 = PluginContext（方案 4.7 末段）：需要系统原生能力的插件
通过平台扩展接口（PlatformAdapter 注入）实现，不假设桌面插件可直接在 iOS 运行。

AstrBot 兼容（方案 5.2-4，研究对象不是运行依赖）：
- 发现：识别 AstrBot 目录结构（metadata.yaml + main.py/任意 .py 入口）；
- 加载：``AstrBotShim`` 向 sys.modules 注入 astrbot.api.* 桩模块，
  AstrBot 插件源码**一行不改**即可 import 其装饰器/基类；
- 生命周期：duck-typed 映射 initialize/cleanup/handle_event/命令注册。
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import hashlib
import importlib.util
import inspect
import json
import re
import sys
import time
import types
import uuid
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Mapping, Optional, Tuple

from .errors import NotFoundError, PluginError, ValidationError
from .observability import StructuredLogger
from .storage import StorageEngine

API_VERSION = "1.0"

#: 插件权限声明（方案 4.7：权限申请和调用审计）
KNOWN_PERMISSIONS = frozenset({
    "network.outbound", "network.listen", "fs.read", "fs.write", "storage.read",
    "storage.write", "events.subscribe", "events.publish", "providers.register",
    "commands.register", "tools.register", "settings.read", "settings.write",
})


class PluginState(str, Enum):
    DISCOVERED = "discovered"
    INSTALLED = "installed"
    ENABLED = "enabled"
    DISABLED = "disabled"
    FAILED = "failed"
    UNINSTALLED = "uninstalled"


# ---------------------------------------------------------------------------
# 清单（manifest.json 或 AstrBot metadata.yaml）
# ---------------------------------------------------------------------------


def _parse_simple_yaml(text: str) -> Dict[str, Any]:
    """metadata.yaml 最小解析（键值/嵌套字典/简单列表），不依赖第三方 YAML 库。"""
    root: Dict[str, Any] = {}
    stack: List[Tuple[int, Dict[str, Any]]] = [(-1, root)]
    current_list_key: Optional[str] = None
    for raw_line in text.splitlines():
        if not raw_line.strip() or raw_line.strip().startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        line = raw_line.strip()
        while stack and indent <= stack[-1][0]:
            stack.pop()
        parent = stack[-1][1] if stack else root
        if line.startswith("- "):
            item = line[2:].strip().strip("'\"")
            if isinstance(parent, list):
                parent.append(item)
            elif current_list_key is not None:
                parent.setdefault(current_list_key, []).append(item)
            continue
        if ":" in line:
            key, _, value = line.partition(":")
            key = key.strip().strip("'\"")
            value = value.strip()
            if value == "":
                child: Dict[str, Any] = {}
                parent[key] = child
                stack.append((indent, child))
                current_list_key = key
            else:
                parent[key] = value.strip("'\"")
                current_list_key = None
    return root


@dataclass
class PluginManifest:
    plugin_id: str
    name: str = ""
    version: str = "0.0.0"
    api_version: str = API_VERSION
    min_api_version: str = "1.0"
    author: str = ""
    description: str = ""
    entry: str = ""            # 入口 .py 相对路径或模块名
    permissions: List[str] = field(default_factory=list)
    dependencies: Dict[str, str] = field(default_factory=dict)  # plugin_id → 版本区间
    checksum: str = ""         # 入口文件 sha256（来源校验）
    signature: str = ""        # 可选签名（可注入验证器）
    origin: str = "local"      # local / bundled / remote / astrbot
    source_path: str = ""
    raw: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: Dict[str, Any], *, source_path: str = "", origin: str = "local") -> "PluginManifest":
        return cls(
            plugin_id=str(d.get("id") or d.get("plugin_id") or Path(source_path).parent.name or "unknown"),
            name=str(d.get("name", "")),
            version=str(d.get("version", "0.0.0")),
            api_version=str(d.get("api_version", API_VERSION)),
            min_api_version=str(d.get("min_api_version", d.get("api_version", "1.0"))),
            author=str(d.get("author", "")),
            description=str(d.get("description", d.get("desc", ""))),
            entry=str(d.get("entry", d.get("main", "") or "")),
            permissions=[str(p) for p in (d.get("permissions") or [])],
            dependencies=dict(d.get("dependencies") or {}),
            checksum=str(d.get("checksum", "")),
            signature=str(d.get("signature", "")),
            origin=origin,
            source_path=source_path,
            raw=d,
        )

    @classmethod
    def discover(cls, path: Path) -> Optional["PluginManifest"]:
        """清单发现：manifest.json（NEXORA 原生）或 metadata.yaml（AstrBot）。"""
        path = Path(path)
        manifest_json = path / "manifest.json"
        if manifest_json.exists():
            try:
                data = json.loads(manifest_json.read_text(encoding="utf-8"))
                m = cls.from_dict(data, source_path=str(path), origin=data.get("origin", "local"))
                # plugin_id 兜底修复（2026-12-08，agent018 L0 桥）：无显式 id 时
                # from_dict 兜底取 source_path 父目录名（目录发现下会得 "plugins"
                # 之类的公共父名致全量插件同 ID 冲突）——目录发现应取插件目录自身名。
                if not (data.get("id") or data.get("plugin_id")):
                    m.plugin_id = path.name
                if not m.entry:
                    m.entry = _guess_entry(path)
                return m
            except (json.JSONDecodeError, OSError):
                return None
        metadata_yaml = path / "metadata.yaml"
        if metadata_yaml.exists():
            try:
                data = _parse_simple_yaml(metadata_yaml.read_text(encoding="utf-8"))
                m = cls.from_dict(data, source_path=str(path), origin="astrbot")
                # 同上兜底修复：metadata.yaml 通常只有 name 无 id（生产 huanfang-core
                # 即此形态）——plugin_id 取插件目录自身名。
                if not (data.get("id") or data.get("plugin_id")):
                    m.plugin_id = path.name
                m.entry = m.entry or _guess_entry(path)
                return m
            except OSError:
                return None
        # 单文件插件：xxx_plugin.py / plugin.py
        for candidate in ("plugin.py", "main.py"):
            f = path / candidate
            if f.exists() and path.is_file() is False:
                return cls(plugin_id=path.stem, name=path.stem, entry=str(f),
                           origin="local", source_path=str(path))
        return None


def _resolve_entry_path(m: "PluginManifest") -> Optional[Path]:
    """entry 路径解析（修复 2026-12-08，Agent008 实测复现）。

    绝对路径直接用；相对路径优先按 ``manifest.source_path``（插件安装目录）
    解析——修复 manifest 显式写 ``"entry": "main.py"`` 时按 CWD 解析找不到
    文件、回退 import_module 又因带 .py 后缀而失败的缺陷。source_path 下
    仍不存在时回退 CWD 相对（保持旧行为；不存在时 _import_entry 走模块名
    import_module 路径）。entry 为空返回 None。
    """
    if not m.entry:
        return None
    p = Path(m.entry)
    if p.is_absolute():
        return p
    if m.source_path:
        candidate = Path(m.source_path) / m.entry
        if candidate.exists():
            return candidate
    return p


def _guess_entry(path: Path) -> str:
    path = Path(path)
    if path.is_file():
        return str(path)
    for candidate in ("main.py", "plugin.py", "index.py"):
        f = path / candidate
        if f.exists():
            return str(f)
    pys = sorted(path.glob("*.py"))
    return str(pys[0]) if pys else ""


# ---------------------------------------------------------------------------
# 版本与依赖检查
# ---------------------------------------------------------------------------


def _version_tuple(v: str) -> Tuple[int, ...]:
    parts = []
    for chunk in re.split(r"[.\-+]", str(v).strip()):
        m = re.match(r"^(\d+)", chunk)
        parts.append(int(m.group(1)) if m else 0)
    return tuple(parts) or (0,)


def api_compatible(manifest: PluginManifest, host_api: str = API_VERSION) -> Tuple[bool, str]:
    """API 版本兼容检查：主版本必须一致，且宿主 ≥ 插件要求的最低版本。"""
    host_t, req_t, man_t = _version_tuple(host_api), _version_tuple(manifest.min_api_version), _version_tuple(manifest.api_version)
    if host_t[0] != man_t[0]:
        return False, f"api major mismatch: plugin {man_t} vs host {host_t}"
    if host_t < req_t:
        return False, f"host api {host_api} < plugin min_api_version {manifest.min_api_version}"
    return True, "ok"


def dependency_satisfied(dep_version: str, available: Dict[str, str]) -> Tuple[bool, str]:
    """简单版本区间检查：支持 >=x, <=x, ==x, >x, <x 组合（逗号分隔）。

    ``available`` 为 {plugin_id: version}；调用方负责把区间对应到具体依赖。
    """
    for clause in str(dep_version).split(","):
        clause = clause.strip()
        if not clause:
            continue
        m = re.match(r"^(>=|<=|==|>|<)?\s*(.+)$", clause)
        if not m:
            return False, f"bad clause: {clause}"
        op, ver = m.group(1) or "==", _version_tuple(m.group(2))
        matched = None
        for pv in available.values():
            matched = _version_tuple(pv)
            break
        if matched is None:
            return False, f"dependency not found (expected {dep_version!r})"
        checks = {
            ">=": matched >= ver,
            "<=": matched <= ver,
            "==": matched == ver,
            ">": matched > ver,
            "<": matched < ver,
        }
        if not checks[op]:
            return False, f"version {matched} fails {op} {ver}"
    return True, "ok"


# ---------------------------------------------------------------------------
# AstrBot 兼容桩（方案 5.2：Plugin 兼容；插件源码不改一行）
# ---------------------------------------------------------------------------


class PluginEventView:
    """事件视图：统一事件（4.5）+ AstrBot Event 常用属性形状（方案 5.2 L2 兼容子集）。

    插件 handle_event 收到的是这个视图：既有 NEXORA 统一事件字段（event_type/
    payload/correlation_id），也有 AstrBot 插件习惯的属性（event_name/
    message_str/sender/unified_msg_origin），AstrBot 插件不改一行即可消费。
    """

    def __init__(self, nexora_event: Any) -> None:
        payload = getattr(nexora_event, "payload", {}) or {}
        self._e = nexora_event
        self.event_id = getattr(nexora_event, "event_id", "")
        self.event_type = getattr(nexora_event, "event_type", "")
        self.event_name = self.event_type
        self.correlation_id = getattr(nexora_event, "correlation_id", "")
        self.payload = payload
        self.unified_msg_origin = payload.get("unified_msg_origin", "")
        self.message_str = payload.get("message_str", "")
        self.sender = types.SimpleNamespace(
            id=payload.get("sender_id", ""),
            name=payload.get("sender_name", ""),
            card=payload.get("sender_name", ""),
        )
        self.self_id = payload.get("self_id", "")
        self.platform = types.SimpleNamespace(name=payload.get("platform", ""))
        self.is_private = bool(payload.get("private", False))
        self.is_group = not self.is_private

    def get_plaintext_str(self) -> str:
        return self.message_str

    def to_dict(self) -> Dict[str, Any]:
        to_dict = getattr(self._e, "to_dict", None)
        return to_dict() if callable(to_dict) else {"event_name": self.event_name, "payload": self.payload}


class AstrBotShim:
    """向 sys.modules 注入 astrbot.api.* 桩模块，使 AstrBot 插件可原样 import。

    桩模块只提供插件加载期需要的接口形状（filter 装饰器、logger、star.register、
    Plugin 基类）；运行期事件分发由 PluginHost 按 duck-typed 映射完成。
    AstrBot 是研究对象不是运行依赖：桩由 NEXORA 自己提供，不 import AstrBot。
    """

    NAMESPACES = ("astrbot", "astrbot.api", "astrbot.api.event", "astrbot.api.logger",
                  "astrbot.api.star", "astrbot.api.provider", "astrbot.api.agents")

    @classmethod
    def install(cls) -> Dict[str, types.ModuleType]:
        modules: Dict[str, types.ModuleType] = {}
        for name in cls.NAMESPACES:
            mod = types.ModuleType(name)
            modules[name] = mod
            sys.modules.setdefault(name, mod)
        event_mod = modules["astrbot.api.event"]

        def _decorator_factory(registry: List[Dict[str, Any]]):
            def make(**meta: Any):
                def deco(*dargs: Any, **dkwargs: Any):
                    # 带参形式：@filter.command("demo") / @filter.command(regex=...)
                    def wrap(fn: Callable) -> Callable:
                        entry: Dict[str, Any] = {"fn": fn, **meta}
                        if dargs:
                            entry["pattern"] = dargs[0]
                        if dkwargs:
                            entry["kwargs"] = dkwargs
                        registry.append(entry)
                        return fn
                    # 无参直接装饰：@filter.command
                    if len(dargs) == 1 and callable(dargs[0]) and not dkwargs:
                        registry.append({"fn": dargs[0], **meta, "pattern": ""})
                        return dargs[0]
                    return wrap
                return deco
            return make

        filter_obj = types.SimpleNamespace()
        event_type_decos = ["command", "command_start", "command_exact", "command_regex",
                            "message_received", "group_message_received", "friend_message_received",
                            "request", "notice", "meta_event", "llm_request", "llm_response",
                            "tool_use", "tool_result", "consume_message", "platform_not_found",
                            "command_not_found", "keyword", "regex",
                            # on_* 钩子族（AstrBot EventType.OnLLMRequest 等同位；
                            # 生产 huanfang-core 用 @filter.on_llm_request() 形态）
                            "on_llm_request", "on_llm_response", "on_using_llm_tool",
                            "on_llm_tool_respond", "on_agent_begin", "on_agent_done"]
        registry: List[Dict[str, Any]] = []
        for name in event_type_decos:
            setattr(filter_obj, name, _decorator_factory(registry)(event_type=name))
        filter_obj.registry = registry
        event_mod.filter = filter_obj

        class AstrBotEventView(PluginEventView):
            """兼容性别名：AstrBot 插件若 isinstance 检查 Event 形状，走同一视图。"""

        event_mod.AstrBotEventView = AstrBotEventView

        logger_mod = modules["astrbot.api.logger"]

        class _ShimLogger:
            def __init__(self, inner: Optional[StructuredLogger]) -> None:
                self._inner = inner

            def _emit(self, level: str, msg: str) -> None:
                if self._inner:
                    getattr(self._inner, level)("astrbot_plugin", str(msg))

            def debug(self, msg: str) -> None: self._emit("debug", msg)
            def info(self, msg: str) -> None: self._emit("info", msg)
            def warning(self, msg: str) -> None: self._emit("warning", msg)
            def error(self, msg: str) -> None: self._emit("error", msg)

        logger_mod.create_logger = lambda name="astrbot": _ShimLogger(None)
        logger_mod.Logger = _ShimLogger

        star_mod = modules["astrbot.api.star"]

        def register(cls_or_fn: Any, *args: Any, **kwargs: Any) -> Any:
            return cls_or_fn

        star_mod.register = register

        class Plugin:
            """AstrBot Plugin 基类桩：子类不改一行即可实例化。"""

            def __init__(self, *args: Any, **kwargs: Any) -> None:
                self.config = kwargs.get("config") or {}

            async def initialize(self) -> None:
                pass

            async def cleanup(self) -> None:
                pass

            async def close(self) -> None:
                pass

            async def handle_event(self, event: Any) -> None:
                pass

        modules["astrbot.api"].Plugin = Plugin
        modules["astrbot.api.star"].Star = object
        provider_mod = modules["astrbot.api.provider"]

        class Provider:
            @staticmethod
            async def fetch_llm_text(*args: Any, **kwargs: Any) -> str:
                raise NotImplementedError("provider shim: runtime injects real provider")

        provider_mod.Provider = Provider

        # -- llm_tool / agent 桩装饰器（v4.30 agent 集成面；agent 集成层 20261208）--
        # 真实 AstrBot：astrbot.api re-export register_llm_tool/register_agent
        # （api/__init__.py）。桩仿其签名与收集语义；sys.modules.setdefault 保证
        # 真实 AstrBot 在场时不覆盖（collected_* 读真实注册面，缺席即空）。
        api_mod = modules["astrbot.api"]
        llm_tools_registry: List[Dict[str, Any]] = []
        agents_registry: List[Dict[str, Any]] = []

        def _make_llm_tool_decorator(source: str):
            """llm_tool 装饰器工厂：api 级（astrbot.api.llm_tool）与 filter 级
            （filter.llm_tool，生产 huanfang-core 形态）共享同一收集表，
            source 标记供 PluginHost 桥接时选择 handler 适配形状。"""

            def llm_tool(name: Optional[str] = None, **meta: Any):
                """@llm_tool / @llm_tool("name") 桩：登记收集，返回原函数。

                真实 AstrBot 解析函数 docstring 生成 JSON Schema 参数表；桩只记
                docstring 原文——参数表解析/合成是同步侧（ToolSetAdapter）的职责。
                """

                def _collect(fn: Callable, tool_name: Optional[str]) -> Callable:
                    llm_tools_registry.append({
                        "fn": fn,
                        "name": tool_name or getattr(fn, "__name__", ""),
                        "description": (fn.__doc__ or "").strip(),
                        "meta": dict(meta),
                        "source": source,
                    })
                    return fn

                # 无参直接装饰：@llm_tool（函数作为第一参传入）
                if callable(name):
                    return _collect(name, None)
                return lambda fn: _collect(fn, name)

            llm_tool.registry = llm_tools_registry  # type: ignore[attr-defined]
            return llm_tool

        llm_tool = _make_llm_tool_decorator("api")
        # filter.llm_tool（Amo 生产插件形态）：工具登记而非事件过滤
        filter_obj.llm_tool = _make_llm_tool_decorator("filter")

        class _AgentStub:
            """RegisteringAgent 桩：.llm_tool() 追加工具到该 agent（AstrBot 同形）。"""

            def __init__(self, entry: Dict[str, Any]) -> None:
                self._entry = entry

            @property
            def name(self) -> str:
                return str(self._entry.get("name", ""))

            @property
            def instruction(self) -> str:
                return str(self._entry.get("instruction", ""))

            @property
            def tools(self) -> List[str]:
                return list(self._entry.get("tools") or [])

            def llm_tool(self, tool_name: str) -> "_AgentStub":
                self._entry.setdefault("tools", []).append(str(tool_name))
                return self

        def agent(name: str = "", instruction: str = "",
                  tools: Optional[List[str]] = None, run_hooks: Any = None, **meta: Any):
            """@agent 桩：register_agent(name, instruction, tools, run_hooks) 同签名。"""

            def _collect(fn: Callable, agent_name: str) -> _AgentStub:
                entry: Dict[str, Any] = {
                    "fn": fn,
                    "name": agent_name or getattr(fn, "__name__", ""),
                    "instruction": instruction,
                    "tools": list(tools or []),
                    "run_hooks": run_hooks,
                    "meta": dict(meta),
                }
                agents_registry.append(entry)
                return _AgentStub(entry)

            # 无参直接装饰：@agent（函数作为第一参传入）
            if callable(name):
                return _collect(name, "")
            return lambda fn: _collect(fn, name)

        agent.registry = agents_registry  # type: ignore[attr-defined]
        api_mod.llm_tool = llm_tool
        api_mod.agent = agent

        # FunctionTool/ToolSet 形状桩（api/__init__.py 同 re-export；仅形状无行为）
        class FunctionTool:
            def __init__(self, name: str = "", description: str = "",
                         parameters: Optional[Dict[str, Any]] = None,
                         handler: Any = None) -> None:
                self.name = name
                self.description = description
                self.parameters = parameters or {}
                self.handler = handler

        class ToolSet:
            def __init__(self, tools: Optional[List[Any]] = None) -> None:
                self.tools = list(tools or [])

        api_mod.FunctionTool = FunctionTool
        api_mod.ToolSet = ToolSet

        # astrbot.api.agents：agent 运行时类型族的导入形状桩（api/agents.py 同位）
        agents_mod = modules["astrbot.api.agents"]
        for _type_name in ("AgentRuntime", "AgentSession", "AgentTurn", "AgentInput",
                           "AgentService", "AgentRun", "RuntimeEvent", "Message",
                           "ContentPart", "Output"):
            setattr(agents_mod, _type_name, type(_type_name, (), {}))
        return modules

    @classmethod
    def collected_filters(cls) -> List[Dict[str, Any]]:
        event_mod = sys.modules.get("astrbot.api.event")
        filter_obj = getattr(event_mod, "filter", None) if event_mod else None
        return list(getattr(filter_obj, "registry", []) or [])

    @classmethod
    def collected_llm_tools(cls) -> List[Dict[str, Any]]:
        """@llm_tool 桩收集的工具（fn/name/description/meta）。

        真实 AstrBot 在场时读真实模块的注册面（无 .registry 属性 → 空表，
        与 collected_filters 对真实模块的行为一致）。
        """
        api_mod = sys.modules.get("astrbot.api")
        fn = getattr(api_mod, "llm_tool", None) if api_mod else None
        return list(getattr(fn, "registry", []) or []) if fn else []

    @classmethod
    def collected_agents(cls) -> List[Dict[str, Any]]:
        """@agent 桩收集的 agent（fn/name/instruction/tools/run_hooks/meta）。"""
        api_mod = sys.modules.get("astrbot.api")
        fn = getattr(api_mod, "agent", None) if api_mod else None
        return list(getattr(fn, "registry", []) or []) if fn else []


# ---------------------------------------------------------------------------
# 插件上下文（跨平台可移植能力子集）与数据门面
# ---------------------------------------------------------------------------


class PluginDataService:
    """插件数据门面（方案 2.3：插件不得直接改核心表，走公开服务接口）。

    只暴露白名单操作：插件自身配置、审计写入、只读查询会话/消息摘要。
    """

    def __init__(self, storage: StorageEngine, plugin_id: str) -> None:
        self.storage = storage
        self.plugin_id = plugin_id

    def get_config(self, key: str, default: Any = None) -> Any:
        row = self.storage.query_one(
            "SELECT value_json FROM plugin_settings WHERE plugin_id = ? AND setting_key = ?",
            (self.plugin_id, key),
        )
        if row is None:
            return default
        try:
            return json.loads(row["value_json"])
        except (TypeError, json.JSONDecodeError):
            return default

    def set_config(self, key: str, value: Any) -> None:
        self.storage.execute(
            "INSERT INTO plugin_settings(plugin_id, setting_key, value_json, updated_at) VALUES (?,?,?,?) "
            "ON CONFLICT(plugin_id, setting_key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
            (self.plugin_id, key, json.dumps(value, ensure_ascii=False), time.time()),
        )

    def all_config(self) -> Dict[str, Any]:
        rows = self.storage.query_all(
            "SELECT setting_key, value_json FROM plugin_settings WHERE plugin_id = ?", (self.plugin_id,)
        )
        out = {}
        for r in rows:
            try:
                out[r["setting_key"]] = json.loads(r["value_json"])
            except (TypeError, json.JSONDecodeError):
                out[r["setting_key"]] = None
        return out

    def read_sessions(self, limit: int = 50) -> List[Dict[str, Any]]:
        return self.storage.query_all("SELECT * FROM sessions ORDER BY updated_at DESC LIMIT ?", (limit,))

    def read_messages(self, session_id: str, limit: int = 100) -> List[Dict[str, Any]]:
        return self.storage.query_all(
            "SELECT * FROM messages WHERE session_id = ? ORDER BY sequence_number DESC LIMIT ?",
            (session_id, limit),
        )

    def audit(self, action: str, target: str = "", permitted: bool = True, **detail: Any) -> str:
        return self.storage.audit(self.plugin_id, action, target, permitted=permitted, **detail)


class PluginContext:
    """注入给插件的上下文：配置/事件/命令/工具/Provider/日志/权限/数据。"""

    def __init__(self, host: "PluginHost", manifest: PluginManifest, *, logger: StructuredLogger) -> None:
        self._host = host
        self.manifest = manifest
        self.plugin_id = manifest.plugin_id
        self.logger = logger
        self.data = PluginDataService(host.storage, manifest.plugin_id)
        self.commands: Dict[str, Dict[str, Any]] = {}
        self.tools: Dict[str, Dict[str, Any]] = {}
        self._sub_ids: List[str] = []

    # 配置
    def get_config(self, key: str, default: Any = None) -> Any:
        return self.data.get_config(key, default)

    def set_config(self, key: str, value: Any) -> None:
        self.data.set_config(key, value)

    # 事件
    def subscribe_event(self, pattern: str, handler: Callable, *, target: str = "") -> str:
        if not self._host._check_permission(self.manifest, "events.subscribe", audit=True):
            raise PluginError("permission denied: events.subscribe", module="plugin",
                              details={"plugin_id": self.plugin_id, "pattern": pattern})
        sub_id = self._host.events.subscribe(pattern, handler, target=target) if self._host.events else ""
        self._sub_ids.append(sub_id)
        return sub_id

    def publish_event(self, event_type: str, payload: Optional[Dict[str, Any]] = None) -> None:
        if not self._host._check_permission(self.manifest, "events.publish", audit=True):
            raise PluginError("permission denied: events.publish", module="plugin",
                              details={"plugin_id": self.plugin_id, "event_type": event_type})
        if self._host.events:
            self._host.events.publish(event_type, payload or {}, source=f"plugin:{self.plugin_id}")

    # 命令 / 工具 / Provider 扩展
    def register_command(self, name: str, handler: Callable, *, description: str = "") -> None:
        if not self._host._check_permission(self.manifest, "commands.register", audit=True):
            raise PluginError("permission denied: commands.register", module="plugin",
                              details={"plugin_id": self.plugin_id, "command": name})
        self.commands[name] = {"handler": handler, "description": description, "plugin_id": self.plugin_id}
        self._host._notify_commands_changed()

    def register_tool(self, name: str, handler: Callable, *, schema: Optional[Dict[str, Any]] = None,
                      description: str = "") -> None:
        if not self._host._check_permission(self.manifest, "tools.register", audit=True):
            raise PluginError("permission denied: tools.register", module="plugin",
                              details={"plugin_id": self.plugin_id, "tool": name})
        self.tools[name] = {"handler": handler, "schema": schema or {}, "description": description,
                            "plugin_id": self.plugin_id}
        self._host._notify_tools_changed()

    def register_provider(self, provider_id: str, impl: Any, *, models: Optional[List] = None) -> None:
        if not self._host._check_permission(self.manifest, "providers.register", audit=True):
            raise PluginError("permission denied: providers.register", module="plugin",
                              details={"plugin_id": self.plugin_id, "provider_id": provider_id})
        if self._host.provider_hub is not None:
            self._host.provider_hub.register_local_provider(provider_id, impl, models=models)  # type: ignore[arg-type]

    # 权限调用（审计）
    def call_privileged(self, action: str, fn: Callable[[], Any], *, target: str = "") -> Any:
        permitted = self._host._check_permission(self.manifest, action, audit=True)
        if not permitted:
            raise PluginError(f"permission denied: {action}", module="plugin",
                              details={"plugin_id": self.plugin_id, "action": action})
        return fn()

    def _cleanup_subscriptions(self) -> None:
        if self._host.events:
            for sub_id in self._sub_ids:
                self._host.events.unsubscribe(sub_id)
        self._sub_ids.clear()


# ---------------------------------------------------------------------------
# 插件信息
# ---------------------------------------------------------------------------


@dataclass
class PluginInfo:
    manifest: PluginManifest
    state: str = PluginState.DISCOVERED.value
    instance: Any = None
    context: Optional[PluginContext] = None
    module: Any = None
    error: str = ""
    crash_count: int = 0
    consecutive_crashes: int = 0
    installed_at: Optional[float] = None
    updated_at: float = field(default_factory=time.time)
    handler_sub_ids: List[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# PluginHost
# ---------------------------------------------------------------------------


class PluginHost:
    MAX_CONSECUTIVE_CRASHES = 5
    SYNC_HANDLER_TIMEOUT = 10.0

    def __init__(
        self,
        storage: StorageEngine,
        *,
        event_bus: Optional[Any] = None,
        provider_hub: Optional[Any] = None,
        logger: Optional[StructuredLogger] = None,
        api_version: str = API_VERSION,
        signature_verifier: Optional[Callable[[PluginManifest, bytes], bool]] = None,
        auto_enable: bool = True,
    ) -> None:
        self.storage = storage
        self.events = event_bus
        self.provider_hub = provider_hub
        self.logger = logger
        self.api_version = api_version
        self.signature_verifier = signature_verifier
        self.auto_enable = auto_enable
        self._plugins: Dict[str, PluginInfo] = {}
        self._executor = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="nexora-plugin")
        self._commands_changed: List[Callable[[], None]] = []
        self._tools_changed: List[Callable[[], None]] = []

    # -- 发现与安装 ---------------------------------------------------------------------------

    def discover(self, directory: Any) -> List[PluginManifest]:
        """清单发现：扫描目录下插件（子目录或单文件）。"""
        directory = Path(directory)
        found: List[PluginManifest] = []
        if not directory.exists():
            return found
        for child in sorted(directory.iterdir()):
            manifest = PluginManifest.discover(child)
            if manifest is None:
                continue
            if not manifest.entry:
                continue
            if manifest.plugin_id in self._plugins:
                continue
            info = PluginInfo(manifest=manifest, state=PluginState.DISCOVERED.value)
            self._plugins[manifest.plugin_id] = info
            self._persist_info(info)
            found.append(manifest)
            if self.logger:
                self.logger.info("plugin", "discovered", plugin_id=manifest.plugin_id,
                                 name=manifest.name, version=manifest.version, origin=manifest.origin)
        return found

    def _persist_info(self, info: PluginInfo) -> None:
        if not self.storage.is_open:
            return
        self.storage.execute(
            "INSERT INTO plugins(plugin_id, manifest_json, state, origin, checksum, error, installed_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?) "
            "ON CONFLICT(plugin_id) DO UPDATE SET manifest_json=excluded.manifest_json, state=excluded.state, "
            "origin=excluded.origin, checksum=excluded.checksum, error=excluded.error, updated_at=excluded.updated_at",
            (info.manifest.plugin_id, json.dumps(info.manifest.raw, ensure_ascii=False), info.state,
             info.manifest.origin, info.manifest.checksum, info.error, info.installed_at, time.time()),
        )

    def install(self, plugin_id: str) -> PluginInfo:
        """安装：API 兼容 + 依赖 + 来源校验 + 入口导入（不启用）。"""
        info = self._require(plugin_id)
        m = info.manifest
        ok, why = api_compatible(m, self.api_version)
        if not ok:
            info.state = PluginState.FAILED.value
            info.error = why
            self._persist_info(info)
            raise PluginError(f"api incompatible: {why}", module="plugin",
                              details={"plugin_id": plugin_id}, suggestions=["升级插件或宿主 API 版本"])
        available = {p.manifest.plugin_id: p.manifest.version for p in self._plugins.values()
                     if p.state in (PluginState.INSTALLED.value, PluginState.ENABLED.value)}
        for dep_id, dep_ver in m.dependencies.items():
            if dep_id not in available:
                # 依赖可以来自后续安装：记录但不阻断（启用时再查）
                continue
            ok, why = dependency_satisfied(dep_ver, {dep_id: available[dep_id]})
            if not ok:
                info.state = PluginState.FAILED.value
                info.error = f"dependency {dep_id}: {why}"
                self._persist_info(info)
                raise PluginError(f"dependency not satisfied: {dep_id} {dep_ver} ({why})", module="plugin",
                                  details={"plugin_id": plugin_id, "dependency": dep_id})
        self._verify_origin(info)
        module = self._import_entry(info)
        info.module = module
        info.state = PluginState.INSTALLED.value
        info.installed_at = time.time()
        info.updated_at = time.time()
        self._persist_info(info)
        self._emit("plugin.installed", {"plugin_id": plugin_id, "version": m.version})
        if self.logger:
            self.logger.info("plugin", "installed", plugin_id=plugin_id, version=m.version)
        return info

    def _verify_origin(self, info: PluginInfo) -> None:
        m = info.manifest
        entry_path = _resolve_entry_path(m)
        if entry_path and entry_path.exists() and m.checksum:
            actual = hashlib.sha256(entry_path.read_bytes()).hexdigest()
            if actual != m.checksum:
                info.state = PluginState.FAILED.value
                info.error = f"checksum mismatch: expected {m.checksum[:16]}…, got {actual[:16]}…"
                self._persist_info(info)
                raise PluginError("plugin checksum mismatch (来源校验失败)", module="plugin",
                                  details={"plugin_id": m.plugin_id, "expected": m.checksum, "actual": actual},
                                  suggestions=["重新获取插件", "确认文件未被篡改"])
        if m.signature and self.signature_verifier is not None:
            content = entry_path.read_bytes() if (entry_path and entry_path.exists()) else b""
            if not self.signature_verifier(m, content):
                info.state = PluginState.FAILED.value
                info.error = "signature verification failed"
                self._persist_info(info)
                raise PluginError("plugin signature verification failed", module="plugin",
                                  details={"plugin_id": m.plugin_id})
        self.storage.audit(f"plugin:{m.plugin_id}", "plugin.install_verified", m.plugin_id,
                           detail={"origin": m.origin, "checksum": m.checksum[:16]})

    def _import_entry(self, info: PluginInfo) -> Any:
        entry = _resolve_entry_path(info.manifest)
        mod_name = f"nexora_plugin_{re.sub(r'[^0-9a-zA-Z_]', '_', info.manifest.plugin_id)}"
        if info.manifest.origin == "astrbot":
            # AstrBot 兼容：注入 astrbot.api.* 桩模块，插件源码不改一行即可 import
            AstrBotShim.install()
        if entry is not None and entry.exists():
            spec = importlib.util.spec_from_file_location(mod_name, str(entry))
            if spec is None or spec.loader is None:
                raise PluginError(f"cannot load plugin entry: {entry}", module="plugin")
            module = importlib.util.module_from_spec(spec)
            sys.modules[mod_name] = module
            try:
                spec.loader.exec_module(module)
            except Exception as exc:
                sys.modules.pop(mod_name, None)
                info.state = PluginState.FAILED.value
                info.error = f"entry import failed: {type(exc).__name__}: {exc}"
                self._persist_info(info)
                raise PluginError(f"plugin entry import failed: {exc}", module="plugin",
                                  details={"plugin_id": info.manifest.plugin_id, "entry": str(entry)},
                                  suggestions=["检查插件依赖是否齐全", "查看入口文件 import 错误"]) from exc
            return module
        # 模块名形式入口
        try:
            return importlib.import_module(info.manifest.entry)
        except Exception as exc:
            raise PluginError(f"cannot import plugin module {info.manifest.entry}: {exc}", module="plugin") from exc

    # -- 启用/停用/卸载 -------------------------------------------------------------------------

    def enable(self, plugin_id: str) -> PluginInfo:
        info = self._require(plugin_id)
        if info.state == PluginState.ENABLED.value:
            return info
        if info.state not in (PluginState.INSTALLED.value, PluginState.DISABLED.value, PluginState.FAILED.value):
            raise PluginError(f"cannot enable plugin in state {info.state}", module="plugin",
                              details={"plugin_id": plugin_id, "state": info.state},
                              suggestions=["先 install(plugin_id)"])
        # 依赖复查（此时可能已装齐）
        available = {p.manifest.plugin_id: p.manifest.version for p in self._plugins.values()
                     if p.state in (PluginState.INSTALLED.value, PluginState.ENABLED.value)}
        for dep_id, dep_ver in info.manifest.dependencies.items():
            if dep_id not in available:
                # manifest.dependencies 表示必需依赖；安装阶段允许先发现/安装，
                # 但启用阶段必须全部满足，不能静默跳过缺失依赖。
                raise PluginError(
                    f"required dependency is not installed: {dep_id} ({dep_ver})",
                    module="plugin",
                    details={"plugin_id": plugin_id, "dependency": dep_id,
                             "required_version": dep_ver},
                    suggestions=["先发现并安装依赖插件，再启用当前插件"],
                )
            ok, why = dependency_satisfied(dep_ver, {dep_id: available[dep_id]})
            if not ok:
                raise PluginError(f"dependency not satisfied at enable: {dep_id} {dep_ver} ({why})",
                                  module="plugin", details={"plugin_id": plugin_id,
                                                            "dependency": dep_id})
        if info.module is None:
            info.module = self._import_entry(info)
        ctx = PluginContext(self, info.manifest, logger=self._scoped_logger(info.manifest))
        instance = self._instantiate(info, ctx)
        info.context = ctx
        info.instance = instance
        info.state = PluginState.ENABLED.value
        info.error = ""
        info.updated_at = time.time()
        self._persist_info(info)
        # 生命周期回调 + 事件/命令接线
        self._call_lifecycle(instance, ("initialize", "start", "on_start", "setup"), phase="start")
        self._wire_plugin(info, ctx, instance)
        self._emit("plugin.enabled", {"plugin_id": plugin_id, "version": info.manifest.version})
        if self.logger:
            self.logger.info("plugin", "enabled", plugin_id=plugin_id)
        return info

    def _instantiate(self, info: PluginInfo, ctx: PluginContext) -> Any:
        module = info.module
        # 约定优先：create(context) / setup(context) / main(context)
        for factory_name in ("create", "setup_plugin", "main"):
            factory = getattr(module, factory_name, None)
            if callable(factory):
                try:
                    result = factory(ctx)
                    if asyncio.iscoroutine(result):
                        raise PluginError("plugin factory returned coroutine; sync factories only",
                                          module="plugin", details={"plugin_id": info.manifest.plugin_id})
                    return result
                except PluginError:
                    raise
                except Exception as exc:
                    raise PluginError(f"plugin factory failed: {type(exc).__name__}: {exc}", module="plugin",
                                      details={"plugin_id": info.manifest.plugin_id}) from exc
        # 类形式：模块内第一个以 Plugin 结尾或继承 shim Plugin 的类
        for attr_name in dir(module):
            attr = getattr(module, attr_name)
            if inspect.isclass(attr) and attr.__module__ != "builtins":
                try:
                    sig = inspect.signature(attr.__init__)
                    params = [p for p in sig.parameters.values()
                              if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
                              and p.name not in ("self",)]
                    if params:
                        return attr(ctx)
                    return attr()
                except Exception as exc:
                    if self.logger:
                        self.logger.warning("plugin", "class instantiation failed, trying next",
                                            plugin_id=info.manifest.plugin_id, cls=attr_name, error=str(exc))
                    continue
        raise PluginError("no plugin factory (create/setup_plugin/main) or Plugin class found",
                          module="plugin", details={"plugin_id": info.manifest.plugin_id},
                          suggestions=["提供 create(context) 工厂或 Plugin 类"])

    def _wire_plugin(self, info: PluginInfo, ctx: PluginContext, instance: Any) -> None:
        """duck-typed 接线：AstrBot 风格 handle_event / filter 装饰器 / handle_message。"""
        # 0) @llm_tool / @filter.llm_tool 收集的工具 → ctx.tools
        #    （L0 桥：PluginHost.tools() → AgentHub.sync_plugin_tools →
        #    ToolRegistry → agent 工具循环可调；规格 §3.3 L0 主路径。
        #    工具桥不依赖 EventBus——置于下方 events 早退之前）
        for entry in AstrBotShim.collected_llm_tools():
            fn = entry.get("fn")
            tool_name = str(entry.get("name") or "")
            if not callable(fn) or not tool_name:
                continue
            ctx.tools[tool_name] = {
                "handler": _adapt_collected_llm_tool(fn, str(entry.get("source") or "api"),
                                                     instance=instance),
                "schema": {},
                "description": str(entry.get("description") or ""),
                "plugin_id": info.manifest.plugin_id,
            }
        if self.events is None:
            return
        # 1) 实例方法 handle_event / on_event
        for method_name in ("handle_event", "on_event"):
            handler = getattr(instance, method_name, None)
            if callable(handler):
                sub_id = self.events.subscribe("plugin.astrbot.event", lambda ev, h=handler: h(self._wrap_event(ev)),
                                               target=f"plugin:{info.manifest.plugin_id}")
                info.handler_sub_ids.append(sub_id)
                break
        # 2) AstrBot filter 装饰器收集的处理器（源码不改一行）
        collected = AstrBotShim.collected_filters()
        for entry in collected:
            fn = entry.get("fn")
            event_type = entry.get("event_type", "")
            if not callable(fn):
                continue
            bus_type = self._astrbot_event_to_bus_type(event_type)
            if not bus_type:
                continue
            sub_id = self.events.subscribe(bus_type, lambda ev, h=fn: h(self._wrap_event(ev)),
                                           target=f"plugin:{info.manifest.plugin_id}")
            info.handler_sub_ids.append(sub_id)
        # 3) 通用事件订阅（插件主动 ctx.subscribe_event 的已在 ctx 内记录）

    @staticmethod
    def _astrbot_event_to_bus_type(astrbot_event: str) -> str:
        mapping = {
            "message_received": "message.received",
            "group_message_received": "message.received",
            "friend_message_received": "message.received",
            "command": "command.invoked",
            "command_start": "command.invoked",
            "command_exact": "command.invoked",
            "command_regex": "command.invoked",
            "notice": "platform.notice",
            "request": "platform.request",
            "meta_event": "platform.meta_event",
            "llm_request": "llm.request",
            "llm_response": "llm.response",
            "tool_use": "tool.use",
            "tool_result": "tool.result",
            # on_* 钩子族（AstrBot EventType 同位）→ 同一总线类型
            "on_llm_request": "llm.request",
            "on_llm_response": "llm.response",
            "on_using_llm_tool": "tool.use",
            "on_llm_tool_respond": "tool.result",
            # on_agent_begin/on_agent_done 无 NEXORA 总线同名物 → astrbot.* 回退
        }
        return mapping.get(astrbot_event, f"astrbot.{astrbot_event}")

    @staticmethod
    def _wrap_event(nexora_event: Any) -> Any:
        # 框架原生视图（不依赖 astrbot 桩是否已安装）；AstrBot 形状属性齐全
        try:
            return PluginEventView(nexora_event)
        except Exception:
            return nexora_event

    def _call_lifecycle(self, instance: Any, method_names: Tuple[str, ...], *, phase: str) -> None:
        for name in method_names:
            method = getattr(instance, name, None)
            if not callable(method):
                continue
            try:
                result = method()
                if asyncio.iscoroutine(result):
                    # 无 loop 环境：跑完再走（插件初始化通常在启动期，可接受）
                    try:
                        loop = asyncio.get_running_loop()
                    except RuntimeError:
                        loop = None
                    if loop is not None:
                        loop.create_task(_await_result(result))
                    else:
                        asyncio.run(_await_result(result))
            except Exception as exc:
                if self.logger:
                    self.logger.error("plugin", f"lifecycle {phase}.{name} failed",
                                      error=f"{type(exc).__name__}: {exc}")
                raise PluginError(f"plugin lifecycle {phase}.{name} failed: {exc}", module="plugin",
                                  details={"phase": phase, "method": name}) from exc

    def disable(self, plugin_id: str) -> PluginInfo:
        info = self._require(plugin_id)
        if info.state != PluginState.ENABLED.value:
            return info
        if info.context:
            info.context._cleanup_subscriptions()
        for sub_id in info.handler_sub_ids:
            if self.events:
                self.events.unsubscribe(sub_id)
        info.handler_sub_ids.clear()
        if info.instance is not None:
            self._call_lifecycle(info.instance, ("cleanup", "stop", "on_stop", "close", "shutdown"), phase="stop")
        info.state = PluginState.DISABLED.value
        info.instance = None
        info.context = None
        info.updated_at = time.time()
        self._persist_info(info)
        self._emit("plugin.disabled", {"plugin_id": plugin_id})
        self.storage.audit(f"plugin:{plugin_id}", "plugin.disable", plugin_id)
        return info

    def uninstall(self, plugin_id: str) -> None:
        info = self._require(plugin_id)
        if info.state == PluginState.ENABLED.value:
            self.disable(plugin_id)
        info.state = PluginState.UNINSTALLED.value
        info.module = None
        info.instance = None
        info.context = None
        info.updated_at = time.time()
        self._persist_info(info)
        self._emit("plugin.uninstalled", {"plugin_id": plugin_id})
        self.storage.audit(f"plugin:{plugin_id}", "plugin.uninstall", plugin_id)

    # -- 命令/工具调用（带崩溃隔离与超时） ----------------------------------------------------------

    async def invoke_command(self, name: str, *args: Any, **kwargs: Any) -> Any:
        for info in self._plugins.values():
            if info.state == PluginState.ENABLED.value and info.context and name in info.context.commands:
                entry = info.context.commands[name]
                return await self._invoke_isolated(info, entry["handler"], args, kwargs, f"command:{name}")
        raise NotFoundError(f"command not registered: {name}", module="plugin")

    async def invoke_tool(self, name: str, *args: Any, **kwargs: Any) -> Any:
        for info in self._plugins.values():
            if info.state == PluginState.ENABLED.value and info.context and name in info.context.tools:
                entry = info.context.tools[name]
                return await self._invoke_isolated(info, entry["handler"], args, kwargs, f"tool:{name}")
        raise NotFoundError(f"tool not registered: {name}", module="plugin")

    async def _invoke_isolated(self, info: PluginInfo, handler: Callable, args: tuple, kwargs: dict,
                               label: str) -> Any:
        """崩溃隔离 + 超时（方案 4.7）：异常/挂起不拖垮宿主。

        协程 handler 用 wait_for 限时；同步 handler 放线程执行器限时，
        挂起不会拖死宿主事件循环（线程泄漏由宿主评估，daemon 化）。
        """
        timeout = float(info.manifest.raw.get("handler_timeout", self.SYNC_HANDLER_TIMEOUT))
        try:
            if inspect.iscoroutinefunction(handler):
                result = handler(*args, **kwargs)
                return await asyncio.wait_for(result, timeout=timeout)
            loop = asyncio.get_running_loop()
            result = await asyncio.wait_for(
                loop.run_in_executor(self._executor, lambda: handler(*args, **kwargs)), timeout=timeout
            )
            if inspect.isawaitable(result):
                return await asyncio.wait_for(result, timeout=timeout)
            return result
        except asyncio.TimeoutError:
            self._record_crash(info, f"{label} timeout after {timeout}s")
            raise PluginError(f"plugin handler timeout: {label}", module="plugin",
                              details={"plugin_id": info.manifest.plugin_id, "label": label})
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._record_crash(info, f"{label} failed: {type(exc).__name__}: {exc}")
            raise PluginError(f"plugin handler failed: {label}: {exc}", module="plugin",
                              details={"plugin_id": info.manifest.plugin_id, "label": label}) from exc

    def _record_crash(self, info: PluginInfo, error: str) -> None:
        info.crash_count += 1
        info.consecutive_crashes += 1
        info.error = error[:1000]
        if self.logger:
            self.logger.error("plugin", "handler crashed", plugin_id=info.manifest.plugin_id, error=error[:500])
        self.storage.audit(f"plugin:{info.manifest.plugin_id}", "plugin.crash", info.manifest.plugin_id,
                           permitted=False, error=error[:500])
        self._emit("plugin.crashed", {"plugin_id": info.manifest.plugin_id, "error": error[:500],
                                      "crash_count": info.crash_count})
        if info.consecutive_crashes >= self.MAX_CONSECUTIVE_CRASHES and info.state == PluginState.ENABLED.value:
            if self.logger:
                self.logger.error("plugin", "auto-disabling plugin after repeated crashes",
                                  plugin_id=info.manifest.plugin_id)
            try:
                self.disable(info.manifest.plugin_id)
            except Exception:
                pass
            info.state = PluginState.FAILED.value
            self._persist_info(info)
            self._emit("plugin.auto_disabled", {"plugin_id": info.manifest.plugin_id})

    def note_handler_success(self, plugin_id: str) -> None:
        info = self._plugins.get(plugin_id)
        if info:
            info.consecutive_crashes = 0

    # -- 权限 -------------------------------------------------------------------------------------

    def _check_permission(self, manifest: PluginManifest, action: str, *, audit: bool = False) -> bool:
        """声明式权限检查；未声明的敏感操作默认拒绝并审计（audit=True 时）。"""
        granted = action in manifest.permissions or "*" in manifest.permissions
        if not granted and action in KNOWN_PERMISSIONS:
            if audit:
                self.storage.audit(f"plugin:{manifest.plugin_id}", f"permission.denied:{action}",
                                   manifest.plugin_id, permitted=False)
            return False
        if audit:
            self.storage.audit(f"plugin:{manifest.plugin_id}", f"permission.granted:{action}", manifest.plugin_id)
        return True

    # -- 查询与观测 ----------------------------------------------------------------------------------

    def plugins(self) -> List[Dict[str, Any]]:
        return [{
            "plugin_id": i.manifest.plugin_id, "name": i.manifest.name, "version": i.manifest.version,
            "state": i.state, "origin": i.manifest.origin, "permissions": i.manifest.permissions,
            "error": i.error, "crash_count": i.crash_count, "commands": sorted(i.context.commands) if i.context else [],
            "tools": sorted(i.context.tools) if i.context else [],
        } for i in sorted(self._plugins.values(), key=lambda x: x.manifest.plugin_id)]

    def get(self, plugin_id: str) -> Optional[PluginInfo]:
        return self._plugins.get(plugin_id)

    def commands(self) -> Dict[str, Dict[str, Any]]:
        out: Dict[str, Dict[str, Any]] = {}
        for info in self._plugins.values():
            if info.state == PluginState.ENABLED.value and info.context:
                out.update(info.context.commands)
        return out

    def tools(self) -> Dict[str, Dict[str, Any]]:
        out: Dict[str, Dict[str, Any]] = {}
        for info in self._plugins.values():
            if info.state == PluginState.ENABLED.value and info.context:
                out.update(info.context.tools)
        return out

    def on_commands_changed(self, callback: Callable[[], None]) -> None:
        self._commands_changed.append(callback)

    def on_tools_changed(self, callback: Callable[[], None]) -> None:
        self._tools_changed.append(callback)

    def _notify_commands_changed(self) -> None:
        for cb in self._commands_changed:
            try:
                cb()
            except Exception:
                pass

    def _notify_tools_changed(self) -> None:
        for cb in self._tools_changed:
            try:
                cb()
            except Exception:
                pass

    def _require(self, plugin_id: str) -> PluginInfo:
        info = self._plugins.get(plugin_id)
        if info is None:
            raise NotFoundError(f"plugin not found: {plugin_id}", module="plugin",
                                suggestions=["先 discover(dir) / install(plugin_id)"])
        return info

    def _scoped_logger(self, manifest: PluginManifest) -> StructuredLogger:
        if self.logger is None:
            from .observability import SilentLogger
            return SilentLogger()
        return self.logger

    def _emit(self, event_type: str, payload: Dict[str, Any]) -> None:
        if self.events is not None:
            try:
                self.events.publish(event_type, payload, source="plugin_host")
            except Exception:
                pass

    def shutdown(self) -> None:
        for plugin_id in list(self._plugins):
            info = self._plugins[plugin_id]
            if info.state == PluginState.ENABLED.value:
                try:
                    self.disable(plugin_id)
                except Exception as exc:
                    if self.logger:
                        self.logger.warning("plugin", "disable during shutdown failed",
                                            plugin_id=plugin_id, error=str(exc))
        self._executor.shutdown(wait=False)


async def _await_result(coro: Any) -> None:
    try:
        await coro
    except Exception:
        pass


def _adapt_collected_llm_tool(fn: Callable, source: str, *,
                              instance: Any = None) -> Callable:
    """收集到的 @llm_tool handler → ToolExecutor 约定（event_view, **kwargs）。

    两种生产形态（按桩的 source 标记区分）：

    - ``filter.llm_tool``（Amo huanfang-core 形态）：类定义期收集的**未绑定**
      函数 ``(self, args: dict)``——经实例绑定（工具名 = 方法名）后适配为
      ``bound(args_kwargs)``；非方法形态（无 self 首参）直接 ``fn(kwargs)``；
    - ``astrbot.api.llm_tool``（AstrBot 文档形态）：``(event, **kwargs)``
      ——与 ToolExecutor 约定天然一致，直通。
    """
    if source != "filter":
        return fn
    try:
        params = list(inspect.signature(fn).parameters.values())
    except (TypeError, ValueError):
        params = []
    positional = [p for p in params
                  if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
    needs_self = bool(positional) and positional[0].name in ("self", "cls")
    bound = None
    if needs_self and instance is not None:
        candidate = getattr(instance, fn.__name__, None)
        if callable(candidate):
            bound = candidate

    async def _wrapped(event_view: Optional[Mapping[str, Any]] = None, **kwargs: Any) -> Any:
        if bound is not None:
            result = bound(kwargs)
        elif needs_self:
            result = fn(None, kwargs)   # 无实例上下文：self 占位（L0 主路径不应出现）
        else:
            result = fn(kwargs)
        if asyncio.iscoroutine(result) or isinstance(result, Awaitable):  # type: ignore[arg-type]
            return await result
        return result

    return _wrapped


__all__ = [
    "PluginHost", "PluginContext", "PluginManifest", "PluginInfo", "PluginState",
    "PluginDataService", "AstrBotShim", "API_VERSION", "KNOWN_PERMISSIONS",
    "api_compatible", "dependency_satisfied",
]