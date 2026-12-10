# -*- coding: utf-8 -*-
"""Agent 运行时契约层（对齐 AstrBot core/agent/runtime.py 598 行骨架）。

AstrBot 事实结构（参照 /tmp/astrbot-recon/AstrBot/astrbot/core/agent/runtime.py）：

- ``AgentRuntime(ABC)``：normalize_config / referenced_config_ids /
  active_turn(umo) / open_session(umo, session_id, options, input) / close；
- ``AgentSession(ABC)``：**一会话 = 一条串行执行链**；run_turn(input, admit)
  排队 + 执行锁 + TurnStarted/TurnFinished 事件发射；抽象 execute_turn(turn)；
  steer_turn / cancel_turn / request_stop_turn；history() 只读快照；
  SessionState（IDLE/QUEUED/RUNNING/CLOSED）；
- ``AgentTurn``：**可回放事件日志**（emit() 写入、events() 异步迭代、
  result() shield 等待）；request_stop/cancel/follow_up/steer；
  终态事件后禁止再 emit；
- ``AgentInput``：event + permissions（显式随输入传递、不跨调用共享）+
  content + plugin_tools/plugin_skills（插件能力随输入注入）+ streaming +
  send_to_user。

NEXORA 化：事件载荷用轻量 dataclass（AgentTurnEvent）替代 pydantic 模型族；
InputReceipt 用 dict 回执替代持久化确认对象（首版）；任务持强引用防 GC
（AstrBot 同思路）。错误分类沿用 tool_registry.classify_error 口径。

纪律：本模块零第三方依赖、不 import AstrBot；具体执行在 agent_runner.py。
"""
from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, AsyncIterator, Callable, Dict, List, Mapping, Optional

from ..tool_registry import classify_error

#: turn 事件类型口径（对齐 AstrBot RuntimeEvent 载荷族；emit 不强制校验，
#: 此处为文档 + 订阅方约定，fusion 侧可按前缀 agent.turn.* 订阅）。
TURN_EVENT_TYPES = (
    "turn.started", "turn.prepared", "output.ready", "reasoning.delta",
    "text.delta", "tool.started", "tool.progress", "tool.finished",
    "tool.rejected", "request.started", "request.finished", "usage.updated",
    "turn.finished", "error",
    # NEXORA 扩展（AstrBot 无同名人，语义自明）：
    "input.steered",       # steer 的输入已并入运行中对话
    "max_steps.exceeded",  # 工具循环步数触顶
)


class TurnStatus(str, Enum):
    """turn 终态（对齐 AstrBot TurnResult.status 语义子集）。"""

    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    SKIPPED = "skipped"


class SessionState(str, Enum):
    """会话状态机（对齐 AstrBot SessionState）。"""

    IDLE = "idle"
    QUEUED = "queued"
    RUNNING = "running"
    CLOSED = "closed"


# ---------------------------------------------------------------------------
# 输入 / 事件 / 结果
# ---------------------------------------------------------------------------


@dataclass
class AgentInput:
    """一次输入。对齐 AstrBot AgentInput；permissions 显式随输入传递、
    不跨调用共享（from_event 防「消息文本自封 admin」的提权路径由宿主侧
    保证：role 只认宿主注入的 payload 字段，不解析消息内容）。"""

    event_view: Mapping[str, Any] = field(default_factory=dict)  # 消息视图（PluginEventView 同形状）
    permissions: Mapping[str, Any] = field(default_factory=dict)  # {"role": "member"|"admin"}
    tools: Optional[Mapping[str, Any]] = None   # 插件/会话级工具贡献（随输入注入）
    skills: tuple = ()
    streaming: Optional[bool] = None
    send_to_user: bool = True


