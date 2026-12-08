# -*- coding: utf-8 -*-
"""Asyncio Bridge 与宿主事件循环（方案 5.2 组件 5，方案 5.4）。

唯一事件循环所有权策略（方案 5.4，必须先确定）::

    LOOP_OWNERSHIP_POLICY = "python_runtime_single_loop"

- Python Runtime 内部维护**唯一受控 asyncio loop**（本模块 ``AsyncioBridge``，
  可运行于专用桥接线程，避免占用宿主/UI 线程）；
- Flutter/Dart、原生线程等宿主调度器只能经桥接接口
  （``submit`` / ``run_on_loop``）提交协程任务，不得各自另建循环争夺调度权；
- 每个任务拥有唯一 task ID、超时、取消令牌（复用 ``scheduler.CancellationToken``）
  和关联 trace ID；
- Python 回调进入宿主时经 ``HostCallbackDispatcher`` 转发宿主 executor，
  **不得阻塞 UI 线程**（禁止在调用线程内联执行宿主回调）；
- 长耗时任务后台执行，遵守平台后台运行限制（``background_adapter`` 挂钩，
  对齐方案 4.6 ``scheduler.BackgroundAdapter`` 语义）；
- 事件循环关闭时取消未完成任务、有限等待，仍未完的任务输出诊断
  （``shutdown_report``），不强制终止线程假装安全取消；
- 流式 Provider：``stream_events`` 把 Python async iterator 转换为
  NEXORA 流式事件（chunk/done/error，带 task_id/trace_id/seq），可发布到
  事件总线 sink。
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Callable, Dict, List, Optional

from .python_embed import PythonRuntimeError
from .scheduler import CancellationToken


class BridgeError(PythonRuntimeError):
    kind = "asyncio_bridge"


class TaskSubmitError(BridgeError):
    """任务提交被拒绝（未就绪/关闭中/超限）。"""

    kind = "task_submit"


class BridgeTimeoutError(BridgeError):
    """任务超时（结构化：携带 task_id/trace_id）。"""

    kind = "task_timeout"


#: 唯一事件循环所有权策略标识（方案 5.4）。宿主侧集成代码应校验该值，
#: 禁止在宿主线程另建无约束事件循环。
LOOP_OWNERSHIP_POLICY = "python_runtime_single_loop"


@dataclass
class BridgeTask:
    """桥接任务记录：唯一 task ID / 超时 / 取消令牌 / trace ID（方案 5.4）。"""

    task_id: str
    name: str
    trace_id: str
    timeout: Optional[float]
    cancel_token: CancellationToken
    submitted_at: float
    future: Any = None  # concurrent.futures.Future（loop 线程外句柄）
    py_task: Any = None  # asyncio.Task（loop 线程内句柄，由 runner 登记）
    state: str = "pending"  # pending/running/done/cancelled/timeout/failed/unfinished
    error: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task_id": self.task_id,
            "name": self.name,
            "trace_id": self.trace_id,
            "timeout": self.timeout,
            "state": self.state,
            "cancelled": self.cancel_token.cancelled,
            "submitted_at": self.submitted_at,
            "error": self.error,
        }


class HostCallbackDispatcher:
    """Python → 宿主回调转发器（方案 5.4：Python 回调不得阻塞 UI 线程）。

    ``dispatch`` 立即返回：回调被投递到宿主 executor（默认单工作线程，
    daemon），绝不在调用线程（可能是 UI 线程）内联执行。
    """

    def __init__(self, *, executor: Optional[concurrent.futures.Executor] = None,
                 max_queue: int = 1024) -> None:
        self._executor = executor
        self._owns_executor = executor is None
        self._max_queue = max_queue
        self._dropped = 0
        self._pending = 0
        self._lock = threading.Lock()
        self._stopping = False

    def _ensure_executor(self) -> concurrent.futures.Executor:
        if self._executor is None:
            self._executor = concurrent.futures.ThreadPoolExecutor(
                max_workers=1, thread_name_prefix="nexora-host-cb")
        return self._executor

    def dispatch(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> bool:
        """异步派发宿主回调；返回 False 表示队列溢出被丢弃（有诊断计数）。"""
        if self._stopping:
            return False
        executor = self._ensure_executor()
        with self._lock:
            if self._pending >= self._max_queue:
                self._dropped += 1
                return False
            self._pending += 1

        def _run() -> None:
            try:
                fn(*args, **kwargs)
            except Exception:  # noqa: BLE001 - 回调异常不得反噬 loop/UI
                pass
            finally:
                with self._lock:
                    self._pending -= 1

        try:
            executor.submit(_run)
            return True
        except RuntimeError:
            with self._lock:
                self._pending -= 1
            return False

    def drain(self, timeout: float = 5.0) -> None:
        """关闭前有限排空（不强制终止线程）。"""
        self._stopping = True
        if self._executor is not None and self._owns_executor:
            self._executor.shutdown(wait=True, cancel_futures=False)

    @property
    def stats(self) -> Dict[str, Any]:
        with self._lock:
            return {"pending": self._pending, "dropped": self._dropped}


class AsyncioBridge:
    """受控 asyncio loop 与宿主调度器桥（方案 5.2 组件 5 / 方案 5.4）。"""

    def __init__(
        self,
        *,
        loop_thread: bool = True,
        host_callback_dispatcher: Optional[HostCallbackDispatcher] = None,
        background_adapter: Optional[Any] = None,
        drain_timeout: float = 10.0,
        max_pending_tasks: int = 256,
        logger: Optional[Any] = None,
    ) -> None:
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._ready = threading.Event()
        self._running = False
        self._shutting_down = False
        self._lock = threading.RLock()
        self._tasks: Dict[str, BridgeTask] = {}
        self._loop_thread = loop_thread
        self._dispatcher = host_callback_dispatcher or HostCallbackDispatcher()
        self._background_adapter = background_adapter
        self._drain_timeout = drain_timeout
        self._max_pending = max_pending_tasks
        self._logger = logger
        self._counters = {"submitted": 0, "done": 0, "failed": 0, "cancelled": 0, "timeout": 0}
        self.shutdown_report: Optional[Dict[str, Any]] = None

    # -- 生命周期 -------------------------------------------------------------

    @property
    def running(self) -> bool:
        return self._running and not self._shutting_down

    @property
    def loop(self) -> Optional[asyncio.AbstractEventLoop]:
        return self._loop

    @property
    def ownership_policy(self) -> str:
        return LOOP_OWNERSHIP_POLICY

    def start(self) -> None:
        with self._lock:
            if self._running:
                raise BridgeError(
                    "事件循环已在运行（不得无控制地重复启动）",
                    module="python_runtime", details={"policy": LOOP_OWNERSHIP_POLICY})
            self._shutting_down = False
            self._ready.clear()
            self._loop = asyncio.new_event_loop()
            if self._loop_thread:
                self._thread = threading.Thread(
                    target=self._run_loop, name="nexora-python-asyncio", daemon=True)
                self._thread.start()
                if not self._ready.wait(timeout=10.0):
                    raise BridgeError("asyncio loop 线程启动超时", module="python_runtime")
            else:
                # 同线程模式：loop 就绪标记直接置位（调用方负责在其事件循环
                # 之外使用；仅供测试/嵌入式单线程场景）。
                self._ready.set()
            self._running = True

    def _run_loop(self) -> None:
        assert self._loop is not None
        asyncio.set_event_loop(self._loop)
        self._ready.set()
        try:
            self._loop.run_forever()
        finally:
            self._close_loop_resources()

    def _close_loop_resources(self) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
            for t in pending:
                t.cancel()
            if pending:
                loop.run_until_complete(
                    asyncio.gather(*pending, return_exceptions=True))
            loop.run_until_complete(loop.shutdown_asyncgens())
        except Exception:  # noqa: BLE001 - 关闭尽力而为
            pass
        finally:
            try:
                loop.close()
            except Exception:  # noqa: BLE001
                pass

    # -- 任务提交（宿主 → Python） ------------------------------------------------

    def submit(
        self,
        coro: Any,
        *,
        name: str = "",
        timeout: Optional[float] = None,
        trace_id: str = "",
    ) -> BridgeTask:
        """提交协程任务到受控 loop；每任务唯一 ID/超时/取消令牌/trace ID。"""
        with self._lock:
            if not self.running or self._loop is None:
                raise TaskSubmitError(
                    "事件循环未就绪或关闭中，拒绝提交新任务",
                    module="python_runtime",
                    suggestions=["先 start()；关闭中请使用 shutdown 完成后的状态查询"],
                )
            if len(self._tasks) >= self._max_pending:
                raise TaskSubmitError(
                    f"待处理任务数达到上限 {self._max_pending}",
                    module="python_runtime",
                    details={"max_pending": self._max_pending})
            task = BridgeTask(
                task_id="ptask-" + uuid.uuid4().hex[:12],
                name=name or getattr(coro, "__name__", "coro"),
                trace_id=trace_id or ("trace-" + uuid.uuid4().hex[:12]),
                timeout=timeout,
                cancel_token=CancellationToken(),
                submitted_at=time.time(),
            )
            self._tasks[task.task_id] = task
            self._counters["submitted"] += 1
            future = asyncio.run_coroutine_threadsafe(self._runner(task, coro), self._loop)
            task.future = future
            future.add_done_callback(lambda _f, t=task: self._on_future_done(t))
            if self._background_adapter is not None:
                # 长耗时任务后台执行挂钩（方案 5.4：遵守平台后台运行限制；
                # iOS 侧对应后台任务/保活约束，由适配器实现）。
                request = getattr(self._background_adapter, "request_background_execution", None)
                if callable(request):
                    try:
                        request(task.task_id)
                    except Exception:  # noqa: BLE001 - 后台申请失败不阻断提交
                        pass
            return task

    async def _runner(self, task: BridgeTask, coro: Any) -> Any:
        loop_task = asyncio.current_task()
        task.py_task = loop_task
        task.state = "running"
        try:
            if task.cancel_token.cancelled:  # CancellationToken.cancelled 为 property
                raise asyncio.CancelledError()
            if task.timeout is not None:
                result = await asyncio.wait_for(coro, task.timeout)
            else:
                result = await coro
            task.state = "done"
            self._counters["done"] += 1
            return result
        except asyncio.CancelledError:
            task.state = "cancelled"
            self._counters["cancelled"] += 1
            raise
        except asyncio.TimeoutError as exc:
            task.state = "timeout"
            task.error = f"timeout after {task.timeout}s"
            self._counters["timeout"] += 1
            raise BridgeTimeoutError(
                f"任务 {task.task_id} 超时（{task.timeout}s）",
                module="python_runtime",
                details={"task_id": task.task_id, "trace_id": task.trace_id,
                         "timeout": task.timeout},
            ) from exc
        except Exception as exc:  # noqa: BLE001 - 记录后原样上抛给 future
            task.state = "failed"
            task.error = f"{type(exc).__name__}: {exc}"
            self._counters["failed"] += 1
            raise
        finally:
            task.py_task = None

    def _on_future_done(self, task: BridgeTask) -> None:
        with self._lock:
            self._tasks.pop(task.task_id, None)

    def run_on_loop(self, coro: Any) -> Any:
        """宿主线程向 loop 提交协程并同步取回结果（有限等待语义由调用方控制）。"""
        with self._lock:
            if not self.running or self._loop is None:
                raise TaskSubmitError("事件循环未就绪", module="python_runtime")
            return asyncio.run_coroutine_threadsafe(coro, self._loop)

    # -- 取消 / 超时 / 关闭 --------------------------------------------------------

    def cancel(self, task_id: str, reason: str = "cancelled by host") -> bool:
        """协作式取消：置取消令牌 + 取消 asyncio.Task（不强杀线程）。"""
        with self._lock:
            task = self._tasks.get(task_id)
        if task is None:
            return False
        task.cancel_token.cancel(reason)
        py_task = task.py_task
        if py_task is not None and not py_task.done():
            py_task.cancel()
            return True
        if task.future is not None and not task.future.done():
            return bool(task.future.cancel())
        return False

    def cancel_all(self, reason: str = "bridge shutting down") -> int:
        with self._lock:
            tasks = list(self._tasks.values())
        cancelled = 0
        for task in tasks:
            if self.cancel(task.task_id, reason):
                cancelled += 1
        return cancelled

    def pending_tasks(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [t.to_dict() for t in self._tasks.values()]

    def drain(self, timeout: Optional[float] = None) -> List[Dict[str, Any]]:
        """有限等待未完成任务排空；返回仍未完成的任务诊断（不强杀）。"""
        deadline = time.monotonic() + (timeout if timeout is not None else self._drain_timeout)
        while time.monotonic() < deadline:
            with self._lock:
                remaining = [t for t in self._tasks.values() if t.state in ("pending", "running")]
            if not remaining:
                return []
            time.sleep(0.02)
        with self._lock:
            return [
                {**t.to_dict(), "state": "unfinished"}
                for t in self._tasks.values() if t.state in ("pending", "running")
            ]

    def shutdown(self, *, drain_timeout: Optional[float] = None) -> Dict[str, Any]:
        """关闭：取消未完成任务 → 有限等待 → 输出诊断 → 停止 loop。

        loop 线程经 ``loop.stop()`` 协作停止后 join（有限时间）；
        绝不对线程使用强制终止手段。
        """
        with self._lock:
            if not self._running:
                return {"note": "not running", "unfinished": []}
            self._shutting_down = True
        cancelled = self.cancel_all("event loop shutdown")
        timeout = drain_timeout if drain_timeout is not None else self._drain_timeout
        unfinished = self.drain(timeout)
        report: Dict[str, Any] = {
            "cancelled": cancelled,
            "unfinished": unfinished,
            "counters": dict(self._counters),
            "policy": LOOP_OWNERSHIP_POLICY,
        }
        if unfinished and self._logger is not None:
            self._logger.warning(
                "asyncio bridge shutdown with unfinished tasks (diagnostics emitted, "
                "threads not force-killed)",
                module="python_runtime", fields={"unfinished": unfinished[:10]},
            )
        loop = self._loop
        thread = self._thread
        if loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(loop.stop)
            except RuntimeError:  # noqa: BLE001 - loop 已关闭
                pass
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout + 2.0)
            if thread.is_alive():
                report["loop_thread_alive"] = True
        self._running = False
        self._loop = None
        self._thread = None
        self.shutdown_report = report
        return report

    # -- 流式：Python async iterator → NEXORA 流式事件 ------------------------------

    async def stream_events(
        self,
        aiter: AsyncIterator[Any],
        *,
        task_id: str = "",
        trace_id: str = "",
        sink: Optional[Any] = None,
        topic: str = "nexora.python.stream",
    ) -> AsyncIterator[Dict[str, Any]]:
        """把流式 Provider 的 async iterator 转换为 NEXORA 流式事件。

        事件格式::

            {"type": "chunk", "task_id", "trace_id", "seq", "data": ...}
            {"type": "done",  "task_id", "trace_id", "seq"}
            {"type": "error", "task_id", "trace_id", "error": {...}}

        ``sink``（如 EventBus）提供 ``publish(event_type, payload, ...)`` 时，
        每个事件同步发布，供宿主订阅消费。
        """
        seq = 0
        try:
            async for item in aiter:
                event = {
                    "type": "chunk", "task_id": task_id, "trace_id": trace_id,
                    "seq": seq, "data": item,
                }
                seq += 1
                if sink is not None:
                    self._publish(sink, topic, event, trace_id)
                yield event
            done = {"type": "done", "task_id": task_id, "trace_id": trace_id, "seq": seq}
            if sink is not None:
                self._publish(sink, topic, done, trace_id)
            yield done
        except Exception as exc:  # noqa: BLE001 - 流错误也是事件流的一部分
            event = {
                "type": "error", "task_id": task_id, "trace_id": trace_id,
                "error": {"kind": type(exc).__name__, "message": str(exc)},
            }
            if sink is not None:
                self._publish(sink, topic, event, trace_id)
            yield event

    @staticmethod
    def _publish(sink: Any, topic: str, event: Dict[str, Any], trace_id: str) -> None:
        publish = getattr(sink, "publish", None)
        if callable(publish):
            try:
                publish(topic, event, correlation_id=trace_id)
            except TypeError:
                publish(topic, event)

    # -- 健康 -------------------------------------------------------------------

    def health(self) -> Dict[str, Any]:
        loop = self._loop
        with self._lock:
            pending = len(self._tasks)
        return {
            "running": self._running,
            "policy": LOOP_OWNERSHIP_POLICY,
            "loop_alive": bool(loop is not None and not loop.is_closed() and loop.is_running()),
            "loop_thread": self._thread.name if self._thread else None,
            "pending": pending,
            "counters": dict(self._counters),
            "dispatcher": self._dispatcher.stats,
            "last_shutdown_report": self.shutdown_report,
        }