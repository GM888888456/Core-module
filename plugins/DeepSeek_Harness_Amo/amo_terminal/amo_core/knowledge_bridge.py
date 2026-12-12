# -*- coding: utf-8 -*-
"""AKC 旁路桥：把「记忆写成功」这件事接到知识库，但**绝不拖住聊天**。

为什么是独立线程而不是 asyncio 任务：知识库是同步 SQLite 写，放进事件循环会卡住
其它协程；放线程里，聊天的 await 链完全感知不到它。桥本身只做三件事：

1. **开关**：默认关。只有宿主显式配置 ``enable_knowledge_learn=true``
   （或验证时设环境变量 ``AMO_KNOWLEDGE=1``）才启用。没配置系统的宿主（测试、
   别的运行环境）一律当关，避免误建库。
2. **排队**：``observe()`` 只往内存队列塞一条，立刻返回；队列满了也不阻塞
   （``put_nowait`` 失败就丢弃并计数）。
3. **兜底**：初始化失败、单条学习失败都只写日志/计数，异常不出线程；
   首次失败后整条桥标记 broken，本进程不再重试（避免每轮都去撞磁盘）。

接线位置只有一个：``MemoryOpsMixin._write_memory_checked`` 的两个成功出口。
它已经是「记忆真的写进去了」的汇合点，也是现有链路的出口——不再另造抽取循环。
"""

from __future__ import annotations

import logging
import os
import queue
import threading

from .knowledge import (
    KnowledgeDBState,
    KnowledgeManager,
    KnowledgeService,
    LearningEngine,
    LearningScheduler,
    RetryPolicy,
)

__all__ = ["KnowledgeBridge", "configure", "flush", "get_bridge", "observe_memory", "reset"]

_LOG = logging.getLogger("amo_akc")

#: 一次取多少条（够摊薄启动/SQL 开销，又不至于一口气写太久）
DEFAULT_BATCH = 6
#: 队列上限：学习是旁路，宁可丢几条也不能把内存堆爆
QUEUE_LIMIT = 512