@dataclass
class AgentTurnEvent:
    """turn 事件载荷（对齐 AstrBot RuntimeEvent 族，NEXORA 用轻量 dataclass）。

    type 取值见 TURN_EVENT_TYPES；deep-copy 防可变共享由 payload 组装方负责
    （首版约定：payload 值必须可 JSON 化或不可变）。
    """

    event_id: str
    type: str
    turn_id: str
    created_at: float
    payload: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event_id": self.event_id, "type": self.type, "turn_id": self.turn_id,
            "created_at": self.created_at, "payload": dict(self.payload),
        }


@dataclass
class TurnResult:
    """turn 执行结果。error_kind 沿用 tool_registry.ERROR_KINDS 口径
    （runner 扩展口径 max_steps_exceeded 除外，见 agent_runner）。"""

    status: TurnStatus = TurnStatus.COMPLETED
    content: tuple = ()          # 输出组件（首版：{"kind": "text", "text": ...} dict）
    usage: Dict[str, Any] = field(default_factory=dict)
    error_kind: str = ""
    error: str = ""
    reason: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "status": self.status.value, "content": list(self.content),
            "usage": dict(self.usage), "error_kind": self.error_kind,
            "error": self.error[:300], "reason": self.reason,
            "metadata": dict(self.metadata),
        }


# ---------------------------------------------------------------------------
# AgentTurn：可回放事件日志 + 单一执行句柄
# ---------------------------------------------------------------------------


class AgentTurn:
    """一次执行的句柄：可回放事件日志 + 单一执行任务（对齐 AstrBot AgentTurn）。

    - ``emit()`` 写入日志并推给活跃迭代器；**终态事件（turn.finished）后
      禁止再 emit**（对齐 AstrBot「终态后禁 emit」，违反抛 RuntimeError）；
    - ``events()`` 先回放已发布事件、再续流新事件（单消费者语义，首版）；
    - ``result()`` shield 等待——外部取消不破坏内部等待；
    - ``steer()`` 运行中追加输入，返回 dict 回执（InputReceipt 首版形态）
      或 None（turn 不在运行）。
    """

    def __init__(self, session: "AgentSession", input: AgentInput) -> None:
        self.id: str = "turn-" + uuid.uuid4().hex[:12]
        self.session = session
        self.input = input
        self.stop_requested = False
        self._events: List[AgentTurnEvent] = []
        self._watchers: List[asyncio.Queue] = []
        self._steers: List[AgentInput] = []
        self._result: Optional[TurnResult] = None
        self._finished = False
        self._cancel_requested = False
        self._result_event: Optional[asyncio.Event] = None
        self._task: Optional[asyncio.Task] = None

    # -- 事件发布/回放 ------------------------------------------------------

    def emit(self, event_type: str, **payload: Any) -> AgentTurnEvent:
        """写入事件日志并推给活跃迭代器；终态后禁止再 emit。"""
        if self._finished:
            raise RuntimeError("turn %s already finished; emit forbidden" % self.id)
        ev = AgentTurnEvent(
            event_id="tev-" + uuid.uuid4().hex[:12],
            type=str(event_type), turn_id=self.id, created_at=time.time(),
            payload=dict(payload),
        )
        self._events.append(ev)
        for q in list(self._watchers):
            try:
                q.put_nowait(ev)
            except asyncio.QueueFull:  # pragma: no cover - 防御位
                pass
        return ev

    async def events(self) -> AsyncIterator[AgentTurnEvent]:
        """异步迭代全部事件：先回放已发布、再续流新事件（含终态哨兵收尾）。"""
        q: asyncio.Queue = asyncio.Queue()
        self._watchers.append(q)
        seen: set = set()
        try:
            while True:
                # 先冲刷日志（含 emit 与入队之间的竞态窗口）
                progressed = True
                while progressed:
                    progressed = False
                    for ev in list(self._events):
                        if ev.event_id not in seen:
                            seen.add(ev.event_id)
                            yield ev
                            progressed = True
                if self._finished and q.empty():
                    return
                item = await q.get()
                if item is None:
                    # 终态哨兵：最后再冲刷一次日志兜底
                    for ev in list(self._events):
                        if ev.event_id not in seen:
                            seen.add(ev.event_id)
                            yield ev
                    return
                if item.event_id not in seen:
                    seen.add(item.event_id)
                    yield item
        finally:
            if q in self._watchers:
                self._watchers.remove(q)

    # -- 结果等待 -----------------------------------------------------------

    async def result(self) -> TurnResult:
        """等待终态结果；shield——外部取消不传播到内部等待。"""
        if self._result_event is None:
            self._result_event = asyncio.Event()
        if self._finished:
            return self._result  # type: ignore[return-value]
        await asyncio.shield(self._result_event.wait())
        return self._result  # type: ignore[return-value]

    @property
    def finished(self) -> bool:
        return self._finished

    # -- 停止/取消/追加输入 ---------------------------------------------------

    def request_stop(self) -> None:
        """请求停止（协作式：runner 在步间检查 stop_requested）。"""
        self.stop_requested = True

    async def cancel(self) -> None:
        """取消执行：先置停止标志，再取消底层任务；任务未启动时直接落终态。"""
        self.request_stop()
        self._cancel_requested = True
        task = self._task
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        if not self._finished:
            self._finish(TurnResult(status=TurnStatus.CANCELLED, reason="cancelled before execution"))

    def steer(self, input: AgentInput) -> Optional[Dict[str, Any]]:
        """运行中追加输入；返回 dict 回执（InputReceipt 首版形态）或 None。"""
        session = self.session
        if session is None or session.state != SessionState.RUNNING or session.active_turn is not self:
            return None
        self._steers.append(input)
        return {"accepted": True, "turn_id": self.id, "steer_seq": len(self._steers),
                "consumed": False}

    def consume_steers(self) -> List[AgentInput]:
        """runner 步间消费 steer 输入（排空）。"""
        out = list(self._steers)
        self._steers.clear()
        return out

    def follow_up(self, input: AgentInput) -> "AgentTurn":
        """在本会话排队下一个 turn（串行链语义：当前 turn 之后执行）。"""
        return self.session.schedule_follow_up(input)

    # -- 内部：终态落定（AgentSession._chain 专用） ---------------------------

    def _finish(self, result: TurnResult) -> None:
        if self._finished:
            return
        self._result = result
        # 终态事件本身允许 emit（先于置位）；此后禁止
        self.emit("turn.finished", status=result.status.value,
                  reason=result.reason, error_kind=result.error_kind)
        self._finished = True
        if self._result_event is None:
            self._result_event = asyncio.Event()
            self._result_event.set()
        else:
            self._result_event.set()
        for q in list(self._watchers):
            try:
                q.put_nowait(None)
            except asyncio.QueueFull:  # pragma: no cover
                pass


