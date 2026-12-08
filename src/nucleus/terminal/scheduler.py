# -*- coding: utf-8 -*-
"""Task Scheduler 任务调度器（方案 4.6）：一次性、周期性、延迟和事件触发任务。

能力对照（方案 4.6）：
- 任务创建、暂停、恢复、取消                      → schedule_once/interval/event + pause/resume/cancel
- 并发限制和优先级                                → max_concurrency 信号量 + priority
- 重试策略和退避                                  → max_retries + 指数退避（base*factor^n，带上限）
- 任务超时和取消令牌                              → timeout + CancellationToken
- 任务执行记录                                    → task_runs 表（持久化）或内存 ring
- 崩溃恢复和重复执行保护                          → recover() + fire_key 幂等
- 平台后台能力适配                                → BackgroundAdapter 注入口（iOS BGTask 等）
- 可观测任务状态                                  → describe()/stats()/事件外发

任务真源在本调度器与持久化存储；UI/会话关闭不丢任务状态（方案 4.2.8）。
"""
from __future__ import annotations

import asyncio
import heapq
import inspect
import json
import random
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple, Union

from .errors import NotFoundError, SchedulerError, TaskCancelledError, ValidationError
from .observability import StructuredLogger
from .storage import StorageEngine

TaskHandler = Callable[..., Union[None, Awaitable[None]]]


class TaskKind(str, Enum):
    ONCE = "once"
    INTERVAL = "interval"
    EVENT = "event"


class TaskState(str, Enum):
    PENDING = "pending"
    QUEUED = "queued"
    RUNNING = "running"
    PAUSED = "paused"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMEOUT = "timeout"
    INTERRUPTED = "interrupted"


class RunStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMEOUT = "timeout"
    INTERRUPTED = "interrupted"


class CancellationToken:
    """任务取消令牌（方案 4.6：超时和取消令牌）。"""

    def __init__(self) -> None:
        self._cancelled = False
        self._reason = ""

    @property
    def cancelled(self) -> bool:
        return self._cancelled

    @property
    def reason(self) -> str:
        return self._reason

    def cancel(self, reason: str = "cancelled by caller") -> None:
        self._cancelled = True
        self._reason = reason

    def raise_if_cancelled(self) -> None:
        if self._cancelled:
            raise TaskCancelledError(self._reason or "task cancelled", module="scheduler")


@dataclass
class RetryPolicy:
    max_retries: int = 2
    backoff_base: float = 1.0
    backoff_factor: float = 2.0
    max_backoff: float = 60.0
    jitter: float = 0.1  # 0~1 比例抖动，避免惊群

    def delay_for(self, attempt: int) -> float:
        d = self.backoff_base * (self.backoff_factor ** max(0, attempt - 1))
        d = min(d, self.max_backoff)
        if self.jitter > 0:
            d *= 1.0 + random.uniform(-self.jitter, self.jitter)
        return max(0.0, d)


@dataclass
class TaskSpec:
    task_id: str
    kind: str
    handler: TaskHandler
    handler_ref: str = ""            # 持久化引用名（register_handler 注册的可调用名）
    schedule: Dict[str, Any] = field(default_factory=dict)  # run_at/interval_s/event_type
    policy: Dict[str, Any] = field(default_factory=dict)    # RetryPolicy/timeout/priority
    state: str = TaskState.PENDING.value
    priority: int = 0
    run_count: int = 0
    last_run_at: Optional[float] = None
    last_fire_key: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    # 运行时（不持久化）
    _token: Optional[CancellationToken] = field(default=None, repr=False)
    _next_fire: float = 0.0
    _trigger_event_obj: Any = field(default=None, repr=False)  # 事件触发任务的上游事件

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task_id": self.task_id, "kind": self.kind, "handler_ref": self.handler_ref,
            "schedule": self.schedule, "policy": self.policy, "state": self.state,
            "priority": self.priority, "run_count": self.run_count,
            "last_run_at": self.last_run_at, "last_fire_key": self.last_fire_key,
            "metadata": self.metadata, "created_at": self.created_at, "updated_at": self.updated_at,
        }

    @classmethod
    def from_row(cls, row: Dict[str, Any]) -> "TaskSpec":
        def _j(key: str) -> Dict[str, Any]:
            try:
                return json.loads(row.get(key) or "{}")
            except (TypeError, json.JSONDecodeError):
                return {}

        return cls(
            task_id=row["task_id"],
            kind=row["kind"],
            handler=None,
            handler_ref=row.get("handler_ref", ""),
            schedule=_j("schedule_json"),
            policy=_j("policy_json"),
            state=row.get("state", TaskState.PENDING.value),
            priority=int(row.get("priority", 0)),
            run_count=int(row.get("run_count", 0)),
            last_run_at=row.get("last_run_at"),
            last_fire_key=row.get("last_fire_key", ""),
            metadata=_j("metadata_json"),
            created_at=float(row.get("created_at", time.time())),
            updated_at=float(row.get("updated_at", time.time())),
        )


