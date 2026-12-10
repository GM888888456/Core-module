# -*- coding: utf-8 -*-
"""Agent 执行层：ToolLoopAgentRunner + NexoraAgentRuntime。

对齐 AstrBot（参照 /tmp/astrbot-recon/AstrBot/astrbot/core/agent/）：

- ``BaseAgentRunner``（runners/base.py）：状态机 IDLE/RUNNING/DONE/ERROR，
  抽象 reset / step / step_until_done(max_step) / done / get_final_llm_resp；
- ``ToolLoopAgentRunner``（runners/tool_loop_agent_runner.py）：标准 LLM
  工具循环——请求组装、工具结果物化（大结果截断，AstrBot 为落盘）、
  steering 中断、provider fallback 重试、tool_choice 控制；
- ``AstrAgentRuntime``（astr_agent_runtime/runtime.py）：会话注册表
  ``_sessions: dict[(umo, runtime), AgentSession]``。

NEXORA 化（首版范围，规格风险 §5.2）：

- LLM 调用经**可注入 callable**（``llm_call(messages, tool_schemas)``）或
  ProviderRouter 路由（``provider_getter`` 注入 provider 获取）——纯逻辑层，
  无网络硬依赖；两者皆无时 step() 报 provider_unavailable（优雅失败）；
- 工具结果物化首版 = 截断（``TOOL_RESULT_TRUNCATE``），不落盘；
- computer-use / subagents / delegated session 标记为后续里程碑，不实现；
- TurnResult.error_kind 沿用 tool_registry.ERROR_KINDS 口径，扩展一个
  ``max_steps_exceeded``（步数触顶，ERROR_KINDS 无同义项，显式扩展并记录）。
"""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from enum import Enum
from typing import Any, AsyncGenerator, Callable, Dict, List, Mapping, Optional, Tuple

from ..tool_registry import ToolExecutor, ToolRegistry, ToolResult, classify_error
from .agent_runtime import (
    AgentInput,
    AgentRuntime,
    AgentSession,
    AgentTurn,
    TurnResult,
    TurnStatus,
)
from .agent_spec import AgentSpec
from .agent_toolset import ToolSetAdapter

#: 工具循环状态机（对齐 AstrBot BaseAgentRunner.AgentState）
RUNNER_STATE_IDLE = "idle"
RUNNER_STATE_RUNNING = "running"
RUNNER_STATE_DONE = "done"
RUNNER_STATE_ERROR = "error"

_ALLOWED_RUNNER_TRANSITIONS: Dict[str, Tuple[str, ...]] = {
    RUNNER_STATE_IDLE: (RUNNER_STATE_RUNNING,),
    RUNNER_STATE_RUNNING: (RUNNER_STATE_DONE, RUNNER_STATE_ERROR),
    RUNNER_STATE_DONE: (),
    RUNNER_STATE_ERROR: (),
}

#: ERROR_KINDS 之外的显式扩展口径（步数触顶）
ERROR_KIND_MAX_STEPS = "max_steps_exceeded"

#: 工具结果物化截断阈值（AstrBot _materialize_large_tool_result 的截断版）
TOOL_RESULT_TRUNCATE = 8000


class RunnerState(str, Enum):
    """runner 状态机（behavior_policy 风格显式迁移）。"""

    IDLE = RUNNER_STATE_IDLE
    RUNNING = RUNNER_STATE_RUNNING
    DONE = RUNNER_STATE_DONE
    ERROR = RUNNER_STATE_ERROR


class RunnerError(RuntimeError):
    """工具循环错误（带 error_kind 分类，沿用 ERROR_KINDS 口径 + 扩展位）。"""

    def __init__(self, message: str, kind: str = "unknown") -> None:
        super().__init__(message)
        self.kind = kind


# ---------------------------------------------------------------------------
# ToolLoopAgentRunner
# ---------------------------------------------------------------------------