# ---------------------------------------------------------------------------
# AgentSession：一会话 = 一条串行执行链
# ---------------------------------------------------------------------------


class AgentSession:
    """一个会话 = 一条串行执行链（对齐 AstrBot AgentSession）。

    run_turn 立即返回 turn 句柄（任务后台排队执行，强引用防 GC——AstrBot
    同思路）；执行锁保证同会话 turn 严格串行；execute_turn 由子类实现。
    """

    runtime_name: str = "nexora"

    def __init__(self, *, id: str = "", umo: str = "") -> None:
        self.id: str = id or "sess-" + uuid.uuid4().hex[:12]
        self.umo: str = str(umo or "")
        self._state: SessionState = SessionState.IDLE
        self._lock = asyncio.Lock()
        self._history: List[Dict[str, Any]] = []
        self._active_turn: Optional[AgentTurn] = None
        self._closed = False
        self._tasks: List[asyncio.Task] = []  # 强引用防 GC（对齐 AstrBot）

    # -- 观测 ------------------------------------------------------------------

    @property
    def state(self) -> SessionState:
        return self._state

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def active_turn(self) -> Optional[AgentTurn]:
        return self._active_turn

    def pending_turn_count(self) -> int:
        """排队中（未开始执行）的 turn 数。"""
        return max(0, len(self._tasks) - (1 if self._state == SessionState.RUNNING else 0))

    # -- 执行链 ----------------------------------------------------------------

    async def run_turn(self, input: AgentInput, *,
                       admit: Optional[Callable[[AgentInput], bool]] = None) -> AgentTurn:
        """排队一个 turn 并立即返回句柄（对齐 AstrBot run_turn(input, admit)）。

        admit 拒绝 → 直接落 SKIPPED 终态（不执行、不占执行锁）。
        """
        if self._closed:
            raise RuntimeError("session %s closed" % self.id)
        turn = AgentTurn(self, input)
        if admit is not None and not admit(input):
            turn._finish(TurnResult(status=TurnStatus.SKIPPED, reason="admit rejected"))
            return turn
        if self._state == SessionState.IDLE:
            self._state = SessionState.QUEUED
        task = asyncio.ensure_future(self._chain(turn))
        turn._task = task
        self._tasks.append(task)
        task.add_done_callback(self._forget_task)
        return turn

    def schedule_follow_up(self, input: AgentInput) -> AgentTurn:
        """follow_up 入口（run_turn 的同步别名——排队语义一致）。"""
        if self._closed:
            raise RuntimeError("session %s closed" % self.id)
        # run_turn 是协程：follow_up 经 ensure_future 排队，句柄稍后可得。
        # 为保持同步签名（对齐 AstrBot follow_up 返回 AgentTurn），
        # 这里直接构造 turn 并排入执行链（不经过 run_turn 的 admit 路径）。
        turn = AgentTurn(self, input)
        if self._state == SessionState.IDLE:
            self._state = SessionState.QUEUED
        task = asyncio.ensure_future(self._chain(turn))
        turn._task = task
        self._tasks.append(task)
        task.add_done_callback(self._forget_task)
        return turn

    def _forget_task(self, task: asyncio.Task) -> None:
        try:
            self._tasks.remove(task)
        except ValueError:
            pass

    async def _chain(self, turn: AgentTurn) -> None:
        """串行链主体：执行锁内跑 execute_turn，发射生命周期事件，落历史。

        外层 CancelledError 守卫：close() 取消排队任务（锁等待期被取消）时
        turn 也要落终态，不让 result() 悬挂。
        """
        try:
            await self._chain_locked(turn)
        except asyncio.CancelledError:
            if not turn.finished:
                turn._finish(TurnResult(status=TurnStatus.CANCELLED, reason="turn cancelled"))
            raise

    async def _chain_locked(self, turn: AgentTurn) -> None:
        async with self._lock:
            if self._closed:
                turn._finish(TurnResult(status=TurnStatus.SKIPPED, reason="session closed before execution"))
                return
            if turn._cancel_requested:
                turn._finish(TurnResult(status=TurnStatus.CANCELLED, reason="cancelled before execution"))
                return
            self._state = SessionState.RUNNING
            self._active_turn = turn
            event_view = turn.input.event_view if isinstance(turn.input.event_view, Mapping) else {}
            turn.emit("turn.started", session_id=self.id, umo=self.umo, turn_id=turn.id,
                      agent=str(event_view.get("agent", "") or ""))
            try:
                result = await self.execute_turn(turn)
                if result is None:
                    result = TurnResult(status=TurnStatus.COMPLETED)
            except asyncio.CancelledError:
                result = TurnResult(status=TurnStatus.CANCELLED, reason="turn cancelled")
            except Exception as exc:  # noqa: BLE001
                result = TurnResult(status=TurnStatus.FAILED,
                                    error_kind=classify_error(exc), error=str(exc))
            turn._finish(result)
            self._history.append(self._history_entry(turn, result))
            self._active_turn = None
            self._state = SessionState.CLOSED if self._closed else SessionState.IDLE

    def _history_entry(self, turn: AgentTurn, result: TurnResult) -> Dict[str, Any]:
        return {
            "turn_id": turn.id, "status": result.status.value,
            "input": dict(turn.input.event_view or {}) if isinstance(turn.input.event_view, Mapping) else {},
            "content": list(result.content), "usage": dict(result.usage),
            "error_kind": result.error_kind, "error": result.error,
            "reason": result.reason, "metadata": dict(result.metadata), "ts": time.time(),
        }

    async def execute_turn(self, turn: AgentTurn) -> Optional[TurnResult]:
        """子类实现：执行一个 turn（工具循环等）。返回 None 视同 COMPLETED。"""
        raise NotImplementedError

    # -- 运行中干预 ---------------------------------------------------------------

    async def cancel_turn(self, turn: AgentTurn) -> None:
        await turn.cancel()

    async def request_stop_turn(self, turn: AgentTurn) -> bool:
        turn.request_stop()
        return True

    def steer_turn(self, turn: AgentTurn, input: AgentInput) -> Optional[Dict[str, Any]]:
        return turn.steer(input)

    # -- 历史/等待/关闭 -------------------------------------------------------------

    def restore_history(self, entries: List[Mapping[str, Any]]) -> None:
        """恢复持久化的已完成 turn；仅允许在空闲且尚无历史的会话调用。"""
        if self._closed or self._state != SessionState.IDLE or self._tasks:
            raise RuntimeError("cannot restore history into an active/closed session")
        if self._history:
            return
        self._history = [dict(entry) for entry in entries if isinstance(entry, Mapping)]

    async def history(self) -> List[Dict[str, Any]]:
        """只读快照（浅拷贝列表；条目本身不深拷，首版约定）。"""
        return list(self._history)

    async def wait_for_idle(self) -> None:
        """等待执行链排空（拿放执行锁即等价于等当前链释放）。"""
        async with self._lock:
            pass

    async def close(self) -> None:
        """关闭会话：取消排队任务，拒新 turn。"""
        self._closed = True
        for task in list(self._tasks):
            task.cancel()
        if self._state != SessionState.RUNNING:
            self._state = SessionState.CLOSED


