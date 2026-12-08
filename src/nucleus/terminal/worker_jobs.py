# -*- coding: utf-8 -*-
"""Worker Job（方案 5.1 ⑥）：媒体/语音/图片理解从消息主循环剥离。

Terminal 现状：语音转写、图片理解、出图都在消息主链里 await（media.py 的
_share_image_task / 语音管线），长耗时消息把回复链一起堵住。

迁出后的形态：
- 消息主链只做轻判（要不要回、回什么文本骨架），重活提交成 ``WorkerJob``
  立即返回——主链拿到的是任务状态（queued/running/done/failed），不被阻塞；
- ``WorkerPool`` 异步消费队列，handler 由宿主注册（语音识别、视觉模型、
  出图引擎……）， nexora 核心不 import 任何媒体实现；
- 任务结果通过事件（EventSink）回流，主链下一轮或回调里消费。
"""
from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Awaitable, Callable, Dict, List, Mapping, Optional


class JobStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


#: 内置任务类型（宿主可扩展）
JOB_KIND_MEDIA_TRANSCRIBE = "media.transcribe"     # 语音转写
JOB_KIND_MEDIA_VISION = "media.vision"             # 图片理解
JOB_KIND_MEDIA_GENERATE = "media.generate"         # 出图/生图
JOB_KIND_MEMORY_CONSOLIDATE = "memory.consolidate"  # 记忆整理（可选长任务）


@dataclass
class WorkerJob:
    """一个后台任务。主链只持有句柄，不持有执行过程。"""

    kind: str
    payload: Dict[str, Any] = field(default_factory=dict)
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:16])
    status: JobStatus = JobStatus.QUEUED
    result: Any = None
    error: str = ""
    created_at: float = field(default_factory=time.time)
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    timeout_s: float = 120.0
    attempts: int = 0

    def to_status_dict(self) -> Dict[str, Any]:
        """主链对外暴露的状态（不含 payload 细节，防日志泄漏）。"""
        return {
            "id": self.id,
            "kind": self.kind,
            "status": self.status.value,
            "created_at": self.created_at,
            "elapsed": round((self.finished_at or time.time()) - self.created_at, 1),
            "error": self.error[:200] if self.error else "",
        }


JobHandler = Callable[[WorkerJob], Awaitable[Any]]


class WorkerPool:
    """异步 Worker 池：submit 立即返回，执行在后台。

    用法（宿主接线）::

        pool = WorkerPool(events=services.events)
        pool.register(JOB_KIND_MEDIA_TRANSCRIBE, my_asr_handler)
        job = pool.submit(JOB_KIND_MEDIA_TRANSCRIBE, {"audio_path": ...})
        # 主链继续走，不 await job；下一轮消息时查 pool.status(job.id)
    """

    def __init__(
        self,
        *,
        concurrency: int = 2,
        events: Any = None,
        clock: Callable[[], float] = time.time,
    ):
        self._queue: asyncio.Queue = asyncio.Queue()
        self._jobs: Dict[str, WorkerJob] = {}
        self._handlers: Dict[str, JobHandler] = {}
        self._concurrency = max(1, int(concurrency))
        self._events = events
        self._clock = clock
        self._workers: List[asyncio.Task] = []
        self._closed = False

    # -- 注册 ---------------------------------------------------------------
    def register(self, kind: str, handler: JobHandler) -> None:
        self._handlers[str(kind)] = handler

    def unregister(self, kind: str) -> None:
        self._handlers.pop(str(kind), None)

    # -- 生命周期 ---------------------------------------------------------------
    def start(self) -> None:
        """启动 worker 协程（幂等）。"""
        if self._workers:
            return
        loop = asyncio.get_event_loop()
        for i in range(self._concurrency):
            self._workers.append(loop.create_task(self._worker(i), name="nexora-worker-%d" % i))

    async def stop(self, drain: bool = False) -> None:
        self._closed = True
        if not drain:
            while not self._queue.empty():
                try:
                    job = self._queue.get_nowait()
                    job.status = JobStatus.CANCELLED
                except asyncio.QueueEmpty:
                    break
        for task in self._workers:
            task.cancel()
        self._workers = []

    # -- 提交与查询 ---------------------------------------------------------------
    def submit(self, kind: str, payload: Optional[Mapping[str, Any]] = None,
               *, timeout_s: float = 120.0) -> WorkerJob:
        """提交任务，立即返回句柄。未注册 handler 的类型也收（标 failed 由 worker 报）。"""
        job = WorkerJob(kind=str(kind), payload=dict(payload or {}), timeout_s=float(timeout_s))
        self._jobs[job.id] = job
        self._queue.put_nowait(job)
        self._emit("job.submitted", job)
        return job

    def status(self, job_id: str) -> Dict[str, Any]:
        job = self._jobs.get(str(job_id))
        return job.to_status_dict() if job else {"id": job_id, "status": "unknown"}

    def result(self, job_id: str) -> Any:
        job = self._jobs.get(str(job_id))
        return job.result if job else None

    def pending_count(self) -> int:
        return self._queue.qsize()

    def recent(self, limit: int = 20) -> List[Dict[str, Any]]:
        jobs = sorted(self._jobs.values(), key=lambda j: -j.created_at)
        return [j.to_status_dict() for j in jobs[:limit]]

    # -- 内部 -------------------------------------------------------------------
    def _emit(self, event_type: str, job: WorkerJob) -> None:
        if self._events is None:
            return
        try:
            self._events.emit(event_type, job.to_status_dict())
        except Exception:
            pass

    async def _worker(self, index: int) -> None:
        while True:
            job = await self._queue.get()
            if job.status != JobStatus.QUEUED:
                continue
            handler = self._handlers.get(job.kind)
            job.status = JobStatus.RUNNING
            job.started_at = self._clock()
            job.attempts += 1
            self._emit("job.running", job)
            try:
                if handler is None:
                    raise RuntimeError("no handler registered for kind=%s" % job.kind)
                job.result = await asyncio.wait_for(handler(job), timeout=job.timeout_s)
                job.status = JobStatus.DONE
            except asyncio.CancelledError:
                job.status = JobStatus.CANCELLED
                raise
            except Exception as exc:  # noqa: BLE001
                job.error = "%s: %s" % (type(exc).__name__, exc)
                job.status = JobStatus.FAILED
            finally:
                job.finished_at = self._clock()
                self._emit("job.%s" % job.status.value, job)


