# -*- coding: utf-8 -*-
"""Runtime（方案 4.1）：框架统一运行入口——生命周期、状态机、恢复、健康、诊断。

状态机（方案 4.1）::

    Created → Configuring → Migrating → Initializing
            → Running → ShuttingDown → Stopped
                         ↘ Failed

职责（方案 4.1）：
- 配置加载与校验；数据目录初始化；数据库连接和迁移；
- 核心模块初始化顺序：Storage → Observability → EventBus → Network →
  ProviderHub → PluginHost → AgentHub(可选，降级惰性) → Scheduler →
  Session(恢复)；
- Provider、插件和平台适配器注册；事件总线启动；任务调度器启动；
- 健康检查和诊断（诊断包导出）；
- 优雅关闭、状态持久化和启动恢复（崩溃后未干净关闭 → 恢复未完成任务并告警）。

启动失败必须报告模块、错误类型、诊断 ID 和可执行恢复建议（StartupError），
不得吞掉异常后继续呈现"运行正常"。

独立运行（方案 0.3-1）：启动全程不需要 VPS/Docker/外部 Python/Redis/远端 DB；
网络、Provider、插件都是可注册的可替换组件，不是启动前提。
"""
from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .errors import ConfigError, NexoraError, StartupError, new_diagnostic_id
from .event_bus import EventBus
from .network import DiscoveryManager, NetworkClient, NetworkStateMonitor, UrllibTransport
from .observability import (
    DiagnosticBundleExporter,
    HealthRegistry,
    HealthStatus,
    MetricsRegistry,
    SilentLogger,
    StructuredLogger,
    Tracer,
)
from .plugin_system import PluginHost
from .provider_hub import ChatRequest, InMemorySecretStore, ModelSpec, ProviderHub, ProviderSpec, SecretStore
from .scheduler import BackgroundAdapter, TaskScheduler
from .session import SessionManager
from .storage import StorageEngine

RUNTIME_STATE_FILE = "runtime_state.json"


class RuntimeState(str, Enum):
    CREATED = "created"
    CONFIGURING = "configuring"
    MIGRATING = "migrating"
    INITIALIZING = "initializing"
    RUNNING = "running"
    SHUTTING_DOWN = "shutting_down"
    STOPPED = "stopped"
    FAILED = "failed"


#: 方案 4.1 状态机合法迁移
ALLOWED_TRANSITIONS: Dict[str, frozenset] = {
    RuntimeState.CREATED.value: frozenset({RuntimeState.CONFIGURING.value, RuntimeState.FAILED.value}),
    RuntimeState.CONFIGURING.value: frozenset({RuntimeState.MIGRATING.value, RuntimeState.FAILED.value}),
    RuntimeState.MIGRATING.value: frozenset({RuntimeState.INITIALIZING.value, RuntimeState.FAILED.value}),
    RuntimeState.INITIALIZING.value: frozenset({RuntimeState.RUNNING.value, RuntimeState.FAILED.value}),
    RuntimeState.RUNNING.value: frozenset({RuntimeState.SHUTTING_DOWN.value, RuntimeState.FAILED.value}),
    RuntimeState.SHUTTING_DOWN.value: frozenset({RuntimeState.STOPPED.value, RuntimeState.FAILED.value}),
    RuntimeState.STOPPED.value: frozenset({RuntimeState.CONFIGURING.value}),  # 重启
    # 启动失败后仍允许 stop() 清理已部分初始化的组件；清理完成后可重启。
    RuntimeState.FAILED.value: frozenset({RuntimeState.CONFIGURING.value, RuntimeState.SHUTTING_DOWN.value}),
}


# ---------------------------------------------------------------------------
# 配置（方案 4.1：配置加载与校验；TOML/JSON 可读可迁移可校验）
# ---------------------------------------------------------------------------


@dataclass
class NexoraConfig:
    data_dir: str = ""
    app_name: str = "nexora"
    log_level: str = "info"
    log_to_file: bool = True
    event_bus: Dict[str, Any] = field(default_factory=lambda: {"max_queue": 4096, "overflow": "dead_letter", "persist": False})
    scheduler: Dict[str, Any] = field(default_factory=lambda: {"max_concurrency": 4})
    network: Dict[str, Any] = field(default_factory=lambda: {"proxy": None, "verify_tls": True, "timeout": 30.0})
    plugin_dirs: List[str] = field(default_factory=list)
    providers: List[Dict[str, Any]] = field(default_factory=list)
    models: List[Dict[str, Any]] = field(default_factory=list)
    features: Dict[str, Any] = field(default_factory=dict)
    #: agent 配置段（结构照 AstrBot cmd_config.json ``agent`` 段：
    #: {"runtime": ..., "config": {model/persona/compression/misc/subagents}}）。
    #: 空 dict = 不装配 AgentHub（惰性：agent 集成层是可选装配位，
    #: 装配失败也降级不炸 runtime，见 NexoraRuntime._assemble_agents）。
    agent: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "NexoraConfig":
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        kwargs = {k: v for k, v in d.items() if k in known}
        cfg = cls(**kwargs)
        cfg.validate()
        return cfg

    @classmethod
    def from_json_file(cls, path: Any) -> "NexoraConfig":
        p = Path(path)
        if not p.exists():
            raise ConfigError(f"config file not found: {p}", module="runtime",
                              suggestions=["检查配置路径", "或改用 from_dict 内联配置"])
        try:
            return cls.from_dict(json.loads(p.read_text(encoding="utf-8")))
        except json.JSONDecodeError as exc:
            raise ConfigError(f"config file is not valid JSON: {exc}", module="runtime",
                              suggestions=["用 JSON 校验工具检查语法"]) from exc

    def validate(self) -> None:
        if not self.data_dir:
            raise ConfigError(
                "data_dir is required",
                module="runtime",
                diagnostic_id=new_diagnostic_id(),
                suggestions=["在配置中提供 data_dir（NEXORA 自主管理的数据目录）",
                             "示例：data_dir: ~/.nexora 或应用沙箱目录"],
            )
        if self.log_level not in ("debug", "info", "warning", "error"):
            raise ConfigError(f"invalid log_level: {self.log_level}", module="runtime",
                              suggestions=["debug/info/warning/error 之一"])
        if not str(self.data_dir).strip():
            raise ConfigError("data_dir must not be blank", module="runtime")


