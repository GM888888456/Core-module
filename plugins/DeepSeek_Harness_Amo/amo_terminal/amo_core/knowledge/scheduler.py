# -*- coding: utf-8 -*-
"""重试调度：失败的学习不会消失，也不会无限重试。

用 ``learning_tasks`` 表当队列，好处是**进程重启也不丢**：

- 入队：一条候选材料 + 失败原因，``attempts=0``、``max_attempts=3``；
- 出队：``claim_tasks`` 取 pending 或 failed 且 ``attempts < max_attempts``；
- 每跑一次 attempts+1；到上限后置 failed 并留 last_error（不再被取出）。

没有线程、没有定时器：谁来驱动由调用方决定（P3 由 knowledge_bridge 的
后台线程在每次批量学习后顺手跑一遍；P5 可以挂到 ticker 上）。
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from .database import now_ms
from .models import new_id

__all__ = ["LearningScheduler", "RetryPolicy"]


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 3
    batch: int = 5
    priority: int = 0


class LearningScheduler:
    def __init__(self, service, engine, *, clock=None, logger=None,
                 policy: RetryPolicy = RetryPolicy()):
        self.service = service
        self.engine = engine
        self.clock = clock or now_ms
        self.logger = logger
        self.policy = policy

    # ── 入队 ──────────────────────────────────────────────────────
    def enqueue(self, item, *, error: str = "", priority: int = None,
                caller: str = "terminal") -> str:
        stamp = int(self.clock())
        data = item if isinstance(item, dict) else {"content": str(item or "")}
        task_id = new_id(stamp)
        self.service.repo.insert_task({
            "id": task_id,
            "task_type": "consider",
            "title": str(data.get("content") or "")[:40],
            "goal": "",
            "status": "pending",
            "progress": 0.0,
            "priority": int(self.policy.priority if priority is None else priority),
            "attempts": 0,
            "max_attempts": int(self.policy.max_attempts),
            "last_error": str(error or "")[:300],
            "created_at": stamp,
            "updated_at": stamp,
            "started_at": None,
            "finished_at": None,
            "metadata": json.dumps({"item": data, "caller": caller}, ensure_ascii=False),
        })
        return task_id

    # ── 出队 ──────────────────────────────────────────────────────
    def pending(self) -> int:
        try:
            return int(self.service.db.scalar(
                "SELECT COUNT(*) FROM learning_tasks WHERE status IN ('pending', 'failed') "
                "AND attempts < max_attempts", (), 0) or 0)
        except Exception:
            return 0

    def run(self, limit: int = 0) -> dict:
        summary = {"processed": 0, "done": 0, "failed": 0, "exhausted": 0}
        tasks = self.service.repo.claim_tasks(int(limit or self.policy.batch))
        for task in tasks:
            summary["processed"] += 1
            attempts = int(task.get("attempts") or 0) + 1
            meta = {}
            try:
                meta = json.loads(task.get("metadata") or "{}")
            except (TypeError, ValueError):
                meta = {}
            item = meta.get("item") or {"content": task.get("title") or ""}
            caller = str(meta.get("caller") or "terminal")
            stamp = int(self.clock())
            try:
                self.engine.consider(item, caller=caller)
            except Exception as exc:
                exhausted = attempts >= int(task.get("max_attempts") or 1)
                self.service.repo.update_task(str(task["id"]), {
                    "status": "failed",
                    "attempts": attempts,
                    "updated_at": stamp,
                    "finished_at": stamp if exhausted else None,
                    "last_error": ("%s: %s" % (type(exc).__name__, exc))[:300],
                })
                summary["failed"] += 1
                if exhausted:
                    summary["exhausted"] += 1
                    self._note_exhausted(task, exc)
            else:
                self.service.repo.update_task(str(task["id"]), {
                    "status": "done",
                    "attempts": attempts,
                    "progress": 1.0,
                    "updated_at": stamp,
                    "finished_at": stamp,
                    "last_error": "",
                })
                summary["done"] += 1
        return summary

    def _note_exhausted(self, task: dict, exc: Exception) -> None:
        try:
            self.service.record_event(
                "retry", knowledge_id="", result="exhausted",
                reason="任务 %s 重试到上限：%s" % (task.get("id"), exc),
                metadata={"task_id": task.get("id")})
        except Exception:
            pass
        if self.logger is not None:
            try:
                self.logger.warning("[akc] 学习任务放弃重试：%s（%s）" % (task.get("id"), exc))
            except Exception:
                pass