class MediaJobDispatcher:
    """消息主链 → Worker Job 的适配层：把「这条消息带媒体」变成任务状态。

    主链接口（原 Terminal 在 _on_message_impl 里 await 媒体理解的位置）::

        dispatcher = MediaJobDispatcher(pool)
        outcome = dispatcher.dispatch(view)   # 立即返回，不阻塞
        # outcome = {"jobs": [...], "awaited": False}
    """

    MEDIA_KINDS = {
        "voice": JOB_KIND_MEDIA_TRANSCRIBE,
        "audio": JOB_KIND_MEDIA_TRANSCRIBE,
        "image": JOB_KIND_MEDIA_VISION,
        "photo": JOB_KIND_MEDIA_VISION,
        "video": JOB_KIND_MEDIA_VISION,
    }

    def __init__(self, pool: WorkerPool):
        self.pool = pool

    def detect_media(self, view: Mapping[str, Any]) -> List[str]:
        """从消息视图里识别媒体类型（宿主把 event 洗成 view 后调用）。"""
        found: List[str] = []
        raw_types = view.get("media_types") or []
        for t in raw_types:
            kind = self.MEDIA_KINDS.get(str(t).lower())
            if kind and kind not in found:
                found.append(kind)
        if not found and view.get("has_voice"):
            found.append(JOB_KIND_MEDIA_TRANSCRIBE)
        if not found and view.get("has_image"):
            found.append(JOB_KIND_MEDIA_VISION)
        return found

    def dispatch(self, view: Mapping[str, Any]) -> Dict[str, Any]:
        """提交媒体任务，返回任务状态（主链不被长耗时阻塞）。"""
        kinds = self.detect_media(view)
        jobs = []
        for kind in kinds:
            job = self.pool.submit(kind, {
                "umo": view.get("unified_msg_origin", ""),
                "uid": view.get("user_id", ""),
                "group_id": view.get("group_id", ""),
                "text": view.get("message_str", ""),
                "media": view.get("media") or {},
            })
            jobs.append(job.to_status_dict())
        return {"jobs": jobs, "awaited": False, "blocked": False}

    def understanding_text(self, view: Mapping[str, Any], *, wait_s: float = 0.0) -> str:
        """可选：主链愿意等一小会儿时，同步拿转写/理解结果（默认不等）。"""
        kinds = self.detect_media(view)
        if not kinds or wait_s <= 0:
            return ""
        parts: List[str] = []
        for kind in kinds:
            job = self.pool.submit(kind, {"view": dict(view)})
            deadline = time.time() + wait_s
            while time.time() < deadline and job.status in (JobStatus.QUEUED, JobStatus.RUNNING):
                time.sleep(0.05)
            if job.status == JobStatus.DONE and job.result:
                parts.append(str(job.result))
        return " ".join(parts)