# ---------------------------------------------------------------------------
# 平台适配（方案 2.1 Platform Adapter / 方案 4.1 平台适配器注册）
# ---------------------------------------------------------------------------


class PlatformAdapter:
    """平台适配器接口：文件系统/凭据存储/通知/后台任务/网络探针。

    默认实现面向通用本地文件系统；iOS 注入 Keychain/NWPathMonitor/BGTask 适配，
    桌面注入各自安全存储。业务逻辑不散布平台判断（方案 2.3）。
    """

    name = "generic"

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir)

    # 凭据（方案 4.8：iOS Keychain 优先；桌面用各自安全凭据存储）
    def get_secret(self, ref: str) -> Optional[str]:
        path = self.data_dir / "secrets" / f"{ref}.key"
        if path.exists():
            return path.read_text(encoding="utf-8").strip()
        return None

    def set_secret(self, ref: str, secret: str) -> None:
        path = self.data_dir / "secrets" / f"{ref}.key"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(secret, encoding="utf-8")
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass

    def delete_secret(self, ref: str) -> bool:
        path = self.data_dir / "secrets" / f"{ref}.key"
        if path.exists():
            path.unlink()
            return True
        return False

    # 通知
    def notify(self, title: str, body: str = "") -> None:
        pass  # 默认 no-op；平台注入系统通知

    # 后台任务（方案 4.6/6.8：平台后台能力适配）
    def schedule_background(self, task_id: str, delay_s: float) -> bool:
        return False

    # 网络可达性探针（注入 NetworkStateMonitor）
    def reachability_probe(self) -> bool:
        return True

    def shutdown(self) -> None:
        pass


class FileSecretStore:
    """SecretStore 实现：凭据放平台适配层（iOS 可替换为 Keychain 实现）。"""

    def __init__(self, adapter: PlatformAdapter) -> None:
        self._adapter = adapter

    def get(self, ref: str) -> Optional[str]:
        return self._adapter.get_secret(ref)

    def set(self, ref: str, secret: str) -> None:
        self._adapter.set_secret(ref, secret)

    def delete(self, ref: str) -> bool:
        return self._adapter.delete_secret(ref)

    def __repr__(self) -> str:
        return f"FileSecretStore(adapter={self._adapter.name})"


# ---------------------------------------------------------------------------
# 启动失败记录（方案 4.1：模块、错误类型、诊断 ID、恢复建议）
# ---------------------------------------------------------------------------


@dataclass
class StartupFailure:
    module: str
    error_type: str
    message: str
    diagnostic_id: str
    suggestions: List[str] = field(default_factory=list)
    ts: float = field(default_factory=time.time)
    state_at_failure: str = ""
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "module": self.module, "error_type": self.error_type, "message": self.message,
            "diagnostic_id": self.diagnostic_id, "suggestions": self.suggestions,
            "ts": self.ts, "state_at_failure": self.state_at_failure, "details": self.details,
        }


# ---------------------------------------------------------------------------
# NexoraRuntime
# ---------------------------------------------------------------------------


class _StorageSummaryStore:
    """StorageEngine.summaries 的只读版本链适配器。"""

    def __init__(self, storage: StorageEngine) -> None:
        self._storage = storage

    async def active_summaries(self, session_id: str) -> List[Any]:
        from .summary_versions import SummaryRecord

        rows = self._storage.query_all(
            "SELECT s.* FROM summaries s "
            "WHERE s.session_id = ? AND NOT EXISTS ("
            "SELECT 1 FROM summaries newer "
            "WHERE newer.supersedes_summary_id = s.summary_id"
            ") ORDER BY s.summary_version DESC, s.updated_at DESC",
            (session_id,),
        )
        records = []
        for row in rows:
            try:
                source_ids = json.loads(row.get("source_message_ids_json") or "[]")
                coverage = json.loads(row.get("coverage_json") or "{}")
            except (TypeError, json.JSONDecodeError):
                source_ids, coverage = [], {}
            records.append(SummaryRecord(
                id=str(row["summary_id"]),
                session_id=str(row["session_id"]),
                summary_text=str(row.get("summary_text") or ""),
                source_message_ids=tuple(str(value) for value in source_ids if value),
                source_count=len(source_ids) if isinstance(source_ids, list) else 0,
                generated_by=str(row.get("model") or ""),
                generator_kind="MODEL",
                summary_version=int(row.get("summary_version") or 1),
                confidence=row.get("confidence"),
                coverage=coverage if isinstance(coverage, dict) else {},
                supersedes_summary_id=row.get("supersedes_summary_id") or None,
                created_at=datetime.fromtimestamp(float(row.get("created_at") or 0), timezone.utc),
                updated_at=datetime.fromtimestamp(float(row.get("updated_at") or 0), timezone.utc),
            ))
        return records


