# -*- coding: utf-8 -*-
"""Event Bus 事件总线（方案 4.5）：统一内部事件格式，解耦模块/插件/平台适配器/集成层。

能力对照（方案 4.5）：
- 事件唯一 ID / 类型 + schema 版本 / 发生时间与接收时间 / 来源、目标、关联 ID → NexoraEvent
- 发布、订阅、过滤和路由                          → publish/subscribe（类型通配 + target 路由）
- 异步处理和背压                                  → 有界队列 + 溢出策略（dead_letter/drop_oldest/block）
- 失败重试和死信记录                              → 每订阅者重试 + dead_letters
- 事件幂等处理                                    → 内存 LRU 去重 + 可选持久化 processed_events
- 可选持久化与事件回放                            → persist=True 时写 events 表，replay() 重发

事件 schema 与方案 7.3 统一事件示例对齐（event_id/schema_version/event_type/source/
occurred_at/correlation_id/payload），供 Framework ↔ NapCat 集成层冻结使用。
"""
from __future__ import annotations

import asyncio
import fnmatch
import json
import threading
import time
import uuid
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Deque, Dict, List, Optional, Tuple, Union

from .errors import EventError, ValidationError
from .observability import StructuredLogger

EVENT_SCHEMA_VERSION = 1

#: 统一事件类型命名约定（点分小写）：message.appended / session.created / task.failed ...
EventHandler = Callable[["NexoraEvent"], Union[None, Awaitable[None]]]

OVERFLOW_POLICIES = ("dead_letter", "drop_oldest", "block")


@dataclass
class NexoraEvent:
    event_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    schema_version: int = EVENT_SCHEMA_VERSION
    event_type: str = ""
    source: str = ""
    target: str = ""
    correlation_id: str = ""
    occurred_at: float = field(default_factory=time.time)
    received_at: float = field(default_factory=time.time)
    payload: Dict[str, Any] = field(default_factory=dict)
    dedupe_key: str = ""
    replayed: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event_id": self.event_id,
            "schema_version": self.schema_version,
            "event_type": self.event_type,
            "source": self.source,
            "target": self.target,
            "correlation_id": self.correlation_id,
            "occurred_at": self.occurred_at,
            "received_at": self.received_at,
            "payload": self.payload,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any], *, replayed: bool = False) -> "NexoraEvent":
        return cls(
            event_id=d.get("event_id") or uuid.uuid4().hex,
            schema_version=int(d.get("schema_version", EVENT_SCHEMA_VERSION)),
            event_type=d.get("event_type", ""),
            source=d.get("source", ""),
            target=d.get("target", ""),
            correlation_id=d.get("correlation_id", ""),
            occurred_at=float(d.get("occurred_at", time.time())),
            received_at=float(d.get("received_at", time.time())),
            payload=dict(d.get("payload") or {}),
            dedupe_key=d.get("dedupe_key", ""),
            replayed=replayed,
        )


@dataclass
class Subscription:
    sub_id: str
    pattern: str
    handler: EventHandler
    target: str = ""          # 空 = 任意 target；非空 = 只收该 target（或 * 通配）
    priority: int = 0         # 大者先
    max_retries: int = 2
    sub_seq: int = 0


@dataclass
class DeadLetter:
    event: NexoraEvent
    subscriber: str
    error: str
    attempts: int
    ts: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event": self.event.to_dict(),
            "subscriber": self.subscriber,
            "error": self.error,
            "attempts": self.attempts,
            "ts": self.ts,
        }


