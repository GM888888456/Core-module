# -*- coding: utf-8 -*-
"""AgentHub：agent 集成层门面（NexoraRuntime 的装配点，对齐 AstrBot AgentService）。

职责（规格 §2.3 草案逐条落实）：

1. 运行时/规格注册表（agent_runtimes 语义，core_lifecycle.py:73 同构）；
2. ``message.received`` → ``behavior_policy.arbitrate`` → 开口时开 turn
   （AstrBot AgentRequestSubStage 的 Process 子阶段同位：先裁决后执行）；
3. turn 事件发布到 EventBus（``agent.turn.*`` / ``agent.arbitration`` 类型，
   fusion 可订阅；与 plugin_system._astrbot_event_to_bus_type 的
   llm.request/tool.use 命名分轨，避免事件语义双轨——风险 §5.9）；
4. 插件工具同步：``sync_plugin_tools(PluginHost.tools())`` → ToolRegistry
   （tags=("plugin", plugin_id)）——L0 进程内桥主路径（规格 §3.3）。

权限口径（对齐 AstrBot AgentPermissions.from_event 防提权）：role 只认
宿主注入的事件 payload 字段（"member"/"admin"），**不解析消息文本**——
API-key/消息内容自封 admin 的路径在契约层即不存在。
"""
from __future__ import annotations

import asyncio
import hashlib
import re
import time
from typing import Any, Callable, Dict, List, Mapping, Optional

from ..errors import NotFoundError
from ..message import Message
from ..behavior_policy import ArbitrationResult, BehaviorPolicy, BehaviorSignals, arbitrate
from ..tool_registry import ToolRegistry, ToolSpec
from .agent_runtime import (
    AgentInput, AgentRuntime, AgentSession, AgentTurn, SessionState, TurnStatus,
)
from .agent_runner import NexoraAgentRuntime
from .agent_spec import AgentSpec
from .agent_toolset import ToolSetAdapter
from .mcp_client import MCPClientManager

#: 消息视图字段名 → 裁决信号（首版映射；未覆盖信号走 BehaviorSignals 默认值）
_WS_RE = re.compile(r"\s+")