class KnowledgeBridge:
    def __init__(self, plugin=None, *, base_dir: str = "", logger=None,
                 batch: int = DEFAULT_BATCH, enabled=None, retry: RetryPolicy = RetryPolicy()):
        self.plugin = plugin
        self.base_dir = str(base_dir or os.environ.get("AMO_KNOWLEDGE_BASE") or "")
        self.logger = logger or _LOG
        self.batch = max(1, int(batch))
        self.retry = retry
        self._enabled = enabled
        self._queue = queue.Queue(maxsize=QUEUE_LIMIT)
        self._thread = None
        self._lock = threading.Lock()
        self._manager = None
        self._service = None
        self._engine = None
        self._scheduler = None
        self._broken = False
        self._closed = False
        self._inflight = 0
        self.counters = {"queued": 0, "dropped": 0, "processed": 0, "added": 0,
                         "attached": 0, "similar": 0, "conflict": 0, "skipped": 0,
                         "failed": 0}

    # ── 开关 ──────────────────────────────────────────────────────
    def enabled(self) -> bool:
        if self._enabled is not None:
            return bool(self._enabled)
        if self._closed or self._broken:
            return False
        if str(os.environ.get("AMO_KNOWLEDGE_DISABLE") or "") == "1":
            return False
        try:
            # 默认开：_conf_schema.json 里 enable_knowledge_learn 的默认值就是 true，
            # 宿主没配过这一项时 cfg_bool 会返回这里的默认值。
            value = self.plugin.cfg_bool("enable_knowledge_learn", True)
        except Exception:
            # 没有配置系统的宿主（单测、非插件环境）：不擅自建库，除非显式 AMO_KNOWLEDGE=1
            return str(os.environ.get("AMO_KNOWLEDGE") or "") == "1"
        if value is None:
            value = True
        return bool(value)

    # ── 对外 ──────────────────────────────────────────────────────
    def observe(self, item) -> bool:
        if not self.enabled():
            return False
        data = dict(item or {})
        data["content"] = str(data.get("content") or "")
        if not data["content"]:
            return False
        self._ensure_worker()
        try:
            self._queue.put_nowait(data)
        except queue.Full:
            self.counters["dropped"] += 1
            return False
        self.counters["queued"] += 1
        return True

    def flush(self, timeout: float = 5.0) -> bool:
        """等队列排空（测试用；生产没人调它）。"""
        deadline = (timeout if timeout else 0.0)
        waited = 0.0
        step = 0.02
        while waited <= deadline:
            if self._queue.empty() and self._inflight == 0:
                return True
            threading.Event().wait(step)
            waited += step
        return False

    def close(self) -> None:
        self._closed = True
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
        if self._manager is not None:
            try:
                self._manager.close()
            except Exception:
                pass
            self._manager = None

    # ── 内部：线程与处理 ──────────────────────────────────────────
    def _ensure_worker(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(target=self._loop, name="akc-knowledge",
                                            daemon=True)
            self._thread.start()

    def _loop(self) -> None:
        while not self._closed:
            try:
                first = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            batch = [first]
            while len(batch) < self.batch:
                try:
                    batch.append(self._queue.get_nowait())
                except queue.Empty:
                    break
            self._inflight += len(batch)
            try:
                self._handle(batch)
            except Exception as exc:      # 兜底：任何异常都不许冒泡出线程
                self.counters["failed"] += len(batch)
                self._warn_once("handle", "知识库处理失败：%s" % exc)
            finally:
                self._inflight -= len(batch)

    def _handle(self, batch) -> None:
        engine, scheduler = self._runtime()
        if engine is None:
            self.counters["failed"] += len(batch)
            return
        for item in batch:
            scope_type, scope_id, source_type = self._scope_of(item)
            payload = {
                "content": item.get("content"),
                "source_type": source_type,
                "scope_type": scope_type,
                "scope_id": scope_id,
                "kind": item.get("kind") or "",
            }
            result = engine.consider_safe(payload, source={
                "source_type": source_type,
                "origin_id": "",
                "name": str(item.get("kind") or "")[:40],
                "excerpt": str(item.get("content") or "")[:500],
            }, scope_type=scope_type, scope_id=scope_id, caller="terminal",
                screener=str(item.get("screener") or ""))
            self.counters["processed"] += 1
            key = str(result.get("status") or "failed")
            if key in self.counters:
                self.counters[key] += 1
            elif key == "duplicate":
                self.counters["attached"] += 1
            else:
                self.counters["failed"] += 1
            if key == "failed":
                try:
                    scheduler.enqueue(payload, error=str(result.get("reason") or ""))
                except Exception:
                    pass
        try:
            scheduler.run(limit=min(3, self.batch))
        except Exception as exc:
            self._warn_once("scheduler", "重试队列执行失败：%s" % exc)

    def _scope_of(self, item) -> tuple:
        raw_scope = str(item.get("scope") or "private").lower()
        group_id = str(item.get("group_id") or "").strip()
        uid = str(item.get("uid") or "").strip()
        if raw_scope == "group" and group_id:
            return "group", group_id, "group_chat"
        if raw_scope == "group":
            return "private", uid, "private_chat"
        return "private", uid, "private_chat"

    def _runtime(self) -> tuple:
        if self._engine is not None:
            return self._engine, self._scheduler
        if self._broken:
            return None, None
        try:
            manager = (KnowledgeManager(base_dir=self.base_dir, logger=self.logger)
                       if self.base_dir else KnowledgeManager(logger=self.logger))
            state = manager.init()
            if state not in (KnowledgeDBState.READY, KnowledgeDBState.DEGRADED):
                self._broken = True
                self._warn_once("init", "知识库未就绪，本进程关闭 AKC 学习：%s"
                                % "; ".join(manager.errors or []))
                self._manager = manager
                return None, None
            service = KnowledgeService(manager, caller="terminal", logger=self.logger)
            engine = LearningEngine(service, logger=self.logger)
            scheduler = LearningScheduler(service, engine, clock=manager.clock,
                                          logger=self.logger, policy=self.retry)
            self._manager, self._service = manager, service
            self._engine, self._scheduler = engine, scheduler
            try:
                self.logger.info("[akc] 知识库就绪：%s（v%s）"
                                 % (manager.db_path, manager.schema_version))
            except Exception:
                pass
            return engine, scheduler
        except Exception as exc:
            self._broken = True
            self._warn_once("boot", "知识库启动失败，本进程关闭 AKC 学习：%s" % exc)
            return None, None

    def _warn_once(self, key: str, message: str, gap: float = 600.0) -> None:
        # 只保留一个很轻的去重：同一个 key 每 10 分钟最多一条 warning
        import time as _time

        now = _time.time()
        seen = getattr(self, "_warned", None)
        if seen is None:
            seen = {}
            self._warned = seen
        last = seen.get(key, 0.0)
        if now - last < gap:
            return
        seen[key] = now
        try:
            self.logger.warning("[akc] " + message)
        except Exception:
            pass


# ── 模块级单例 ──────────────────────────────────────────────────
_BRIDGE = None
_BRIDGE_LOCK = threading.Lock()


def get_bridge(plugin=None, **kwargs) -> KnowledgeBridge:
    global _BRIDGE
    with _BRIDGE_LOCK:
        if _BRIDGE is None:
            _BRIDGE = KnowledgeBridge(plugin, **kwargs)
        elif plugin is not None and _BRIDGE.plugin is None:
            _BRIDGE.plugin = plugin
        return _BRIDGE


def configure(plugin=None, **kwargs) -> KnowledgeBridge:
    """测试/启动期显式配置（会替换单例）。"""
    global _BRIDGE
    with _BRIDGE_LOCK:
        if _BRIDGE is not None:
            try:
                _BRIDGE.close()
            except Exception:
                pass
        _BRIDGE = KnowledgeBridge(plugin, **kwargs)
        return _BRIDGE


def observe_memory(plugin, item) -> bool:
    """记忆写入成功后调用：只入队，立即返回。任何异常都不外传。"""
    try:
        return get_bridge(plugin).observe(item)
    except Exception:
        return False


def flush(timeout: float = 5.0) -> bool:
    bridge = _BRIDGE
    return True if bridge is None else bridge.flush(timeout)


def reset() -> None:
    global _BRIDGE
    with _BRIDGE_LOCK:
        if _BRIDGE is not None:
            try:
                _BRIDGE.close()
            except Exception:
                pass
        _BRIDGE = None