# ---------------------------------------------------------------------------
# AgentRuntime：宿主集成边界
# ---------------------------------------------------------------------------


class AgentRuntime:
    """宿主集成边界（对齐 AstrBot AgentRuntime）。实现方自持会话与历史。

    第三方 agent 运行时经 AgentHub.register_runtime(name, runtime) 注册
    （对齐 AstrBot core_lifecycle.py:73 agent_runtimes 注册点）。
    """

    name: str = "nexora"

    def normalize_config(self, config: Dict[str, Any], *, delegated: bool = False) -> Dict[str, Any]:
        """配置归一（默认实现：委托 agent.config.normalize_agent_config）。"""
        from .config import normalize_agent_config
        return normalize_agent_config(config, delegated=delegated)

    def referenced_config_ids(self, config: Dict[str, Any]) -> List[str]:
        """配置引用的模型 id（provider_id + fallbacks，首版口径）。"""
        cfg = dict((config or {}).get("config") or config or {})
        model = dict(cfg.get("model") or {})
        ids = [str(model.get("provider_id") or "")]
        ids += [str(x) for x in (model.get("fallback_provider_ids") or [])]
        return [i for i in ids if i]

    def active_turn(self, umo: str) -> Optional[AgentTurn]:
        """某会话当前活跃 turn；无则 None（实现方覆写）。"""
        return None

    async def open_session(self, umo: str, *, session_id: str = "",
                           options: Optional[Dict[str, Any]] = None) -> AgentSession:
        """打开/复用会话（对齐 AstrBot open_session(umo, session_id, options)）。"""
        raise NotImplementedError

    async def close(self) -> None:
        """关闭运行时持有的全部会话（实现方覆写）。"""
        return None


__all__ = [
    "TURN_EVENT_TYPES", "TurnStatus", "SessionState", "AgentInput",
    "AgentTurnEvent", "TurnResult", "AgentTurn", "AgentSession", "AgentRuntime",
]