class ToolLoopAgentRunner:
    """LLM 工具循环。消费 ProviderRouter（选模型）+ ToolSetAdapter/ToolExecutor（工具）。

    用法::

        runner = ToolLoopAgentRunner(spec=spec, tools=toolset, llm_call=fake_llm)
        await runner.reset(event_view)
        async for step in runner.step_until_done():
            ...  # step 为事件字典（llm_response / tool_steps / final / stopped）
        runner.get_final_response()

    事件同时发往 ``turn.emit``（如绑定）与 ``events`` 总线（``agent.*``/
    ``llm.*``/``tool.*`` 类型，与 plugin_system._astrbot_event_to_bus_type
    命名对齐：llm.request / llm.response / tool.use / tool.result）。
    """

    def __init__(
        self,
        *,
        spec: AgentSpec,
        tools: ToolSetAdapter,
        router: Any = None,               # ProviderRouter（model_router）或同构对象
        executor: Optional[ToolExecutor] = None,
        events: Any = None,               # EventBus（terminal）或 None
        provider_getter: Optional[Callable[[str], Any]] = None,
        llm_call: Optional[Callable[..., Any]] = None,
        compressor: Optional[Callable[[List[Dict[str, Any]]], Any]] = None,
        context_builder: Optional[Callable[[List[Dict[str, Any]]], Any]] = None,
        turn: Optional[AgentTurn] = None,
    ) -> None:
        self.spec = spec
        self.tools = tools
        self.router = router
        self.executor = executor or ToolExecutor(
            tools.registry, default_timeout=float(spec.tool_call_timeout_s or 30.0))
        self.events = events
        self._provider_getter = provider_getter
        self._llm_call = llm_call
        self._compressor = compressor
        self._context_builder = context_builder
        self.turn = turn
        self._messages: List[Dict[str, Any]] = []
        self._event_view: Dict[str, Any] = {}
        self._state = RunnerState.IDLE
        self._final: Optional[Dict[str, Any]] = None
        self._last_error: Optional[RunnerError] = None
        self._steps = 0
        self._usage: Dict[str, Any] = {}

    # -- 状态机 ------------------------------------------------------------------

    @property
    def state(self) -> RunnerState:
        return self._state

    @property
    def last_error(self) -> Optional[RunnerError]:
        return self._last_error

    def done(self) -> bool:
        """对齐 AstrBot BaseAgentRunner.done()：终态即 done。"""
        return self._state in (RunnerState.DONE, RunnerState.ERROR)

    def get_final_response(self) -> Optional[Dict[str, Any]]:
        """对齐 AstrBot get_final_llm_resp()：最终回复 {"content","usage","steps"}。"""
        return self._final

    def _transition(self, new_state: RunnerState) -> None:
        allowed = _ALLOWED_RUNNER_TRANSITIONS.get(self._state.value, ())
        if new_state.value not in allowed:
            raise RunnerError(
                "illegal runner state transition: %s → %s" % (self._state.value, new_state.value),
                kind="unknown")
        self._state = new_state

    # -- 钩子（best-effort：异常不崩循环） ------------------------------------------

    def _hook(self, name: str, *args: Any) -> None:
        hooks = self.spec.run_hooks
        fn = getattr(hooks, name, None) if hooks is not None else None
        if not callable(fn):
            return
        try:
            fn(*args)
        except Exception:  # noqa: BLE001 - 钩子失败只记录，不中断工具循环
            pass

    def _emit(self, event_type: str, bus_type: str = "", **payload: Any) -> None:
        """turn 事件日志 + EventBus 双发（bus_type 空 = 不发总线）。"""
        if self.turn is not None and not self.turn.finished:
            try:
                self.turn.emit(event_type, **payload)
            except RuntimeError:
                pass  # 终态后禁 emit：丢弃而非崩循环
        if self.events is not None and bus_type:
            try:
                self.events.publish(bus_type, payload, source="agent_runner")
            except Exception:  # noqa: BLE001 - 总线失败不中断循环
                pass

    # -- 循环主体 ------------------------------------------------------------------

    async def reset(self, event_view: Mapping[str, Any], **kwargs: Any) -> None:
        """开启新一轮：组装初始消息（system 指令 + 用户输入），状态 → RUNNING。"""
        if self._state == RunnerState.RUNNING:
            raise RunnerError("runner already running", kind="unknown")
        self._state = RunnerState.IDLE  # 允许从 DONE/ERROR 重开（对齐 AstrBot reset）
        self._messages = []
        self._event_view = dict(event_view or {})
        self._steps = 0
        self._final = None
        self._last_error = None
        self._usage = {}
        if self.spec.instructions:
            self._messages.append({"role": "system", "content": self.spec.instructions})
        # 会话历史由 NexoraAgentSession 提供；保留系统指令在最前，并只接受
        # role/content 字符串，避免把宿主内部字段或不可信对象透传给模型。
        prior = kwargs.get("history")
        if isinstance(prior, list):
            for item in prior:
                if not isinstance(item, Mapping):
                    continue
                role = str(item.get("role") or "")
                content = item.get("content")
                if role not in ("user", "assistant", "tool") or not isinstance(content, str):
                    continue
                message: Dict[str, Any] = {"role": role, "content": content}
                if role == "assistant" and isinstance(item.get("tool_calls"), list):
                    message["tool_calls"] = [
                        dict(call) for call in item["tool_calls"]
                        if isinstance(call, Mapping)
                    ]
                if role == "tool":
                    call_id = item.get("tool_call_id")
                    name = item.get("name")
                    if isinstance(call_id, str):
                        message["tool_call_id"] = call_id
                    if isinstance(name, str):
                        message["name"] = name
                if content or message.get("tool_calls"):
                    self._messages.append(message)
        text = str(self._event_view.get("message_str") or self._event_view.get("text") or "")
        if text:
            self._messages.append({"role": "user", "content": text})
        self._transition(RunnerState.RUNNING)
        self._hook("on_begin", self.spec, self.turn)

    async def step(self) -> AsyncGenerator[Dict[str, Any], None]:
        """单步：一次 LLM 请求 +（如有）工具调用执行。yield 步事件字典。"""
        if self._state != RunnerState.RUNNING:
            raise RunnerError("runner not running (state=%s)" % self._state.value, kind="unknown")
        self._steps += 1
        max_steps = int(self.spec.max_steps or 0)
        if max_steps and self._steps > max_steps:
            err = RunnerError("max_steps exceeded: %d" % max_steps, kind=ERROR_KIND_MAX_STEPS)
            self._last_error = err
            self._emit("max_steps.exceeded", "agent.turn.error", steps=self._steps,
                       max_steps=max_steps, error=str(err))
            self._transition(RunnerState.ERROR)
            raise err

        # ContextEngine 是正式上下文预算入口；仅在未装配时使用旧压缩兜底。
        if self._context_builder is None:
            self._messages = await self._apply_compression(self._messages)

        # steering：运行中追加的输入并入对话（AstrBot steering 中断同位）
        if self.turn is not None:
            for steer_input in self.turn.consume_steers():
                text = str((steer_input.event_view or {}).get("message_str")
                           or (steer_input.event_view or {}).get("text") or "")
                if text:
                    self._messages.append({"role": "user", "content": text})
                    self._emit("input.steered", "agent.turn.steered", text=text)

        # 协作停止：步间检查（AstrBot steering 中断同位）
        if self.turn is not None and self.turn.stop_requested:
            self._emit("tool.progress", "agent.turn.stopping", reason="stop requested")
            self._transition(RunnerState.DONE)
            yield {"type": "stopped", "reason": "stop requested", "steps": self._steps}
            return

        self._hook("on_llm_request", list(self._messages))
        self._emit("request.started", "llm.request", step=self._steps,
                   messages=len(self._messages))
        try:
            request_messages = list(self._messages)
            if self._context_builder is not None:
                built = self._context_builder(request_messages)
                if asyncio.iscoroutine(built) or isinstance(built, asyncio.Future):
                    built = await built
                if not isinstance(built, list) or not built:
                    raise RunnerError("ContextEngine returned an empty/invalid provider payload",
                                      kind="context_build_failed")
                request_messages = built
            response = await self._call_llm(request_messages)
        except Exception as exc:  # noqa: BLE001
            kind = getattr(exc, "kind", "") or classify_error(exc)
            err = RunnerError(str(exc), kind=kind)
            self._last_error = err
            self._emit("error", "agent.turn.error", error_kind=kind, error=str(exc))
            self._transition(RunnerState.ERROR)
            raise err from exc

        content = str(response.get("content") or "")
        tool_calls = list(response.get("tool_calls") or [])
        usage = dict(response.get("usage") or {})
        if usage:
            self._usage = {**self._usage, **usage}
            self._emit("usage.updated", "agent.turn.usage", usage=self._usage)
        self._emit("request.finished", "llm.response", step=self._steps,
                   has_tool_calls=bool(tool_calls), usage=usage)
        self._hook("on_llm_response", response)

        if content or tool_calls:
            # 有工具调用时 assistant 消息必落（携带 tool_calls）——保持
            # assistant.tool_calls → tool 响应配对形态（严格 provider 要求）
            assistant_msg: Dict[str, Any] = {"role": "assistant", "content": content}
            if tool_calls:
                assistant_msg["tool_calls"] = tool_calls
            self._messages.append(assistant_msg)

        if not tool_calls:
            # 无工具调用 → 终态：最终回复
            self._final = {"content": content, "usage": dict(self._usage), "steps": self._steps}
            self._transition(RunnerState.DONE)
            self._hook("on_done", self.spec, self._final)
            yield {"type": "final", "content": content, "steps": self._steps}
            return

        # 有工具调用 → 逐个执行（ToolExecutor 超时 + 错误分类），结果回灌对话
        results: List[Dict[str, Any]] = []
        for tc in tool_calls:
            name = str(tc.get("name") or "")
            args = tc.get("arguments")
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except (json.JSONDecodeError, ValueError):
                    args = None
            call_id = str(tc.get("id") or "")
            if not name:
                result = ToolResult(ok=False, tool=name, error_kind="invalid_args",
                                    error="tool call without name")
            elif not isinstance(args, dict):
                result = ToolResult(ok=False, tool=name, error_kind="invalid_args",
                                    error="tool arguments not a JSON object")
            else:
                self._emit("tool.started", "tool.use", tool=name, args=args, call_id=call_id)
                result = await self.executor.execute(name, self._event_view, **args)
                if result.ok:
                    self._emit("tool.finished", "tool.result", tool=name, call_id=call_id,
                               elapsed_s=round(result.elapsed_s, 3))
                else:
                    # AstrBot ToolRejected 同位：被拒/失败工具进日志不进对话真值
                    self._emit("tool.rejected", "tool.result", tool=name, call_id=call_id,
                               error_kind=result.error_kind, error=result.error)
            self._hook("on_tool_call", self.spec, name, args, result.to_dict())
            content_text = self._materialize(result)
            self._messages.append({
                "role": "tool", "tool_call_id": call_id, "name": name,
                "content": content_text,
            })
            results.append({"tool": name, "ok": result.ok, "error_kind": result.error_kind})
        yield {"type": "tool_steps", "results": results, "steps": self._steps}

    async def step_until_done(self, max_steps: Optional[int] = None) -> AsyncGenerator[Dict[str, Any], None]:
        """循环至终态或步数上限（对齐 AstrBot step_until_done(max_step)）。

        错误路径（LLM 失败/步数触顶）由 step() 直接抛 RunnerError 传播。
        """
        limit = int(max_steps or self.spec.max_steps or 0)
        while not self.done():
            async for chunk in self.step():
                yield chunk

    # -- LLM 调用与归一 ----------------------------------------------------------------

    async def _call_llm(self, messages: List[Dict[str, Any]]) -> Dict[str, Any]:
        """一次 LLM 请求：注入 callable 优先；否则经 ProviderRouter 路由。"""
        schemas = self.tools.openai_schema()
        if self._llm_call is not None:
            return self._normalize_response(
                await self._llm_call(list(messages), schemas))
        if self.router is None:
            raise RunnerError(
                "no llm_call/provider configured for agent runner (纯逻辑层降级：未注入模型通道)",
                kind="provider_unavailable")

        async def getter(provider_id: str) -> Any:
            if self._provider_getter is None:
                return None
            got = self._provider_getter(provider_id)
            if asyncio.iscoroutine(got) or isinstance(got, asyncio.Future):
                got = await got
            return got

        provider, reason = await self.router.pick(None, "chat", getter)
        if provider is None and self._provider_getter is not None:
            # 未配置辅助 chat Provider（或辅助链不可用）时，回退宿主注入的主模型。
            # ProviderRouter 的 reason 明确约定「走主模型」；不能把 None 当成终止错误。
            provider = await getter("")
        if provider is None:
            raise RunnerError("no provider available: %s" % reason, kind="provider_unavailable")
        return self._normalize_response(await self._chat_with_provider(provider, messages, schemas))

    @staticmethod
    async def _chat_with_provider(provider: Any, messages: List[Dict[str, Any]],
                                  schemas: List[Dict[str, Any]]) -> Any:
        """duck-typed provider 调用（agent_chat > text_chat > chat > generate）。"""
        for method_name in ("agent_chat", "text_chat", "chat", "generate"):
            fn = getattr(provider, method_name, None)
            if not callable(fn):
                continue
            try:
                return await fn(messages=messages, tools=schemas)
            except TypeError:
                # 签名不含 tools 关键字 → 退一步只传 messages
                try:
                    return await fn(messages)
                except Exception:  # noqa: BLE001
                    continue
        raise RunnerError(
            "provider exposes no callable chat method (agent_chat/text_chat/chat/generate)",
            kind="capability_not_supported")

    @staticmethod
    def _normalize_response(resp: Any) -> Dict[str, Any]:
        """LLM 响应归一：{"content", "tool_calls", "usage", "finish_reason"}。

        接受 dict（openai 形态）或对象属性形态（AstrBot LLMResponse 同构）。
        tool_calls 条目归一为 {"name", "arguments"(dict), "id"}。
        """
        if isinstance(resp, Mapping):
            content = resp.get("content") or resp.get("text") or resp.get("completion_text") or ""
            raw_calls = resp.get("tool_calls") or []
            usage = dict(resp.get("usage") or {})
            finish_reason = str(resp.get("finish_reason") or "")
        else:
            content = (getattr(resp, "completion_text", None)
                       or getattr(resp, "text", None)
                       or getattr(resp, "content", None) or "")
            raw_calls = list(getattr(resp, "tool_calls", None) or [])
            usage = dict(getattr(resp, "usage", None) or {})
            finish_reason = str(getattr(resp, "finish_reason", "") or "")

        calls: List[Dict[str, Any]] = []
        for raw in raw_calls:
            if isinstance(raw, Mapping):
                fn = raw.get("function") if isinstance(raw.get("function"), Mapping) else raw
                name = str(fn.get("name") or "")
                args = fn.get("arguments", fn.get("args", {}))
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except (json.JSONDecodeError, ValueError):
                        pass  # 保留原串：step() 里按 invalid_args 处理
                calls.append({"name": name, "arguments": args,
                              "id": str(raw.get("id") or fn.get("id") or "")})
            else:
                name = str(getattr(raw, "name", "") or getattr(getattr(raw, "function", None), "name", "") or "")
                args = getattr(raw, "arguments", None)
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except (json.JSONDecodeError, ValueError):
                        pass
                calls.append({"name": name, "arguments": args,
                              "id": str(getattr(raw, "id", "") or "")})
        return {"content": str(content or ""), "tool_calls": calls,
                "usage": usage, "finish_reason": finish_reason}

    # -- 压缩钩子与结果物化 ---------------------------------------------------------------

    async def _apply_compression(self, messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """上下文压缩钩子（AgentSpec.compression 消费点）。

        触发条件：``max_messages`` > 0 且消息数超限（首版无分词器，按条数）；
        - ``truncate``（默认）：保留首条（system）+ 最近 keep_recent_ratio 比例；
        - ``llm_compress``：委派注入的 ``compressor`` callable，未注入时退化为
          truncate（显式降级，不猜）。
        """
        cfg = dict(self.spec.compression or {})
        threshold = int(cfg.get("max_messages") or 0)
        if threshold <= 0 or len(messages) <= threshold:
            return messages
        strategy = str(cfg.get("overflow_strategy") or "truncate")
        if strategy == "llm_compress" and callable(self._compressor):
            compressed = self._compressor(list(messages))
            if asyncio.iscoroutine(compressed) or isinstance(compressed, asyncio.Future):
                compressed = await compressed
            if isinstance(compressed, list):
                return compressed
            return self._truncate(messages, cfg)
        return self._truncate(messages, cfg)

    @staticmethod
    def _truncate(messages: List[Dict[str, Any]], cfg: Mapping[str, Any]) -> List[Dict[str, Any]]:
        """truncate 策略：首条（system）+ 最近比例消息，中间插压缩占位。"""
        if len(messages) <= 2:
            return list(messages)
        ratio = float(cfg.get("keep_recent_ratio") or 0.15)
        keep = max(2, int(len(messages) * ratio))
        head = [messages[0]] if messages[0].get("role") == "system" else []
        body_start = len(head)
        dropped = len(messages) - len(head) - keep
        if dropped <= 0:
            return list(messages)
        tail = messages[len(messages) - keep:]
        note = {"role": "system",
                "content": "[上下文压缩：更早的 %d 条消息已截断（truncate 策略）]" % dropped}
        return [*head, note, *tail] if head else [note, *tail]

    @staticmethod
    def _materialize(result: ToolResult) -> str:
        """工具结果物化（首版 = 截断；AstrBot 为落盘 + 句柄，后续里程碑）。"""
        if result.ok:
            output = result.output
            if not isinstance(output, str):
                try:
                    output = json.dumps(output, ensure_ascii=False, default=str)
                except (TypeError, ValueError):
                    output = str(output)
        else:
            output = "[tool error %s] %s" % (result.error_kind, result.error)
        if len(output) > TOOL_RESULT_TRUNCATE:
            output = output[:TOOL_RESULT_TRUNCATE] + "...[truncated]"
        return output


# ---------------------------------------------------------------------------
# NexoraAgentRuntime：NEXORA 原生运行时（首版 = 契约 + 工具循环）
# ---------------------------------------------------------------------------


class NexoraAgentRuntime(AgentRuntime):
    """NEXORA 原生 agent 运行时（对齐 AstrAgentRuntime 的会话注册表语义）。

    首版只做契约层 + ToolLoop（规格风险 §5.2：computer/subagents/delegated
    session 标记为后续里程碑）；会话键 ``(umo, runtime_name)`` 复用会话
    （对齐 AstrBot ``_sessions: dict[(umo, runtime), AgentSession]``）。
    """

    name = "nexora"

    def __init__(
        self,
        *,
        router: Any = None,
        tools: ToolRegistry,
        executor: Optional[ToolExecutor] = None,
        events: Any = None,
        provider_getter: Optional[Callable[[str], Any]] = None,
        spec_lookup: Optional[Callable[[str], Optional[AgentSpec]]] = None,
        context_builder: Optional[Callable[..., Any]] = None,
    ) -> None:
        self._router = router
        self._registry = tools
        self._executor = executor
        self._events = events
        self._provider_getter = provider_getter
        self._spec_lookup = spec_lookup or (lambda name: None)
        self._context_builder = context_builder
        self._sessions: Dict[Tuple[str, str], AgentSession] = {}

    def sessions(self) -> List[AgentSession]:
        return list(self._sessions.values())

    async def open_session(self, umo: str, *, session_id: str = "",
                           options: Optional[Dict[str, Any]] = None) -> AgentSession:
        """打开/复用会话（同 (umo, runtime) 复用，对齐 AstrBot）。"""
        key = (str(umo or ""), self.name)
        existing = self._sessions.get(key)
        if existing is not None and not existing.closed:
            return existing
        session = NexoraAgentSession(id=session_id, umo=str(umo or ""), runtime=self,
                                     options=dict(options or {}))
        self._sessions[key] = session
        return session

    def active_turn(self, umo: str) -> Optional[AgentTurn]:
        session = self._sessions.get((str(umo or ""), self.name))
        return session.active_turn if session is not None else None

    async def close(self) -> None:
        for session in list(self._sessions.values()):
            try:
                await session.close()
            except Exception:  # noqa: BLE001
                pass
        self._sessions.clear()


class NexoraAgentSession(AgentSession):
    """工具循环会话：execute_turn = 构造 runner（turn 开始快照 ToolSet）→ 跑循环。"""

    runtime_name = "nexora"

    def __init__(self, *, id: str = "", umo: str = "",
                 runtime: NexoraAgentRuntime, options: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(id=id, umo=umo)
        self._runtime = runtime
        self._options = dict(options or {})

    async def execute_turn(self, turn: AgentTurn) -> TurnResult:
        agent_name = str(self._options.get("agent") or self._options.get("agent_name")
                         or "default")
        spec = self._runtime._spec_lookup(agent_name) or AgentSpec(name=agent_name)
        # 快照语义（风险 §5.4）：turn 开始时冻结工具集，热更新不影响本 turn
        toolset = ToolSetAdapter(self._runtime._registry,
                                 names=tuple(spec.tools) if spec.tools else None)
        executor = self._runtime._executor or ToolExecutor(
            self._runtime._registry, default_timeout=float(spec.tool_call_timeout_s or 30.0))
        event_view = dict(turn.input.event_view or {}) if isinstance(turn.input.event_view, Mapping) else {}
        context_builder = None
        if self._runtime._context_builder is not None:
            async def context_builder(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
                result = self._runtime._context_builder(messages, event_view, self.id, spec)
                if asyncio.iscoroutine(result) or isinstance(result, asyncio.Future):
                    result = await result
                return result
        runner = ToolLoopAgentRunner(
            spec=spec, tools=toolset, router=self._runtime._router, executor=executor,
            events=self._runtime._events, provider_getter=self._runtime._provider_getter,
            context_builder=context_builder, turn=turn)
        # 同一会话的已完成轮次必须进入下一轮上下文；否则每次消息都像全新会话，
        # Agent 虽能执行工具循环，却无法理解用户刚才说过什么。
        prior_history: List[Dict[str, Any]] = []
        for entry in self._history:
            if entry.get("status") != TurnStatus.COMPLETED.value:
                continue
            metadata = entry.get("metadata") or {}
            stored_messages = metadata.get("agent_messages") if isinstance(metadata, Mapping) else None
            if isinstance(stored_messages, list) and stored_messages:
                for message in stored_messages:
                    if not isinstance(message, Mapping):
                        continue
                    role = str(message.get("role") or "")
                    if role in ("user", "assistant", "tool"):
                        prior_history.append(dict(message))
                continue
            # 兼容旧版历史：没有结构化轨迹时退回 user/assistant 文本对。
            previous_input = entry.get("input") or {}
            if isinstance(previous_input, Mapping):
                previous_text = str(previous_input.get("message_str")
                                     or previous_input.get("text") or "")
                if previous_text:
                    prior_history.append({"role": "user", "content": previous_text})
            for part in entry.get("content") or ():
                if isinstance(part, Mapping) and part.get("kind") == "text":
                    answer = str(part.get("text") or "")
                    if answer:
                        prior_history.append({"role": "assistant", "content": answer})
        await runner.reset(event_view, history=prior_history)
        try:
            async for _chunk in runner.step_until_done():
                pass
        except RunnerError as exc:
            if exc.kind == ERROR_KIND_MAX_STEPS:
                return TurnResult(status=TurnStatus.FAILED,
                                  error_kind=ERROR_KIND_MAX_STEPS, error=str(exc))
            return TurnResult(status=TurnStatus.FAILED,
                              error_kind=exc.kind or "unknown", error=str(exc))
        final = runner.get_final_response()
        if runner.state == RunnerState.DONE and final is not None:
            content = ()
            if final.get("content"):
                content = ({"kind": "text", "text": str(final["content"])},)
            # 保存完整结构化消息轨迹（assistant.tool_calls + tool results），
            # 供下一轮与持久化恢复继续使用；不把工具协议拍平成普通文本。
            return TurnResult(
                status=TurnStatus.COMPLETED,
                content=content,
                usage=dict(final.get("usage") or {}),
                metadata={"agent_messages": [dict(message) for message in runner._messages]},
            )
        if turn.stop_requested:
            return TurnResult(status=TurnStatus.CANCELLED, reason="stop requested")
        return TurnResult(status=TurnStatus.FAILED, error_kind=ERROR_KIND_MAX_STEPS,
                          error="tool loop ended without final response")


__all__ = [
    "RunnerState", "RunnerError", "ToolLoopAgentRunner", "NexoraAgentRuntime",
    "NexoraAgentSession", "ERROR_KIND_MAX_STEPS", "TOOL_RESULT_TRUNCATE",
]