class _StorageRetrievalStore:
    """SQLite 消息检索适配器：FTS/LIKE + 时间路；向量/实体路明确返回空。"""

    def __init__(self, storage: StorageEngine) -> None:
        self._storage = storage

    @staticmethod
    def _hit(row: Dict[str, Any]) -> Any:
        from .retrieval_engine import RetrievalHit

        return RetrievalHit(
            id=str(row.get("message_id") or ""),
            source_kind="RAW_MESSAGE",
            source_table="messages",
            source_id=str(row.get("message_id") or ""),
            title=str(row.get("role") or "message"),
            body=str(row.get("content") or ""),
            occurred_at=datetime.fromtimestamp(float(row.get("created_at") or 0), timezone.utc),
            verification="OBSERVED",
            visibility="PRIVATE",
            metadata={
                "conversation_id": str(row.get("session_id") or ""),
                "user_id": str(row.get("sender_id") or ""),
                "role": str(row.get("role") or ""),
            },
        )

    async def fts_search(self, query: Any, *, limit: int) -> List[Any]:
        text = str(query.text or "").strip()
        if not text:
            return []
        matches = self._storage.fts_search(
            text, session_id=query.conversation_id or None, limit=limit
        )
        hits = []
        for match in matches:
            row = self._storage.query_one(
                "SELECT message_id, session_id, role, sender_id, content, created_at "
                "FROM messages WHERE message_id = ?",
                (match.get("message_id"),),
            )
            if row is not None:
                hits.append(self._hit(row))
        return hits

    async def vector_search(self, query: Any, *, limit: int) -> List[Any]:
        # 当前 SQLite schema 未配置 embedding 列/向量索引，不伪装成向量召回。
        return []

    async def entity_search(self, query: Any, *, limit: int) -> List[Any]:
        # 当前核心 schema 未配置实体关系表，等待独立实体存储适配器。
        return []

    async def time_search(self, query: Any, *, limit: int) -> List[Any]:
        if not query.conversation_id:
            return []
        clauses = ["session_id = ?"]
        params: List[Any] = [query.conversation_id]
        if query.time_from is not None:
            clauses.append("created_at >= ?")
            params.append(query.time_from.timestamp())
        if query.time_to is not None:
            clauses.append("created_at <= ?")
            params.append(query.time_to.timestamp())
        params.append(int(limit))
        rows = self._storage.query_all(
            "SELECT message_id, session_id, role, sender_id, content, created_at "
            "FROM messages WHERE " + " AND ".join(clauses) +
            " ORDER BY created_at DESC, sequence_number DESC LIMIT ?",
            params,
        )
        return [self._hit(row) for row in rows]


class _StorageContextManifestStore:
    """把 ContextEngine 的可解释清单持久化到 StorageEngine.context_manifests。"""

    def __init__(self, storage: StorageEngine) -> None:
        self._storage = storage

    async def save(self, manifest: Any) -> str:
        included = [item.to_dict() for item in manifest.included]
        omitted = [item.to_dict() for item in manifest.omitted]
        budget = {
            "allocation": dict(manifest.budget_allocation),
            "actions": list(manifest.budget_actions),
            "usage": dict(manifest.budget_usage or {}),
            "token_estimate": int(manifest.token_estimate),
        }
        self._storage.execute(
            "INSERT OR REPLACE INTO context_manifests "
            "(manifest_id, session_id, request_id, provider, model, entries_json, "
            "omitted_json, token_budget_json, actual_usage_json, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                manifest.request_id,
                manifest.session_id,
                manifest.request_id,
                manifest.provider,
                manifest.model,
                json.dumps(included, ensure_ascii=False),
                json.dumps(omitted, ensure_ascii=False),
                json.dumps(budget, ensure_ascii=False),
                json.dumps(dict(manifest.actual_usage or {}), ensure_ascii=False),
                manifest.created_at.timestamp(),
            ),
        )
        return manifest.request_id