class EventBus:
    """异步事件总线。

    - ``publish`` 线程安全：loop 运行中经 ``call_soon_threadsafe`` 入队，
      未启动时先缓冲、``start()`` 后补投（不丢事件）；
    - 背压：队列满按 ``overflow`` 策略处理，默认 dead_letter（绝不阻塞发布方）；
    - 幂等：``dedupe_key``（默认 = event_type + correlation_id + 内容摘要）在
      LRU 窗口内去重；persist=True 时已处理事件跨重启幂等（processed_events 表）。
    """

    def __init__(
        self,
        *,
        max_queue: int = 4096,
        overflow: str = "dead_letter",
        persist: bool = False,
        storage: Optional[Any] = None,
        dedupe_capacity: int = 8192,
        logger: Optional[StructuredLogger] = None,
    ) -> None:
        if overflow not in OVERFLOW_POLICIES:
            raise ValidationError(f"unknown overflow policy: {overflow}", module="event_bus")
        self.max_queue = max_queue
        self.overflow = overflow
        self.persist = persist and storage is not None
        self.storage = storage
        self.logger = logger
        self._subs: List[Subscription] = []
        self._queue: Deque[NexoraEvent] = deque()
        self._dead_letters: List[DeadLetter] = []
        self._seen: "OrderedDict[str, None]" = OrderedDict()
        self._by_key: "OrderedDict[str, NexoraEvent]" = OrderedDict()
        self._processed: set = set()
        self._dedupe_capacity = dedupe_capacity
        self._task: Optional[asyncio.Task] = None
        self._running = False
        self._started = False
        self._stats: Dict[str, int] = {
            "published": 0, "delivered": 0, "retried": 0, "dead_lettered": 0,
            "duplicates_skipped": 0, "overflow_dropped": 0, "replayed": 0,
        }
        self._by_type: Dict[str, int] = {}

    # -- 订阅/退订 ------------------------------------------------------------------

    def subscribe(
        self,
        pattern: str,
        handler: EventHandler,
        *,
        target: str = "",
        priority: int = 0,
        max_retries: int = 2,
    ) -> str:
        """pattern 支持 ``message.*`` 通配；target 非空时只路由给匹配的订阅者。"""
        sub_id = "sub-" + uuid.uuid4().hex[:12]
        sub = Subscription(sub_id=sub_id, pattern=pattern, handler=handler,
                           target=target, priority=priority, max_retries=max_retries)
        self._subs.append(sub)
        self._subs.sort(key=lambda s: -s.priority)
        return sub_id

    def unsubscribe(self, sub_id: str) -> bool:
        before = len(self._subs)
        self._subs = [s for s in self._subs if s.sub_id != sub_id]
        return len(self._subs) < before

    def subscriptions(self) -> List[Dict[str, Any]]:
        return [{"sub_id": s.sub_id, "pattern": s.pattern, "target": s.target,
                 "priority": s.priority, "max_retries": s.max_retries} for s in self._subs]

    # -- 发布 ------------------------------------------------------------------------

    def publish(
        self,
        event_type: str,
        payload: Optional[Dict[str, Any]] = None,
        *,
        source: str = "",
        target: str = "",
        correlation_id: str = "",
        event_id: Optional[str] = None,
        dedupe_key: Optional[str] = None,
        schema_version: int = EVENT_SCHEMA_VERSION,
    ) -> NexoraEvent:
        if not event_type:
            raise ValidationError("event_type required", module="event_bus")
        event = NexoraEvent(
            event_id=event_id or uuid.uuid4().hex,
            schema_version=schema_version,
            event_type=event_type,
            source=source,
            target=target,
            correlation_id=correlation_id or uuid.uuid4().hex,
            occurred_at=time.time(),
            received_at=time.time(),
            payload=payload or {},
        )
        event.dedupe_key = dedupe_key or self._default_dedupe_key(event)
        existing = self._lookup_duplicate(event)
        if existing is not None:
            self._stats["duplicates_skipped"] += 1
            return existing
        self._remember(event)
        self._stats["published"] += 1
        self._by_type[event_type] = self._by_type.get(event_type, 0) + 1
        if self.persist and self.storage is not None:
            self._persist_event(event)
        self._enqueue(event)
        return event

    @staticmethod
    def _default_dedupe_key(event: NexoraEvent) -> str:
        try:
            digest = json.dumps(event.payload, sort_keys=True, ensure_ascii=False, default=str)[:512]
        except (TypeError, ValueError):
            digest = str(event.payload)[:512]
        return f"{event.event_type}|{event.correlation_id}|{digest}"

    def _lookup_duplicate(self, event: NexoraEvent) -> Optional[NexoraEvent]:
        """幂等去重：同 event_id 或同 dedupe_key 在窗口内视为重复，返回原事件。"""
        with _dict_lock():
            if event.event_id in self._seen or event.dedupe_key in self._seen:
                return self._by_key.get(event.dedupe_key, event)
        return None

    def _remember(self, event: NexoraEvent) -> None:
        with _dict_lock():
            self._seen[event.event_id] = None
            self._seen[event.dedupe_key] = None
            self._by_key[event.dedupe_key] = event
            while len(self._seen) > self._dedupe_capacity * 2:
                self._seen.popitem(last=False)
            while len(self._by_key) > self._dedupe_capacity:
                self._by_key.popitem(last=False)

    def is_processed(self, event_id: str) -> bool:
        """跨重启幂等查询：只认持久化的 processed_events（内存 _seen 是去重窗口，不是处理状态）。"""
        if event_id in self._processed:
            return True
        if self.persist and self.storage is not None:
            row = self.storage.query_one("SELECT event_id FROM processed_events WHERE event_id = ?", (event_id,))
            return row is not None
        return False

    def mark_processed(self, event_id: str) -> None:
        self._processed.add(event_id)
        if len(self._processed) > self._dedupe_capacity:
            # 有界：丢弃最旧（持久化层仍保留完整记录）
            self._processed = set(list(self._processed)[self._dedupe_capacity // 2:])
        if self.persist and self.storage is not None:
            self.storage.execute(
                "INSERT OR IGNORE INTO processed_events(event_id, processed_at) VALUES (?, ?)",
                (event_id, time.time()),
            )

    def _enqueue(self, event: NexoraEvent) -> None:
        if self._task is not None and not self._task.done():
            loop = self._task.get_loop()
            try:
                loop.call_soon_threadsafe(self._enqueue_nowait, event)
                return
            except RuntimeError:
                pass  # loop 已关闭 → 落缓冲
        # 未启动或 loop 不可用：缓冲，start() 时补投
        self._queue.append(event)
        self._apply_backpressure_inline()

    def _enqueue_nowait(self, event: NexoraEvent) -> None:
        self._queue.append(event)
        if len(self._queue) > self.max_queue:
            self._apply_backpressure()

    def _apply_backpressure_inline(self) -> None:
        while len(self._queue) > self.max_queue:
            if self.overflow == "drop_oldest":
                ev = self._queue.popleft()
                self._dead_letters.append(DeadLetter(ev, "bus:overflow", "queue full (drop_oldest)", 0))
                self._stats["overflow_dropped"] += 1
            elif self.overflow == "dead_letter":
                ev = self._queue.popleft()
                self._dead_letters.append(DeadLetter(ev, "bus:overflow", "queue full (dead_letter)", 0))
                self._stats["dead_lettered"] += 1
            else:  # block：同步路径下退化为丢最新并记录
                ev = self._queue.pop()
                self._dead_letters.append(DeadLetter(ev, "bus:overflow", "queue full (block->drop newest)", 0))
                self._stats["overflow_dropped"] += 1

    def _apply_backpressure(self) -> None:
        # 在 dispatch loop 内调用，语义同上（队列只增不减时才会进来）
        self._apply_backpressure_inline()

    # -- 持久化与回放 ------------------------------------------------------------------

    def _persist_event(self, event: NexoraEvent) -> None:
        try:
            self.storage.execute(
                "INSERT OR IGNORE INTO events(event_id, schema_version, event_type, source, target, "
                "correlation_id, occurred_at, received_at, payload_json) VALUES (?,?,?,?,?,?,?,?,?)",
                (event.event_id, event.schema_version, event.event_type, event.source, event.target,
                 event.correlation_id, event.occurred_at, event.received_at,
                 json.dumps(event.payload, ensure_ascii=False, default=str)),
            )
        except Exception as exc:
            if self.logger:
                self.logger.warning("event_bus", "persist event failed", event_id=event.event_id, error=str(exc))

    def replay(self, *, since: Optional[float] = None, limit: int = 1000,
               mark_replayed: bool = True) -> List[NexoraEvent]:
        """从持久化事件流回放（方案 4.5：可选持久化与事件回放）。"""
        if self.storage is None:
            raise EventError("replay requires persist=True with storage", module="event_bus")
        where = "occurred_at >= ?" if since is not None else "1=1"
        params: List[Any] = [since] if since is not None else []
        rows = self.storage.query_all(
            f"SELECT * FROM events WHERE {where} ORDER BY seq ASC LIMIT ?", params + [limit]
        )
        out: List[NexoraEvent] = []
        for r in rows:
            try:
                payload = json.loads(r["payload_json"])
            except (TypeError, json.JSONDecodeError):
                payload = {}
            ev = NexoraEvent.from_dict(
                {
                    "event_id": r["event_id"], "schema_version": r["schema_version"],
                    "event_type": r["event_type"], "source": r["source"], "target": r["target"],
                    "correlation_id": r["correlation_id"], "occurred_at": r["occurred_at"],
                    "received_at": r["received_at"], "payload": payload,
                },
                replayed=mark_replayed,
            )
            out.append(ev)
            if mark_replayed:
                self._stats["replayed"] += 1
                self._enqueue(ev)
        return out

    # -- 分发循环 -----------------------------------------------------------------------

    async def start(self) -> None:
        if self._started:
            return
        self._started = True
        self._running = True
        # 补投缓冲事件
        buffered = list(self._queue)
        self._queue.clear()
        for ev in buffered:
            self._queue.append(ev)
        self._task = asyncio.ensure_future(self._dispatch_loop())
        if self.logger:
            self.logger.info("event_bus", "started", max_queue=self.max_queue, persist=self.persist)

    async def stop(self, *, drain_timeout: float = 3.0) -> None:
        if not self._started:
            return
        self._running = False
        deadline = time.time() + drain_timeout
        # 尽力排空队列（有界时间），再停任务
        while self._queue and time.time() < deadline:
            await asyncio.sleep(0.01)
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None
        self._started = False
        if self.logger:
            self.logger.info("event_bus", "stopped", stats=dict(self._stats))

    @property
    def running(self) -> bool:
        return self._running and self._task is not None and not self._task.done()

    async def _dispatch_loop(self) -> None:
        while True:
            if not self._queue:
                await asyncio.sleep(0.005)
                continue
            event = self._queue.popleft()
            await self._deliver(event)

    async def _deliver(self, event: NexoraEvent) -> None:
        matched = [s for s in list(self._subs) if self._matches(s, event)]
        for sub in matched:
            await self._deliver_to(sub, event)
        self.mark_processed(event.event_id)

    @staticmethod
    def _matches(sub: Subscription, event: NexoraEvent) -> bool:
        if sub.pattern and not (fnmatch.fnmatchcase(event.event_type, sub.pattern)
                                or event.event_type == sub.pattern):
            return False
        if sub.target and sub.target != "*" and sub.target != event.target:
            # 无 target 的事件（广播）任何订阅者都可收；有 target 的事件只给匹配方
            if event.target:
                return False
        return True

    async def _deliver_to(self, sub: Subscription, event: NexoraEvent) -> None:
        attempts = 0
        last_error = ""
        while attempts <= sub.max_retries:
            attempts += 1
            try:
                result = sub.handler(event)
                if asyncio.iscoroutine(result) or isinstance(result, Awaitable):  # type: ignore[arg-type]
                    await result
                self._stats["delivered"] += 1
                if attempts > 1:
                    self._stats["retried"] += 1
                return
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                if attempts <= sub.max_retries:
                    await asyncio.sleep(min(0.05 * (2 ** (attempts - 1)), 0.5))
        self._dead_letters.append(DeadLetter(event, sub.sub_id, last_error, attempts))
        self._stats["dead_lettered"] += 1
        if self.logger:
            self.logger.error("event_bus", "subscriber failed, moved to dead letter",
                              event_type=event.event_type, subscriber=sub.sub_id,
                              attempts=attempts, error=last_error)

    # -- 观测 ---------------------------------------------------------------------------

    def dead_letters(self, limit: int = 100) -> List[Dict[str, Any]]:
        return [d.to_dict() for d in self._dead_letters[-limit:]]

    def stats(self) -> Dict[str, Any]:
        return {**self._stats, "by_type": dict(self._by_type),
                "queue_size": len(self._queue), "subscriptions": len(self._subs),
                "dead_letter_size": len(self._dead_letters)}

    def clear_dead_letters(self) -> int:
        n = len(self._dead_letters)
        self._dead_letters.clear()
        return n


# _seen 去重表的并发保护锁（publish 可能来自任意线程）
_SEEN_LOCK = threading.Lock()


def _dict_lock() -> threading.Lock:
    return _SEEN_LOCK


__all__ = ["EventBus", "NexoraEvent", "Subscription", "DeadLetter", "EVENT_SCHEMA_VERSION"]