@dataclass
class TaskRunRecord:
    run_id: str
    task_id: str
    attempt: int = 1
    fire_key: str = ""
    status: str = RunStatus.QUEUED.value
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    error: str = ""
    details: Dict[str, Any] = field(default_factory=dict)


class BackgroundAdapter:
    """平台后台能力适配注入口（方案 4.6 / 6.8）。

    默认实现为 no-op（前台进程内调度）。iOS 平台注入 BGTaskScheduler 适配、
    Android 注入 WorkManager 适配等；核心调度模型仍由本调度器统一管理。
    """

    def on_task_scheduled(self, task: TaskSpec) -> None:
        pass

    def on_background_available(self, available: bool) -> None:
        pass

    def request_background_execution(self, task_id: str) -> bool:
        return False


class TaskScheduler:
    def __init__(
        self,
        *,
        storage: Optional[StorageEngine] = None,
        event_bus: Optional[Any] = None,
        logger: Optional[StructuredLogger] = None,
        max_concurrency: int = 4,
        background: Optional[BackgroundAdapter] = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.storage = storage
        self.events = event_bus
        self.logger = logger
        self.max_concurrency = max(1, max_concurrency)
        self.background = background or BackgroundAdapter()
        self.clock = clock
        self._heap: List[Tuple[float, int, int, str]] = []  # (fire_at, -priority, seq, task_id)
        self._seq = 0
        self._tasks: Dict[str, TaskSpec] = {}
        self._handlers: Dict[str, TaskHandler] = {}
        self._event_subs: Dict[str, str] = {}  # task_id -> bus sub_id
        self._running_runs: Dict[str, asyncio.Task] = {}
        self._active_fire_keys: set = set()
        self._sem: asyncio.Semaphore = asyncio.Semaphore(self.max_concurrency)
        self._tick_task: Optional[asyncio.Task] = None
        self._started = False
        self._stats: Dict[str, int] = {"scheduled": 0, "fired": 0, "succeeded": 0, "failed": 0,
                                       "retried": 0, "cancelled": 0, "timeouts": 0, "duplicates_skipped": 0}

    # -- handler 注册 ------------------------------------------------------------------

    def register_handler(self, name: str, handler: TaskHandler) -> None:
        self._handlers[name] = handler

    def _resolve_handler(self, task: TaskSpec) -> TaskHandler:
        if task.handler is not None:
            return task.handler
        if task.handler_ref and task.handler_ref in self._handlers:
            return self._handlers[task.handler_ref]
        raise SchedulerError(
            f"handler not found for task {task.task_id} (ref={task.handler_ref!r})",
            module="scheduler",
            suggestions=["register_handler(name, fn) 后再调度", "或调度时直接传 handler"],
        )

    # -- 调度 API（方案 4.6.1） -----------------------------------------------------------

    def _persist_task(self, task: TaskSpec) -> None:
        if self.storage is None or not self.storage.is_open:
            return
        self.storage.execute(
            "INSERT INTO tasks(task_id, kind, handler_ref, schedule_json, policy_json, state, priority, "
            "run_count, last_run_at, last_fire_key, metadata_json, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(task_id) DO UPDATE SET kind=excluded.kind, handler_ref=excluded.handler_ref, "
            "schedule_json=excluded.schedule_json, policy_json=excluded.policy_json, state=excluded.state, "
            "priority=excluded.priority, run_count=excluded.run_count, last_run_at=excluded.last_run_at, "
            "last_fire_key=excluded.last_fire_key, metadata_json=excluded.metadata_json, "
            "updated_at=excluded.updated_at",
            (task.task_id, task.kind, task.handler_ref,
             json.dumps(task.schedule, ensure_ascii=False), json.dumps(task.policy, ensure_ascii=False),
             task.state, task.priority, task.run_count, task.last_run_at, task.last_fire_key,
             json.dumps(task.metadata, ensure_ascii=False), task.created_at, task.updated_at),
        )

    def _push_heap(self, task: TaskSpec, fire_at: float) -> None:
        self._seq += 1
        task._next_fire = fire_at
        heapq.heappush(self._heap, (fire_at, -task.priority, self._seq, task.task_id))

    def schedule_once(
        self,
        handler: TaskHandler,
        *,
        task_id: Optional[str] = None,
        run_at: Optional[float] = None,
        delay: Optional[float] = None,
        priority: int = 0,
        max_retries: int = 2,
        backoff_base: float = 1.0,
        backoff_factor: float = 2.0,
        timeout: Optional[float] = None,
        handler_ref: str = "",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> TaskSpec:
        """一次性/延迟任务（方案 4.6：一次性、延迟）。"""
        if run_at is None and delay is None:
            delay = 0.0
        fire_at = run_at if run_at is not None else self.clock() + (delay or 0.0)
        task = TaskSpec(
            task_id=task_id or ("task-" + uuid.uuid4().hex[:16]),
            kind=TaskKind.ONCE.value,
            handler=handler,
            handler_ref=handler_ref,
            schedule={"run_at": fire_at, "delay": delay},
            policy={"max_retries": max_retries, "backoff_base": backoff_base,
                    "backoff_factor": backoff_factor, "timeout": timeout},
            priority=priority,
            metadata=metadata or {},
        )
        return self._register(task, fire_at)

    def schedule_interval(
        self,
        handler: TaskHandler,
        interval_s: float,
        *,
        task_id: Optional[str] = None,
        priority: int = 0,
        max_retries: int = 0,
        timeout: Optional[float] = None,
        handler_ref: str = "",
        metadata: Optional[Dict[str, Any]] = None,
        first_delay: Optional[float] = None,
    ) -> TaskSpec:
        """周期性任务（方案 4.6：周期性）。"""
        if interval_s <= 0:
            raise ValidationError("interval_s must be > 0", module="scheduler")
        fire_at = self.clock() + (first_delay if first_delay is not None else interval_s)
        task = TaskSpec(
            task_id=task_id or ("task-" + uuid.uuid4().hex[:16]),
            kind=TaskKind.INTERVAL.value,
            handler=handler,
            handler_ref=handler_ref,
            schedule={"interval_s": interval_s},
            policy={"max_retries": max_retries, "backoff_base": 1.0, "backoff_factor": 2.0, "timeout": timeout},
            priority=priority,
            metadata=metadata or {},
        )
        return self._register(task, fire_at)

    def schedule_event(
        self,
        event_type: str,
        handler: TaskHandler,
        *,
        task_id: Optional[str] = None,
        priority: int = 0,
        max_retries: int = 1,
        timeout: Optional[float] = None,
        handler_ref: str = "",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> TaskSpec:
        """事件触发任务（方案 4.6：事件触发）。需要 event_bus。"""
        if self.events is None:
            raise SchedulerError("schedule_event requires event_bus", module="scheduler")
        task = TaskSpec(
            task_id=task_id or ("task-" + uuid.uuid4().hex[:16]),
            kind=TaskKind.EVENT.value,
            handler=handler,
            handler_ref=handler_ref,
            schedule={"event_type": event_type},
            policy={"max_retries": max_retries, "backoff_base": 0.5, "backoff_factor": 2.0, "timeout": timeout},
            priority=priority,
            metadata=metadata or {},
        )
        self._register(task, fire_at=0.0, in_heap=False)
        sub_id = self.events.subscribe(event_type, self._make_event_trigger(task), priority=priority)
        self._event_subs[task.task_id] = sub_id
        return task

    def _make_event_trigger(self, task: TaskSpec) -> TaskHandler:
        def trigger(event: Any) -> None:
            self._trigger_event(task, event)
        return trigger

    def _trigger_event(self, task: TaskSpec, event: Any) -> None:
        fire_key = f"{task.task_id}:{getattr(event, 'event_id', uuid.uuid4().hex)}"
        if not self._claim_fire_key(task, fire_key):
            return
        task._trigger_event_obj = event
        self._enqueue_run(task, attempt=1, fire_key=fire_key)

    def _register(self, task: TaskSpec, fire_at: float, *, in_heap: bool = True) -> TaskSpec:
        if task.task_id in self._tasks:
            raise ValidationError(f"task already exists: {task.task_id}", module="scheduler")
        self._tasks[task.task_id] = task
        task.state = TaskState.PENDING.value
        if in_heap:
            self._push_heap(task, fire_at)
        self._persist_task(task)
        self._stats["scheduled"] += 1
        self.background.on_task_scheduled(task)
        self._emit("task.scheduled", {"task_id": task.task_id, "kind": task.kind})
        return task

    # -- 暂停/恢复/取消 -------------------------------------------------------------------

    def pause(self, task_id: str) -> TaskSpec:
        task = self._require(task_id)
        if task.state == TaskState.RUNNING.value:
            raise SchedulerError("cannot pause a running task; use cancel()", module="scheduler")
        task.state = TaskState.PAUSED.value
        self._persist_task(task)
        self._emit("task.paused", {"task_id": task_id})
        return task

    def resume(self, task_id: str) -> TaskSpec:
        task = self._require(task_id)
        if task.state != TaskState.PAUSED.value:
            raise SchedulerError(f"task not paused: {task.state}", module="scheduler")
        task.state = TaskState.PENDING.value
        if task.kind == TaskKind.INTERVAL.value:
            self._push_heap(task, self.clock() + float(task.schedule.get("interval_s", 1.0)))
        elif task.kind == TaskKind.ONCE.value:
            self._push_heap(task, float(task.schedule.get("run_at", self.clock())))
        self._persist_task(task)
        self._emit("task.resumed", {"task_id": task_id})
        return task

    def cancel(self, task_id: str, *, reason: str = "cancelled by caller") -> TaskSpec:
        task = self._require(task_id)
        task.state = TaskState.CANCELLED.value
        if task._token is not None:
            task._token.cancel(reason)
        run_task = self._running_runs.get(task.task_id)
        if run_task is not None and not run_task.done():
            run_task.cancel()
        sub_id = self._event_subs.pop(task_id, None)
        if sub_id and self.events is not None:
            self.events.unsubscribe(sub_id)
        self._heap = [h for h in self._heap if h[3] != task_id]
        self._persist_task(task)
        self._stats["cancelled"] += 1
        self._emit("task.cancelled", {"task_id": task_id, "reason": reason})
        return task

    def _require(self, task_id: str) -> TaskSpec:
        task = self._tasks.get(task_id)
        if task is None:
            raise NotFoundError(f"task not found: {task_id}", module="scheduler")
        return task

    # -- 执行 ----------------------------------------------------------------------------

    def _claim_fire_key(self, task: TaskSpec, fire_key: str) -> bool:
        """重复执行保护（方案 4.6）：同一 fire_key 只执行一次；持久化层再兜底。"""
        if fire_key in self._active_fire_keys:
            self._stats["duplicates_skipped"] += 1
            return False
        if task.last_fire_key == fire_key and task.kind == TaskKind.ONCE.value:
            self._stats["duplicates_skipped"] += 1
            return False
        self._active_fire_keys.add(fire_key)
        task.last_fire_key = fire_key
        return True

    def _release_fire_key(self, fire_key: str) -> None:
        self._active_fire_keys.discard(fire_key)

    def _enqueue_run(self, task: TaskSpec, *, attempt: int, fire_key: str) -> None:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            raise SchedulerError(
                "task execution requires a running event loop; call await scheduler.start() first",
                module="scheduler",
                suggestions=["在 async 上下文中先 await scheduler.start()"],
            ) from None
        run = asyncio.ensure_future(self._run_task(task, attempt=attempt, fire_key=fire_key))
        self._running_runs[task.task_id] = run

    async def _run_task(self, task: TaskSpec, *, attempt: int, fire_key: str) -> None:
        async with self._sem:
            token = CancellationToken()
            task._token = token
            task.state = TaskState.RUNNING.value
            run_rec = self._start_run_record(task, attempt, fire_key)
            self._persist_task(task)
            self._emit("task.started", {"task_id": task.task_id, "attempt": attempt, "run_id": run_rec.run_id})
            policy = RetryPolicy(
                max_retries=int(task.policy.get("max_retries", 0)),
                backoff_base=float(task.policy.get("backoff_base", 1.0)),
                backoff_factor=float(task.policy.get("backoff_factor", 2.0)),
                max_backoff=float(task.policy.get("max_backoff", 60.0)),
            )
            timeout = task.policy.get("timeout")
            handler = self._resolve_handler(task)
            ok = False
            error_text = ""
            try:
                token.raise_if_cancelled()
                if task.kind == TaskKind.EVENT.value and task._trigger_event_obj is not None:
                    # 事件触发任务：handler 收到上游事件对象
                    call_target: Callable[[], Any] = lambda: handler(task._trigger_event_obj)  # noqa: E731
                elif _accepts_token(handler):
                    call_target = lambda: handler(token)  # noqa: E731
                else:
                    call_target = handler
                if inspect.iscoroutinefunction(handler):
                    coro = call_target()
                    if asyncio.iscoroutine(coro) or isinstance(coro, Awaitable):  # type: ignore[arg-type]
                        if timeout:
                            coro = asyncio.wait_for(coro, timeout=float(timeout))
                        await coro
                    else:
                        await asyncio.to_thread(call_target)
                else:
                    # 同步 handler：线程内执行 + 超时限时（挂起不拖死循环）
                    if timeout:
                        await asyncio.wait_for(asyncio.to_thread(call_target), timeout=float(timeout))
                    else:
                        await asyncio.to_thread(call_target)
                ok = True
            except asyncio.CancelledError:
                error_text = "cancelled"
                task.state = TaskState.CANCELLED.value
                self._finish_run_record(run_rec, RunStatus.CANCELLED.value, error_text)
                self._stats["cancelled"] += 1
                self._release_fire_key(fire_key)
                self._persist_task(task)
                self._emit("task.cancelled", {"task_id": task.task_id, "run_id": run_rec.run_id})
                self._running_runs.pop(task.task_id, None)
                raise
            except asyncio.TimeoutError:
                error_text = f"timeout after {timeout}s"
                task.state = TaskState.TIMEOUT.value
                self._stats["timeouts"] += 1
                self._finish_run_record(run_rec, RunStatus.TIMEOUT.value, error_text)
                self._release_fire_key(fire_key)
                self._persist_task(task)
                self._emit("task.timeout", {"task_id": task.task_id, "timeout": timeout})
            except TaskCancelledError as exc:
                error_text = str(exc)
                task.state = TaskState.CANCELLED.value
                self._finish_run_record(run_rec, RunStatus.CANCELLED.value, error_text)
                self._stats["cancelled"] += 1
                # 修复（2026-12-08，Agent008 发现）：补 fire_key 释放 + 持久化 + return。
                # 原实现漏 release/persist 且不 return，会穿透到下方通用终态路径：
                # CANCELLED 被覆写为 FAILED、统计双计、run_count 误增、
                # 周期任务取消后被重新压堆（取消失效）。
                self._release_fire_key(fire_key)
                self._persist_task(task)
                self._emit("task.cancelled", {"task_id": task.task_id, "run_id": run_rec.run_id,
                                              "reason": error_text})
                self._running_runs.pop(task.task_id, None)
                return
            except Exception as exc:
                error_text = f"{type(exc).__name__}: {exc}"
                if self.logger:
                    self.logger.warning("scheduler", "task run failed", task_id=task.task_id,
                                        attempt=attempt, error=error_text)
            finally:
                task._token = None
                self._running_runs.pop(task.task_id, None)

            if ok:
                task.run_count += 1
                task.last_run_at = self.clock()
                task.state = (TaskState.PENDING.value if task.kind == TaskKind.INTERVAL.value
                              else TaskState.SUCCEEDED.value)
                self._finish_run_record(run_rec, RunStatus.SUCCEEDED.value, "")
                self._stats["succeeded"] += 1
                self._stats["fired"] += 1
                self._release_fire_key(fire_key)
                self._persist_task(task)
                self._emit("task.succeeded", {"task_id": task.task_id, "run_id": run_rec.run_id,
                                              "run_count": task.run_count})
                if task.kind == TaskKind.INTERVAL.value and task.state != TaskState.CANCELLED.value:
                    interval = float(task.schedule.get("interval_s", 1.0))
                    self._push_heap(task, self.clock() + interval)
                return

            # 失败路径：重试或终态
            retryable = task.state != TaskState.CANCELLED.value and task.state != TaskState.TIMEOUT.value
            if retryable and attempt <= policy.max_retries:
                delay = policy.delay_for(attempt)
                self._stats["retried"] += 1
                self._emit("task.retry", {"task_id": task.task_id, "attempt": attempt, "delay": delay})
                await asyncio.sleep(delay)
                self._enqueue_run(task, attempt=attempt + 1, fire_key=fire_key)
                return
            task.run_count += 1
            task.last_run_at = self.clock()
            task.state = TaskState.FAILED.value if task.state != TaskState.TIMEOUT.value else task.state
            self._finish_run_record(run_rec, RunStatus.FAILED.value, error_text)
            self._stats["failed"] += 1
            self._persist_task(task)
            self._release_fire_key(fire_key)
            self._emit("task.failed", {"task_id": task.task_id, "attempt": attempt, "error": error_text})
            if task.kind == TaskKind.INTERVAL.value:
                # 周期任务失败不中断周期，按下个周期继续（错误已记录）
                self._push_heap(task, self.clock() + float(task.schedule.get("interval_s", 1.0)))

    def _start_run_record(self, task: TaskSpec, attempt: int, fire_key: str) -> TaskRunRecord:
        rec = TaskRunRecord(run_id="run-" + uuid.uuid4().hex[:16], task_id=task.task_id,
                            attempt=attempt, fire_key=fire_key, status=RunStatus.RUNNING.value,
                            started_at=time.time())
        if self.storage is not None and self.storage.is_open:
            self.storage.execute(
                "INSERT INTO task_runs(run_id, task_id, attempt, fire_key, status, started_at) "
                "VALUES (?,?,?,?,?,?)",
                (rec.run_id, rec.task_id, rec.attempt, rec.fire_key, rec.status, rec.started_at),
            )
        return rec

    def _finish_run_record(self, rec: TaskRunRecord, status: str, error: str, **details: Any) -> None:
        rec.status = status
        rec.finished_at = time.time()
        rec.error = error[:2000]
        rec.details = details
        if self.storage is not None and self.storage.is_open:
            self.storage.execute(
                "UPDATE task_runs SET status = ?, finished_at = ?, error = ?, details_json = ? WHERE run_id = ?",
                (status, rec.finished_at, rec.error, json.dumps(details, ensure_ascii=False), rec.run_id),
            )

    # -- 主循环 ----------------------------------------------------------------------------

    async def start(self) -> None:
        if self._started:
            return
        self._started = True
        self._tick_task = asyncio.ensure_future(self._tick_loop())
        if self.logger:
            self.logger.info("scheduler", "started", max_concurrency=self.max_concurrency,
                             tasks=len(self._tasks))

    async def stop(self, *, grace: float = 2.0) -> None:
        if not self._started:
            return
        self._started = False
        # 等待在跑任务收尾（有界）
        deadline = time.time() + grace
        running = [t for t in self._running_runs.values() if not t.done()]
        while running and time.time() < deadline:
            await asyncio.sleep(0.02)
            running = [t for t in self._running_runs.values() if not t.done()]
        for t in running:
            t.cancel()
        if self._tick_task is not None:
            self._tick_task.cancel()
            try:
                await self._tick_task
            except (asyncio.CancelledError, Exception):
                pass
            self._tick_task = None
        if self.logger:
            self.logger.info("scheduler", "stopped", stats=dict(self._stats))

    async def _tick_loop(self) -> None:
        while True:
            now = self.clock()
            while self._heap and self._heap[0][0] <= now:
                fire_at, _negp, _seq, task_id = heapq.heappop(self._heap)
                task = self._tasks.get(task_id)
                if task is None or task.state in (TaskState.PAUSED.value, TaskState.CANCELLED.value):
                    continue
                fire_key = f"{task_id}:{fire_at:.6f}"
                if not self._claim_fire_key(task, fire_key):
                    continue
                self._enqueue_run(task, attempt=1, fire_key=fire_key)
            await asyncio.sleep(0.01)

    # -- 崩溃恢复（方案 4.6：崩溃恢复和重复执行保护） ------------------------------------------

    def recover(self, *, rerun_overdue_once: bool = True) -> Dict[str, Any]:
        """启动时恢复：加载持久化任务，把上次中断的运行标记 interrupted，重排到期任务。"""
        report: Dict[str, Any] = {"loaded": 0, "requeued": 0, "interrupted_runs": 0, "rerun": 0}
        if self.storage is None or not self.storage.is_open:
            return report
        rows = self.storage.query_all("SELECT * FROM tasks")
        now = self.clock()
        for row in rows:
            task = TaskSpec.from_row(row)
            if task.state in (TaskState.RUNNING.value, TaskState.QUEUED.value):
                task.state = TaskState.PENDING.value
            if task.kind == TaskKind.EVENT.value:
                self._tasks[task.task_id] = task
                report["loaded"] += 1
                continue  # 事件触发任务由宿主重新订阅（Runtime 负责）
            self._tasks[task.task_id] = task
            report["loaded"] += 1
            if task.state == TaskState.PAUSED.value:
                continue
            if task.kind == TaskKind.INTERVAL.value:
                self._push_heap(task, now + float(task.schedule.get("interval_s", 1.0)))
                report["requeued"] += 1
            elif task.kind == TaskKind.ONCE.value:
                fire_at = float(task.schedule.get("run_at", now))
                if task.state in (TaskState.SUCCEEDED.value, TaskState.CANCELLED.value):
                    continue
                if fire_at <= now:
                    if rerun_overdue_once and task.run_count == 0:
                        self._push_heap(task, now)
                        report["rerun"] += 1
                    elif task.run_count > 0:
                        continue  # 已跑过不重复（重复执行保护）
                else:
                    self._push_heap(task, fire_at)
                    report["requeued"] += 1
        interrupted = self.storage.query_all(
            "SELECT run_id, task_id FROM task_runs WHERE status IN ('running', 'queued')"
        )
        for r in interrupted:
            self.storage.execute(
                "UPDATE task_runs SET status = 'interrupted', finished_at = ?, "
                "error = 'recovered: process interrupted' WHERE run_id = ?",
                (time.time(), r["run_id"]),
            )
            report["interrupted_runs"] += 1
        if report["interrupted_runs"] and self.logger:
            self.logger.warning("scheduler", "recovered interrupted runs", count=report["interrupted_runs"])
        self._emit("scheduler.recovered", report)
        return report

    # -- 观测 -------------------------------------------------------------------------------

    def _emit(self, event_type: str, payload: Dict[str, Any]) -> None:
        if self.events is not None:
            try:
                self.events.publish(event_type, payload, source="scheduler")
            except Exception:
                pass

    def describe(self, task_id: str) -> Dict[str, Any]:
        task = self._require(task_id)
        runs = []
        if self.storage is not None and self.storage.is_open:
            runs = self.storage.query_all(
                "SELECT * FROM task_runs WHERE task_id = ? ORDER BY started_at DESC LIMIT 20", (task_id,)
            )
        return {**task.to_dict(), "next_fire": task._next_fire or None, "recent_runs": runs}

    def tasks(self) -> List[Dict[str, Any]]:
        return [t.to_dict() for t in sorted(self._tasks.values(), key=lambda x: x.created_at)]

    def stats(self) -> Dict[str, Any]:
        by_state: Dict[str, int] = {}
        for t in self._tasks.values():
            by_state[t.state] = by_state.get(t.state, 0) + 1
        return {**self._stats, "total_tasks": len(self._tasks), "by_state": by_state,
                "heap_size": len(self._heap), "running": len(self._running_runs)}


def _accepts_token(handler: TaskHandler) -> bool:
    import inspect

    try:
        sig = inspect.signature(handler)
    except (TypeError, ValueError):
        return False
    params = list(sig.parameters.values())
    if not params:
        return False
    first = params[0]
    return first.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)


__all__ = [
    "TaskScheduler", "TaskSpec", "TaskRunRecord", "TaskKind", "TaskState", "RunStatus",
    "CancellationToken", "RetryPolicy", "BackgroundAdapter",
]