class AgentHub:
    """agent 集成层门面。见模块 docstring 职责清单。"""

    def __init__(
        self,
        *,
        tools: ToolRegistry,
        events: Any = None,                    # EventBus（terminal）或 None
        router: Any = None,                    # ProviderRouter（model_router）或 None
        storage: Optional[Any] = None,         # SessionManager（turn/上下文持久化）
        policy: Optional[BehaviorPolicy] = None,
        agent_config: Optional[Dict[str, Any]] = None,
        mcp: Optional[MCPClientManager] = None,
        auto_init_mcp: bool = False,           # MCP 后台初始化开关（默认关：显式纪律）
        provider_getter: Optional[Callable[[str], Any]] = None,
        context_builder: Optional[Callable[..., Any]] = None,
        default_agent: str = "default",
    ) -> None:
        self.tools = tools
        self.events = events
        self.router = router
        self.storage = storage
        self.policy = policy or BehaviorPolicy()
        self.mcp = mcp
        self.auto_init_mcp = auto_init_mcp
        self.default_agent = str(default_agent or "default")
        self.agent_config = dict(agent_config or {})
        self._specs: Dict[str, AgentSpec] = {}
        self._runtimes: Dict[str, AgentRuntime] = {}
        self._sessions: Dict[str, AgentSession] = {}     # umo → 会话（hub 打开的）
        self._sub_id: str = ""
        self._bg_tasks: List[asyncio.Task] = []
        self._persistence_tasks: set = set()
        self._persistence_locks: Dict[str, asyncio.Lock] = {}
        self._plugin_tool_names: set = set()
        self._default_runtime_name = "nexora"
        self._owns_default_runtime = False
        # 默认运行时：NEXORA 原生工具循环运行时（规格 §2.4 NexoraAgentRuntime 映射）
        default_runtime = NexoraAgentRuntime(
            router=router, tools=tools, events=events, provider_getter=provider_getter,
            spec_lookup=self.get_spec, context_builder=context_builder)
        self.register_runtime(self._default_runtime_name, default_runtime)
        self._owns_default_runtime = True

    # -- 注册表 ------------------------------------------------------------------

    def register_runtime(self, name: str, runtime: AgentRuntime) -> AgentRuntime:
        """注册第三方/原生 agent 运行时（对齐 star_context.agent.register_runtime）。"""
        key = str(name or "").strip()
        if not key:
            raise ValueError("runtime name required")
        self._runtimes[key] = runtime
        return runtime

    def get_runtime(self, name: str = "") -> Optional[AgentRuntime]:
        return self._runtimes.get(str(name or self._default_runtime_name))

    def runtimes(self) -> Dict[str, AgentRuntime]:
        return dict(self._runtimes)

    def register_spec(self, spec: AgentSpec) -> AgentSpec:
        """注册 agent 声明（重名覆盖——插件热重载语义）。"""
        if not spec.name:
            raise ValueError("AgentSpec.name required")
        self._specs[spec.name] = spec
        return spec

    def get_spec(self, name: str) -> Optional[AgentSpec]:
        return self._specs.get(str(name))

    def unregister_spec(self, name: str) -> bool:
        return self._specs.pop(str(name), None) is not None

    def specs(self) -> List[AgentSpec]:
        return [self._specs[k] for k in sorted(self._specs)]

    def toolset_for(self, spec: AgentSpec) -> ToolSetAdapter:
        """spec.tools 为空 = 全量工具；非空 = 命名子集（turn 开始快照语义）。"""
        return ToolSetAdapter(self.tools, names=tuple(spec.tools) if spec.tools else None)

    # -- 插件工具桥（L0 主路径，规格 §3.3） -------------------------------------------

    def sync_plugin_tools(self, plugin_tools: Mapping[str, Mapping[str, Any]]) -> int:
        """PluginHost.tools() → ToolRegistry 桥（tags=("plugin", plugin_id)）。

        差量语义：新工具注册/覆盖；已消失的**仅 plugin 标签**工具注销
        （不误伤 mcp/command 等其他来源）。返回本轮注册数。
        """
        registered = 0
        new_names: set = set()
        for name, entry in (plugin_tools or {}).items():
            entry = entry if isinstance(entry, Mapping) else {}
            handler = entry.get("handler")
            if not callable(handler):
                continue
            plugin_id = str(entry.get("plugin_id") or "")
            schema = entry.get("schema")
            # 空 schema（{} / None）视同未提供 → parameters_schema=None
            # （synthesize_schema 兜底合成；空 dict 直喂会产无 type 根的坏 schema）
            parameters_schema = (dict(schema)
                                 if isinstance(schema, Mapping) and schema else None)
            tags = ("plugin", plugin_id) if plugin_id else ("plugin",)
            self.tools.register(ToolSpec(
                name=str(name),
                description=str(entry.get("description") or ""),
                parameters_schema=parameters_schema,
                handler=handler,
                tags=tags,
                async_mode=asyncio.iscoroutinefunction(handler),
            ))
            new_names.add(str(name))
            registered += 1
        # 差量注销：上轮有、本轮无、且带 plugin 标签 → 清掉
        for old in sorted(self._plugin_tool_names - new_names):
            spec = self.tools.get(old)
            if spec is not None and "plugin" in spec.tags:
                self.tools.unregister(old)
        self._plugin_tool_names = new_names
        return registered

    # -- 生命周期 ------------------------------------------------------------------

    async def start(self) -> None:
        """订阅 message.received +（可选）MCP 后台初始化（不阻塞 start）。"""
        if self.events is not None and not self._sub_id:
            self._sub_id = self.events.subscribe("message.received", self._on_message)
        if self.mcp is not None and self.auto_init_mcp:
            # 后台任务化（AstrBot _init_mcp_clients_bg 同位）：失败不阻断启动
            task = asyncio.ensure_future(self._mcp_init_bg())
            self._bg_tasks.append(task)
            task.add_done_callback(lambda t: self._forget_task(t))

    async def _mcp_init_bg(self) -> None:
        try:
            await self.mcp.init_all()
        except Exception:  # noqa: BLE001 - MCP 初始化失败不阻断（汇总在 statuses）
            pass

    def _forget_task(self, task: asyncio.Task) -> None:
        try:
            self._bg_tasks.remove(task)
        except ValueError:
            pass

    async def stop(self, *, drain_timeout: float = 3.0) -> None:
        """排空活跃 turn（有界等待）→ 退订 → 取消后台任务 → 关默认运行时。"""
        deadline = time.time() + float(drain_timeout)
        for session in list(self._sessions.values()):
            try:
                while session.state != SessionState.IDLE and time.time() < deadline:
                    await asyncio.sleep(0.01)
            except Exception:  # noqa: BLE001
                pass
        if self._sub_id and self.events is not None:
            try:
                self.events.unsubscribe(self._sub_id)
            except Exception:  # noqa: BLE001
                pass
            self._sub_id = ""
        for task in list(self._bg_tasks):
            task.cancel()
        if self._bg_tasks:
            await asyncio.gather(*self._bg_tasks, return_exceptions=True)
        self._bg_tasks.clear()
        # 先关闭会话，确保超出 drain_timeout 的 turn 也会落取消终态；
        # 再等待持久化任务，避免 persistence 等待 turn.result() 与 close() 互相卡住。
        if self._owns_default_runtime:
            runtime = self._runtimes.get(self._default_runtime_name)
            if runtime is not None:
                try:
                    await runtime.close()
                except Exception:  # noqa: BLE001
                    pass
        await self.flush_persistence()
        self._sessions.clear()

    # -- turn 入口 ------------------------------------------------------------------

    async def run_turn(self, umo: str, input: AgentInput, *,
                       agent_name: str = "") -> AgentTurn:
        """开一个 agent turn：选运行时 → 开/复用会话 → 排队执行。"""
        name = str(agent_name or self.default_agent)
        runtime = self.get_runtime(self._default_runtime_name)
        if runtime is None:  # pragma: no cover - 构造即注册，防御位
            raise RuntimeError("no agent runtime registered")
        spec = self.get_spec(name)  # 未注册 → 运行时回退 AgentSpec(name)（不污染注册表）
        session_id = self._persistent_session_id(str(umo), name)
        if self.storage is not None:
            try:
                self.storage.get_session(session_id)
            except NotFoundError:
                self.storage.create_session(
                    session_id=session_id,
                    owner_id=str(umo),
                    title=name,
                    metadata={"umo": str(umo), "agent": name, "runtime": self._default_runtime_name},
                )
        session = await runtime.open_session(
            str(umo), session_id=session_id if self.storage is not None else "",
            options={"agent": name},
        )
        self._sessions[str(umo)] = session
        if self.storage is not None and not await session.history():
            self._restore_persisted_history(session, session_id)
        turn = await session.run_turn(input)
        if self.storage is not None:
            task = asyncio.create_task(self._persist_turn(turn, session_id, str(umo), name))
            self._persistence_tasks.add(task)
            task.add_done_callback(self._persistence_tasks.discard)
        return turn

    @staticmethod
    def _persistent_session_id(umo: str, agent_name: str) -> str:
        # SessionManager 的身份按会话来源（UMO）稳定；agent 是会话运行选项，
        # 不应因同一会话切换 Agent 而生成另一个数据库 ID。
        digest = hashlib.sha256(str(umo).encode("utf-8")).hexdigest()[:24]
        return "agent-" + digest

    def _restore_persisted_history(self, session: AgentSession, session_id: str) -> None:
        """从 SessionManager 恢复已完成的 user/assistant 对话对。"""
        try:
            messages = self.storage.get_messages(session_id, limit=100)
        except Exception:
            return
        restored: List[Dict[str, Any]] = []
        pending_user = ""
        for message in messages:
            if message.role == "user":
                pending_user = message.content
            elif message.role == "assistant" and pending_user:
                metadata = dict(message.metadata or {})
                restored.append({
                    "status": TurnStatus.COMPLETED.value,
                    "input": {"message_str": pending_user},
                    "content": [{"kind": "text", "text": message.content}],
                    "usage": message.token_usage.to_dict(),
                    "metadata": {
                        "agent_messages": metadata.get("agent_messages", []),
                    },
                    "ts": message.created_at,
                })
                pending_user = ""
        if restored:
            session.restore_history(restored)

    async def _persist_turn(self, turn: AgentTurn, session_id: str, umo: str,
                            agent_name: str) -> None:
        """将完成的 turn 写入 SessionManager，供重启后的 Agent 恢复上下文。"""
        lock = self._persistence_locks.setdefault(session_id, asyncio.Lock())
        async with lock:
            result = await turn.result()
            event_view = turn.input.event_view if isinstance(turn.input.event_view, Mapping) else {}
            user_text = str(event_view.get("message_str") or event_view.get("text") or "")
            if user_text:
                self.storage.append_message(Message(
                    session_id=session_id,
                    role="user",
                    content=user_text,
                    source="platform_event",
                    platform=str(event_view.get("platform") or ""),
                    sender_id=str(event_view.get("sender_id") or ""),
                    sender_name=str(event_view.get("sender_name") or ""),
                    metadata={"umo": umo, "agent": agent_name, "turn_id": turn.id},
                ))
            if result.status == TurnStatus.COMPLETED:
                answer = "\\n".join(
                    str(part.get("text") or "")
                    for part in result.content
                    if isinstance(part, Mapping) and part.get("kind") == "text"
                ).strip()
                if answer:
                    self.storage.append_message(Message(
                        session_id=session_id,
                        role="assistant",
                        content=answer,
                        source="model_output",
                        model_processed=True,
                        metadata={
                            "umo": umo, "agent": agent_name, "turn_id": turn.id,
                            "agent_messages": result.metadata.get("agent_messages", []),
                        },
                    ))

    async def flush_persistence(self) -> None:
        """等待所有已提交的 Agent 会话持久化任务完成（测试/优雅关闭）。"""
        if self._persistence_tasks:
            await asyncio.gather(*list(self._persistence_tasks), return_exceptions=True)

    # -- 消息路由（message.received → 裁决 → 开 turn） -----------------------------------

    async def _on_message(self, event: Any) -> None:
        payload = dict(getattr(event, "payload", None) or {})
        if not isinstance(payload, Mapping):
            return
        umo = str(payload.get("unified_msg_origin")
                  or getattr(event, "correlation_id", "") or "default")
        agent_name = str(payload.get("agent") or self.default_agent)
        signals = self._signals_from_payload(payload)
        decision: ArbitrationResult = arbitrate(signals, self.policy)
        self._publish_bus("agent.arbitration", {
            "umo": umo, "agent": agent_name, "action": decision.action,
            "score": decision.score, "reasons": list(decision.reasons),
            "policy_version": decision.policy_version,
        }, correlation_id=str(getattr(event, "correlation_id", "") or ""))
        if not decision.should_reply:
            return  # 沉默/defer：不开 turn（裁决理由已发总线可审计）
        agent_input = AgentInput(
            event_view=payload,
            permissions={"role": str(payload.get("role") or "member")},  # 宿主注入，不解析文本
            tools=payload.get("plugin_tools") if isinstance(payload.get("plugin_tools"), Mapping) else None,
            skills=tuple(payload.get("plugin_skills") or ()),
            streaming=payload.get("streaming"),
            send_to_user=bool(payload.get("send_to_user", True)),
        )
        try:
            turn = await self.run_turn(umo, agent_input, agent_name=agent_name)
        except Exception as exc:  # noqa: BLE001 - 开 turn 失败落总线错误事件，不炸总线
            self._publish_bus("agent.turn.error", {
                "umo": umo, "agent": agent_name, "error": str(exc),
            }, correlation_id=str(getattr(event, "correlation_id", "") or ""))
            return
        self._publish_bus("agent.turn.started", {
            "umo": umo, "agent": agent_name, "turn_id": turn.id,
        }, correlation_id=str(getattr(event, "correlation_id", "") or ""))
        task = asyncio.ensure_future(self._watch_turn(turn, umo, agent_name,
                                                     str(getattr(event, "correlation_id", "") or "")))
        self._bg_tasks.append(task)
        task.add_done_callback(lambda t: self._forget_task(t))

    async def _watch_turn(self, turn: AgentTurn, umo: str, agent_name: str,
                          correlation_id: str) -> None:
        """turn 终态 → agent.turn.finished 上总线（fusion 订阅点）。"""
        try:
            result = await turn.result()
        except Exception as exc:  # noqa: BLE001
            result = None
            self._publish_bus("agent.turn.error", {
                "umo": umo, "agent": agent_name, "turn_id": turn.id, "error": str(exc),
            }, correlation_id=correlation_id)
            return
        payload: Dict[str, Any] = {
            "umo": umo, "agent": agent_name, "turn_id": turn.id,
            "status": result.status.value, "content": list(result.content),
            "usage": dict(result.usage), "error_kind": result.error_kind,
            "error": result.error, "reason": result.reason,
        }
        self._publish_bus("agent.turn.finished", payload, correlation_id=correlation_id)

    # -- 信号提取与总线发布 ---------------------------------------------------------------

    @staticmethod
    def _signals_from_payload(payload: Mapping[str, Any]) -> BehaviorSignals:
        """事件 payload → 裁决信号（首版映射；未覆盖字段走默认值，不猜）。"""
        message = str(payload.get("message_str") or payload.get("text") or "")
        named = bool(payload.get("named")) or ("@" in message)
        return BehaviorSignals(
            named=named,
            info_length=len(_WS_RE.sub("", message)),
            relation=str(payload.get("relation") or "普通"),
            activity=str(payload.get("activity") or ""),
            health=str(payload.get("health") or ""),
            depressed=bool(payload.get("depressed")),
            timing_ok=bool(payload.get("timing_ok", True)),
            interruption=bool(payload.get("interruption")),
            repetition=bool(payload.get("repetition")),
            conflict=bool(payload.get("conflict")),
            fatigue=float(payload.get("fatigue") or 0.0),
            context_mismatch=bool(payload.get("context_mismatch")),
        )

    def _publish_bus(self, event_type: str, payload: Dict[str, Any], *,
                     correlation_id: str = "") -> None:
        if self.events is None:
            return
        try:
            self.events.publish(event_type, payload, source="agent_hub",
                                correlation_id=correlation_id)
        except Exception:  # noqa: BLE001 - 总线故障不反噬 agent 主链
            pass

    # -- 观测 ---------------------------------------------------------------------------

    def sessions(self) -> Dict[str, AgentSession]:
        return dict(self._sessions)

    def stats(self) -> Dict[str, Any]:
        return {
            "specs": sorted(self._specs), "runtimes": sorted(self._runtimes),
            "sessions": sorted(self._sessions),
            "plugin_tool_count": len(self._plugin_tool_names),
            "mcp_statuses": self.mcp.statuses() if self.mcp is not None else {},
        }


__all__ = ["AgentHub"]