class _ProviderHubAgentAdapter:
    """把 ProviderHub 适配为 AgentRunner 所需的 chat(messages, tools) 接口。"""

    def __init__(self, hub: ProviderHub, model_id: str) -> None:
        self._hub = hub
        self._model_id = model_id

    async def chat(self, *, messages: List[Dict[str, Any]],
                   tools: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        response = await self._hub.complete(ChatRequest(
            messages=list(messages),
            model=self._model_id,
            tools=tools,
        ))
        usage = response.usage
        return {
            "content": response.text,
            "tool_calls": list(response.tool_calls or []),
            "finish_reason": response.finish_reason,
            "usage": {
                "prompt_tokens": usage.prompt_tokens,
                "completion_tokens": usage.completion_tokens,
                "total_tokens": usage.total_tokens,
                "cached_tokens": usage.cached_tokens,
                "model": usage.model,
            },
        }


class NexoraRuntime:
    def __init__(
        self,
        config: NexoraConfig,
        *,
        platform: Optional[PlatformAdapter] = None,
        logger: Optional[StructuredLogger] = None,
    ) -> None:
        self.config = config
        self.state = RuntimeState.CREATED
        self._state_history: List[Dict[str, Any]] = []
        self.started_at: Optional[float] = None
        self.platform = platform
        # 组件占位（start() 时装配）
        self.storage: Optional[StorageEngine] = None
        self.observability_logger: Optional[StructuredLogger] = logger
        self.health = HealthRegistry()
        self.metrics = MetricsRegistry()
        self.tracer = Tracer()
        self.events: Optional[EventBus] = None
        self.network: Optional[NetworkClient] = None
        self.network_monitor: Optional[NetworkStateMonitor] = None
        self.discovery = DiscoveryManager(logger=logger)
        self.providers: Optional[ProviderHub] = None
        self.plugins: Optional[PluginHost] = None
        #: AgentHub（agent 集成层门面）；config.agent 为空或装配失败 → None（降级惰性）
        self.agents: Optional[Any] = None
        self.scheduler: Optional[TaskScheduler] = None
        self.sessions: Optional[SessionManager] = None
        self.diagnostics: Optional[DiagnosticBundleExporter] = None
        self.last_failure: Optional[StartupFailure] = None
        self.unclean_shutdown_detected = False
        self._data_dir = Path(config.data_dir).expanduser()

    # -- 状态机 ---------------------------------------------------------------------------

    def _set_state(self, new_state: RuntimeState) -> None:
        allowed = ALLOWED_TRANSITIONS.get(self.state.value, frozenset())
        if new_state.value not in allowed:
            raise StartupError(
                f"illegal runtime state transition: {self.state.value} → {new_state.value}",
                module="runtime",
                suggestions=["检查启动/关闭序列是否被并发调用"],
            )
        self._state_history.append({"from": self.state.value, "to": new_state.value, "ts": time.time()})
        self.state = new_state
        self._persist_state()

    def _persist_state(self) -> None:
        try:
            self._data_dir.mkdir(parents=True, exist_ok=True)
            payload = {
                "state": self.state.value,
                "app_name": self.config.app_name,
                "started_at": self.started_at,
                "updated_at": time.time(),
                "pid": os.getpid(),
                "schema_version": self.storage.current_schema_version() if self.storage and self.storage.is_open else None,
                "unclean_shutdown_detected": self.unclean_shutdown_detected,
            }
            (self._data_dir / RUNTIME_STATE_FILE).write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError:
            pass  # 状态文件是尽力而为，不因它阻断主流程

    def read_persisted_state(self) -> Optional[Dict[str, Any]]:
        p = self._data_dir / RUNTIME_STATE_FILE
        if not p.exists():
            return None
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return None

    # -- 启动（方案 4.1 初始化顺序） ----------------------------------------------------------

    async def start(self) -> "NexoraRuntime":
        try:
            self._transition_to(RuntimeState.CONFIGURING)
            self._configure()
            self._transition_to(RuntimeState.MIGRATING)
            self._migrate()
            self._transition_to(RuntimeState.INITIALIZING)
            await self._initialize()
            self._transition_to(RuntimeState.RUNNING)
            self.started_at = time.time()
            self._persist_state()
            if self.observability_logger:
                self.observability_logger.info("runtime", "started", state=self.state.value,
                                               data_dir=str(self._data_dir))
            self.health.set("runtime", HealthStatus.OK, detail="running")
            return self
        except Exception as exc:
            failure = self._handle_startup_failure(exc)
            if isinstance(exc, NexoraError):
                raise
            # 非框架异常也包装成 StartupError：必须报告模块、错误类型、诊断 ID、恢复建议
            raise StartupError(
                f"startup failed in {failure.module}: {failure.message}",
                module=failure.module,
                kind=failure.error_type,
                diagnostic_id=failure.diagnostic_id,
                suggestions=failure.suggestions,
                details=failure.details,
            ) from exc

    def _transition_to(self, state: RuntimeState) -> None:
        self._set_state(state)

    def _configure(self) -> None:
        """配置校验 + 数据目录初始化（方案 4.1）。"""
        self.config.validate()
        self._data_dir.mkdir(parents=True, exist_ok=True)
        if self.platform is None:
            self.platform = PlatformAdapter(self._data_dir)
        if self.observability_logger is None:
            log_file = self._data_dir / "logs" / "nexora.jsonl" if self.config.log_to_file else None
            if log_file:
                log_file.parent.mkdir(parents=True, exist_ok=True)
            self.observability_logger = StructuredLogger(
                name=self.config.app_name, level=self.config.log_level, file_path=log_file
            )
        self.health.set("runtime", HealthStatus.UNKNOWN, detail="configuring")

    def _migrate(self) -> None:
        """数据库连接和迁移（方案 4.1/4.10：版本化、迁移前备份、失败回滚）。"""
        self.storage = StorageEngine(self._data_dir, logger=self.observability_logger)
        report = self.storage.initialize()
        self.health.set("storage", HealthStatus.OK, detail=f"schema v{report.to_version}",
                        schema_version=report.to_version)
        if self.observability_logger:
            self.observability_logger.info("runtime", "storage ready",
                                           from_version=report.from_version, to_version=report.to_version,
                                           applied=report.applied)

    async def _initialize(self) -> None:
        log = self.observability_logger
        assert self.storage is not None
        # 崩溃恢复检测：上次状态不是 stopped → 不干净关闭
        persisted = self.read_persisted_state()
        if persisted and persisted.get("state") in (RuntimeState.RUNNING.value, RuntimeState.SHUTTING_DOWN.value,
                                                    RuntimeState.INITIALIZING.value):
            self.unclean_shutdown_detected = True
            if log:
                log.warning("runtime", "unclean shutdown detected, running recovery",
                            previous_state=persisted.get("state"), previous_pid=persisted.get("pid"))

        # EventBus
        eb_cfg = self.config.event_bus or {}
        self.events = EventBus(
            max_queue=int(eb_cfg.get("max_queue", 4096)),
            overflow=str(eb_cfg.get("overflow", "dead_letter")),
            persist=bool(eb_cfg.get("persist", False)),
            storage=self.storage,
            logger=log,
        )
        await self.events.start()
        self.health.set("event_bus", HealthStatus.OK)

        # Network（独立运行：网络不是启动前提；探针/代理可配）
        net_cfg = self.config.network or {}
        transport = UrllibTransport(proxy=net_cfg.get("proxy"),
                                    verify_tls=bool(net_cfg.get("verify_tls", True)))
        self.network = NetworkClient(transport=transport, tracer=self.tracer, logger=log,
                                     default_timeout=float(net_cfg.get("timeout", 30.0)))
        self.network_monitor = NetworkStateMonitor(
            probe=(self.platform.reachability_probe if self.platform else None),
            interval=float(net_cfg.get("monitor_interval", 15.0)),
            event_bus=self.events, logger=log,
        )
        await self.network_monitor.start()
        self.discovery.register(_NoopDiscovery(), enabled=False)
        self.health.set("network", HealthStatus.OK, detail="client ready (no startup dependency)")

        # ProviderHub（密钥经平台适配层 SecretStore，不落明文日志）
        secrets: SecretStore = FileSecretStore(self.platform) if self.platform else InMemorySecretStore()
        self.providers = ProviderHub(network=self.network, secrets=secrets, logger=log)
        for p in self.config.providers:
            self.providers.register_provider(ProviderSpec(**{k: v for k, v in p.items()
                                                             if k in ProviderSpec.__dataclass_fields__}))  # type: ignore[attr-defined]
        for m in self.config.models:
            self.providers.register_model(ModelSpec(**{k: v for k, v in m.items()
                                                       if k in ModelSpec.__dataclass_fields__}))  # type: ignore[attr-defined]
        self.health.set("provider_hub", HealthStatus.OK,
                        detail=f"{len(self.providers.providers())} providers registered")

        # PluginHost（插件发现是可选步骤：目录不存在不阻断启动）
        self.plugins = PluginHost(
            self.storage, event_bus=self.events, provider_hub=self.providers, logger=log,
            signature_verifier=self.config.features.get("plugin_signature_verifier"),
        )
        for plugin_dir in self.config.plugin_dirs:
            p = Path(plugin_dir).expanduser()
            if p.exists():
                self.plugins.discover(p)
        self.health.set("plugin_host", HealthStatus.OK,
                        detail=f"{len(self.plugins.plugins())} plugins discovered")

        # SessionManager 先于 AgentHub 装配：AgentHub 需要同一存储真源恢复会话历史。
        self.sessions = SessionManager(self.storage, event_bus=self.events, logger=log)

        # AgentHub（agent 集成层，规格 20261208）：装配失败不炸 runtime——降级惰性
        self._assemble_agents(log)
        if self.agents is not None:
            try:
                await self.agents.start()
            except Exception as exc:  # noqa: BLE001 - 启动失败同样降级，不阻断
                self.agents = None
                self.health.set("agent_hub", HealthStatus.DEGRADED,
                                detail=f"hub start failed (degraded): {type(exc).__name__}: {exc}")
                if log:
                    log.warning("runtime", "agent hub start failed, degraded to None",
                                error=f"{type(exc).__name__}: {exc}")

        # Scheduler
        sched_cfg = self.config.scheduler or {}
        self.scheduler = TaskScheduler(
            storage=self.storage, event_bus=self.events, logger=log,
            max_concurrency=int(sched_cfg.get("max_concurrency", 4)),
            background=self._background_adapter(),
        )
        recovery = self.scheduler.recover()
        await self.scheduler.start()
        self.health.set("scheduler", HealthStatus.OK, detail=f"recovered={recovery}")

        # Session（崩溃后恢复未完成任务状态，方案 4.2.4/4.2.8）
        recovered_runs = self.sessions.recover_incomplete_tasks()

        # Observability 诊断导出
        self.diagnostics = DiagnosticBundleExporter(
            logger=self.observability_logger or SilentLogger(), health=self.health,
            metrics=self.metrics, tracer=self.tracer,
        )
        if (self.unclean_shutdown_detected or recovered_runs or recovery.get("interrupted_runs")) and log:
            log.warning("runtime", "recovery summary",
                        unclean=self.unclean_shutdown_detected,
                        interrupted_task_runs=recovery.get("interrupted_runs", 0),
                        incomplete_session_runs=len(recovered_runs))
        self._emit("runtime.started", {"data_dir": str(self._data_dir),
                                       "unclean_shutdown": self.unclean_shutdown_detected})

    def _assemble_agents(self, log: Optional[StructuredLogger]) -> None:
        """装配 AgentHub（agent 集成层门面，规格 20261208）。

        降级惰性纪律：config.agent 为空 = 不装配（agents=None）；装配过程
        任何异常只记日志 + health 降级，**绝不阻断 runtime 启动**——agent
        集成层是可选装配位，不是启动前提（独立运行原则，方案 0.3-1）。
        """
        agent_cfg = dict(self.config.agent or {})
        if not agent_cfg:
            self.health.set("agent_hub", HealthStatus.UNKNOWN, detail="not configured (惰性)")
            return
        if agent_cfg.get("enabled") is False:
            self.health.set("agent_hub", HealthStatus.UNKNOWN, detail="disabled by config")
            return
        try:
            # 惰性导入：agent 包自身出问题也不连坐 runtime 模块导入
            from .agent import AgentHub
            from .behavior_policy import BehaviorPolicy
            from .model_router import ProviderRouter
            from .tool_registry import ToolRegistry, register_default_tools

            tools = ToolRegistry()
            register_default_tools(tools)  # 动作库指引等默认工具（与 tool_registry 同口径）
            def provider_getter(provider_id: str):
                # AgentRunner 的辅助路由按 provider_id 取适配器；空 ID 表示
                # ProviderRouter 未配置 aux_provider_chat，应回退主模型。
                if self.providers is None:
                    return None
                candidates = self.providers.models_for("text_generation")
                if provider_id:
                    candidates = [m for m in candidates if m.provider_id == provider_id]
                if not candidates:
                    return None
                return _ProviderHubAgentAdapter(self.providers, candidates[0].model_id)

            async def build_agent_context(
                messages: List[Dict[str, Any]],
                event_view: Dict[str, Any],
                session_id: str,
                spec: Any,
            ) -> List[Dict[str, Any]]:
                # 每次模型请求创建独立的 ContextEngine/source，避免并发会话共享可变上下文。
                from .context_engine import (
                    ContextEngine, ContextItem, ContextRequest,
                    InMemoryManifestStore, InMemoryMessageSource, InMemoryToolSource,
                    LANE_TOOL_RESULTS,
                )

                message_source = InMemoryMessageSource()
                tool_source = InMemoryToolSource()
                system_rules: List[str] = []
                latest_user = ""
                for index, raw in enumerate(messages):
                    if not isinstance(raw, dict):
                        continue
                    role = str(raw.get("role") or "")
                    content = raw.get("content")
                    content = content if isinstance(content, str) else ""
                    if role == "system":
                        if content.strip():
                            system_rules.append(content)
                        continue
                    if role == "tool":
                        tool_name = str(raw.get("name") or "tool")
                        call_id = str(raw.get("tool_call_id") or "")
                        message_source.add_message(ContextItem(
                            lane="recent_messages",
                            source_id="agent-tool-result:%s:%d" % (session_id or "ephemeral", index),
                            source_kind="TOOL_RESULT",
                            content=content,
                            role="tool",
                            occurred_at=datetime.fromtimestamp(index + 1, timezone.utc),
                            metadata={
                                "session_id": session_id,
                                "tool_call_id": call_id,
                                "name": tool_name,
                                "untrusted": True,
                            },
                        ))
                        continue
                    tool_calls = raw.get("tool_calls")
                    has_tool_calls = role == "assistant" and isinstance(tool_calls, list) and bool(tool_calls)
                    if role not in ("user", "assistant") or (not content.strip() and not has_tool_calls):
                        continue
                    # ContextItem 需要可去重/计预算的非空内容；纯 tool-call
                    # assistant 消息用内部 JSON 指纹占位，Provider 渲染时还原为空文本。
                    context_content = content
                    if has_tool_calls and not content.strip():
                        context_content = json.dumps(
                            tool_calls, ensure_ascii=False, sort_keys=True
                        )
                    message_source.add_message(ContextItem(
                        lane="recent_messages",
                        source_id="agent-message:%s:%d" % (session_id or "ephemeral", index),
                        source_kind="RAW_MESSAGE",
                        content=context_content,
                        role=role,
                        occurred_at=datetime.fromtimestamp(index + 1, timezone.utc),
                        metadata={
                            "session_id": session_id,
                            **({"tool_calls": tool_calls, "tool_calls_only": not content.strip()}
                               if has_tool_calls else {}),
                        },
                    ))
                    if role == "user":
                        latest_user = content

                model_cfg = agent_cfg.get("config") if isinstance(agent_cfg.get("config"), dict) else {}
                model_id = str(
                    agent_cfg.get("model")
                    or model_cfg.get("model")
                    or model_cfg.get("model_id")
                    or "default"
                )
                retrieval_engine = None
                summary_store = None
                manifest_store = InMemoryManifestStore()
                if self.storage is not None:
                    from .retrieval_engine import NexoraRetrievalEngine
                    retrieval_engine = NexoraRetrievalEngine(
                        _StorageRetrievalStore(self.storage)
                    )
                    summary_store = _StorageSummaryStore(self.storage)
                    manifest_store = _StorageContextManifestStore(self.storage)
                engine = ContextEngine(
                    message_source=message_source,
                    tool_source=tool_source,
                    retrieval_engine=retrieval_engine,
                    summary_store=summary_store,
                    manifest_store=manifest_store,
                )
                built = await engine.build(ContextRequest(
                    message=latest_user,
                    user_id=str(event_view.get("sender_id") or event_view.get("user_id") or ""),
                    session_id=str(session_id or event_view.get("umo") or "ephemeral"),
                    task_type="chat",
                    provider="openai",
                    model=model_id,
                    system_rules=tuple(system_rules),
                    transient={
                        "agent": str(spec.name),
                        "platform": str(event_view.get("platform") or ""),
                        "channel": str(event_view.get("group_id") or event_view.get("channel_id") or ""),
                    },
                ))
                return built.payload

            hub = AgentHub(
                tools=tools,
                events=self.events,
                router=ProviderRouter(self.config),
                provider_getter=provider_getter,
                storage=self.sessions,
                policy=BehaviorPolicy(),
                agent_config=agent_cfg,
                context_builder=build_agent_context,
            )
            # 插件工具桥（L0 主路径）：PluginHost.tools() 变更 → 同步进 ToolRegistry
            if self.plugins is not None:
                self.plugins.on_tools_changed(
                    lambda: hub.sync_plugin_tools(self.plugins.tools()))
                hub.sync_plugin_tools(self.plugins.tools())
            self.agents = hub
            self.health.set("agent_hub", HealthStatus.OK,
                            detail="AgentHub assembled (runtime=%s)" % agent_cfg.get("runtime", "nexora"))
            if log:
                log.info("runtime", "agent hub assembled",
                         runtime=agent_cfg.get("runtime", "nexora"))
        except Exception as exc:  # noqa: BLE001 - 装配失败降级，不炸启动
            self.agents = None
            self.health.set("agent_hub", HealthStatus.DEGRADED,
                            detail=f"assembly failed (degraded): {type(exc).__name__}: {exc}")
            if log:
                log.warning("runtime", "agent hub assembly failed, degraded to None",
                            error=f"{type(exc).__name__}: {exc}")

    def _background_adapter(self) -> BackgroundAdapter:
        platform = self.platform
        outer = self

        class _RuntimeBackground(BackgroundAdapter):
            def on_task_scheduled(self, task: Any) -> None:
                if platform is not None:
                    delay = float(task.schedule.get("delay") or task.schedule.get("interval_s") or 0.0)
                    platform.schedule_background(task.task_id, delay)

            def request_background_execution(self, task_id: str) -> bool:
                return platform.schedule_background(task_id, 0.0) if platform else False

        return _RuntimeBackground()

    def _handle_startup_failure(self, exc: BaseException) -> StartupFailure:
        """启动失败：报告模块、错误类型、诊断 ID、恢复建议；持久化失败记录（方案 4.1）。"""
        if isinstance(exc, NexoraError):
            failure = StartupFailure(
                module=exc.module, error_type=type(exc).__name__, message=exc.message,
                diagnostic_id=exc.diagnostic_id, suggestions=exc.suggestions,
                state_at_failure=self.state.value, details=exc.details,
            )
        else:
            failure = StartupFailure(
                module="runtime", error_type=type(exc).__name__, message=str(exc),
                diagnostic_id=new_diagnostic_id(),
                suggestions=["查看日志与诊断包", "确认数据目录可写、依赖组件可用"],
                state_at_failure=self.state.value,
            )
        self.last_failure = failure
        try:
            self.state = RuntimeState.FAILED
            self._persist_state()
            # 失败记录落盘（不依赖 storage 可用）
            try:
                self._data_dir.mkdir(parents=True, exist_ok=True)
                fail_path = self._data_dir / "startup_failures.json"
                existing = []
                if fail_path.exists():
                    try:
                        existing = json.loads(fail_path.read_text(encoding="utf-8"))
                    except (json.JSONDecodeError, OSError):
                        existing = []
                existing.append(failure.to_dict())
                fail_path.write_text(json.dumps(existing[-20:], ensure_ascii=False, indent=2), encoding="utf-8")
            except OSError:
                pass
            if self.storage is not None and self.storage.is_open:
                self.storage.audit("runtime", "startup.failed", failure.diagnostic_id,
                                   permitted=False, **failure.to_dict())
            if self.observability_logger:
                self.observability_logger.error(
                    "runtime", f"startup failed in {failure.module}: {failure.message}",
                    error_id=failure.diagnostic_id, suggestions=failure.suggestions,
                )
        except Exception:
            pass  # 失败处理本身不再抛错
        return failure

    # -- 注册接口（方案 4.1：Provider、插件和平台适配器注册） --------------------------------------

    def register_provider(self, spec: ProviderSpec, *, adapter: Any = None) -> None:
        self._require_started().providers.register_provider(spec, adapter=adapter)

    def register_model(self, spec: ModelSpec) -> None:
        self._require_started().providers.register_model(spec)

    def register_local_provider(self, provider_id: str, impl: Any, *, models: Optional[List] = None) -> None:
        self._require_started().providers.register_local_provider(provider_id, impl, models=models)

    def add_plugin_dir(self, path: Any, *, auto_enable: bool = True) -> List[Any]:
        host = self._require_started().plugins
        manifests = host.discover(path)
        if auto_enable:
            for m in manifests:
                try:
                    host.install(m.plugin_id)
                    host.enable(m.plugin_id)
                except NexoraError as exc:
                    if self.observability_logger:
                        self.observability_logger.warning("runtime", "plugin auto-enable failed",
                                                          plugin_id=m.plugin_id, error=str(exc))
        return manifests

    def register_platform_adapter(self, adapter: PlatformAdapter) -> None:
        """运行中替换平台适配器（如 iOS Keychain 适配注入）。"""
        self.platform = adapter
        if self.providers is not None:
            self.providers.secrets = FileSecretStore(adapter)

    # -- 健康与诊断（方案 4.1/4.11） -------------------------------------------------------------

    def health_report(self) -> Dict[str, Any]:
        runtime_health = self.health.snapshot()
        overall = self.health.overall()
        report = {
            "state": self.state.value,
            "overall": overall.value,
            "uptime_s": (time.time() - self.started_at) if (self.started_at and self.state == RuntimeState.RUNNING) else None,
            "modules": runtime_health,
            "unclean_shutdown_detected": self.unclean_shutdown_detected,
            "last_failure": self.last_failure.to_dict() if self.last_failure else None,
        }
        if self.state == RuntimeState.RUNNING:
            report["counts"] = {
                "sessions": len(self.sessions.list_sessions(status="active")[0]) if self.sessions else 0,
                "providers": len(self.providers.providers()) if self.providers else 0,
                "plugins": len(self.plugins.plugins()) if self.plugins else 0,
                "tasks": self.scheduler.stats().get("total_tasks", 0) if self.scheduler else 0,
            }
        return report

    def export_diagnostics(self, *, tag: str = "", extra: Optional[Dict[str, Any]] = None) -> Path:
        """可导出诊断包（方案 4.11）：日志（脱敏）/健康/指标/追踪/DB 状态/迁移记录。"""
        self._require_started()
        assert self.diagnostics is not None and self.storage is not None
        return self.diagnostics.export(
            self.storage.exports_dir, storage=self.storage,
            runtime_state=self.read_persisted_state(), extra=extra, tag=tag,
        )

    # -- 优雅关闭（方案 4.1） ------------------------------------------------------------------------

    async def stop(self, *, grace: float = 3.0) -> None:
        if self.state not in (RuntimeState.RUNNING, RuntimeState.FAILED):
            return
        self._set_state(RuntimeState.SHUTTING_DOWN)
        log = self.observability_logger
        errors: List[str] = []
        # 逆序关闭：AgentHub → Scheduler → Plugins → EventBus → Network → Storage
        if self.agents is not None:
            try:
                await self.agents.stop(drain_timeout=min(grace, 2.0))
            except Exception as exc:
                errors.append(f"agents: {exc}")
        if self.scheduler is not None:
            try:
                await self.scheduler.stop(grace=min(grace, 2.0))
            except Exception as exc:
                errors.append(f"scheduler: {exc}")
        if self.plugins is not None:
            try:
                self.plugins.shutdown()
            except Exception as exc:
                errors.append(f"plugins: {exc}")
        if self.events is not None:
            try:
                await self.events.stop(drain_timeout=min(grace, 2.0))
            except Exception as exc:
                errors.append(f"event_bus: {exc}")
        if self.network_monitor is not None:
            try:
                await self.network_monitor.stop()
            except Exception as exc:
                errors.append(f"network_monitor: {exc}")
        if self.network is not None:
            try:
                await self.network.close()
            except Exception as exc:
                errors.append(f"network: {exc}")
        if self.platform is not None:
            try:
                self.platform.shutdown()
            except Exception as exc:
                errors.append(f"platform: {exc}")
        if self.storage is not None:
            try:
                self.storage.backup("shutdown")
                self.storage.close()
            except Exception as exc:
                errors.append(f"storage: {exc}")
        if errors and log:
            for e in errors:
                log.warning("runtime", "shutdown component error", error=e)
        try:
            self._set_state(RuntimeState.STOPPED)
        except Exception:
            self.state = RuntimeState.STOPPED  # 兜底：状态记录失败不阻断关闭
            self._persist_state()
        if log:
            log.info("runtime", "stopped", errors=errors)

    # -- 便捷入口 ------------------------------------------------------------------------------------

    def _require_started(self) -> "NexoraRuntime":
        if self.state != RuntimeState.RUNNING:
            raise StartupError(f"runtime not running (state={self.state.value})", module="runtime",
                               suggestions=["先 await runtime.start()"])
        return self

    def _emit(self, event_type: str, payload: Dict[str, Any]) -> None:
        if self.events is not None:
            try:
                self.events.publish(event_type, payload, source="runtime")
            except Exception:
                pass

    async def __aenter__(self) -> "NexoraRuntime":
        return await self.start()

    async def __aexit__(self, *exc_info: Any) -> None:
        await self.stop()


class _NoopDiscovery:
    name = "noop"

    def start(self, service_type: str, on_found: Callable[[Dict[str, Any]], None]) -> None:
        pass

    def stop(self) -> None:
        pass


__all__ = [
    "NexoraRuntime", "NexoraConfig", "RuntimeState", "PlatformAdapter", "FileSecretStore",
    "StartupFailure", "ALLOWED_TRANSITIONS", "RUNTIME_STATE_FILE",
]