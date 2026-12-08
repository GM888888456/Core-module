# -*- coding: utf-8 -*-
"""scheduler.py 回归测试——TaskCancelledError 分支修复（2026-12-08，Agent008 发现）。

原 bug：TaskCancelledError 分支漏 _release_fire_key/_persist_task 且不 return，
穿透到通用终态路径，导致：
1. fire_key 滞留 _active_fire_keys（同 key 任务永不再触发）；
2. CANCELLED 被通用终态路径覆写为 FAILED、run 记录被二次 finish；
3. 统计双计（cancelled+1 且 failed+1）、run_count 误增；
4. 周期任务取消后被重新压堆（取消失效）。
"""
from __future__ import annotations

import nucleus.terminal.scheduler as sch
from nucleus.terminal.errors import TaskCancelledError
from nucleus.terminal.scheduler import TaskKind, TaskScheduler, TaskSpec, TaskState


def _make_scheduler() -> TaskScheduler:
    return TaskScheduler(storage=None, event_bus=None)


def test_task_cancelled_error_releases_fire_key_and_keeps_state(run_async):
    sched = _make_scheduler()

    async def handler():
        raise TaskCancelledError("用户取消")

    sched.register_handler("cancel_me", handler)
    task = TaskSpec(task_id="t-cancel", kind=TaskKind.ONCE.value, handler=handler,
                    handler_ref="cancel_me", policy={})
    # 模拟调度循环已预登记 fire key（真实触发路径的状态）
    sched._active_fire_keys.add("fk-1")

    run_async(sched._run_task(task, attempt=1, fire_key="fk-1"))

    # 1) fire key 已释放（原 bug：永久滞留 → 同 key 任务永不再触发）
    assert "fk-1" not in sched._active_fire_keys
    # 2) 状态保持 CANCELLED（原 bug：被通用终态路径覆写为 FAILED）
    assert task.state == TaskState.CANCELLED.value
    # 3) 统计不双计（原 bug：cancelled+1 且 failed+1）
    assert sched._stats["cancelled"] == 1
    assert sched._stats.get("failed", 0) == 0
    # 4) run_count 不误增（原 bug：取消也被计入运行次数）
    assert task.run_count == 0


def test_interval_task_not_rescheduled_after_cancel(run_async):
    """周期任务取消后不得重新压堆（原 bug：通用终态路径 push_heap 无取消守卫）。"""
    sched = _make_scheduler()

    async def handler():
        raise TaskCancelledError("cancel interval")

    sched.register_handler("cancel_iv", handler)
    task = TaskSpec(task_id="t-iv", kind=TaskKind.INTERVAL.value, handler=handler,
                    handler_ref="cancel_iv", schedule={"interval_s": 60}, policy={})
    sched._active_fire_keys.add("fk-2")

    run_async(sched._run_task(task, attempt=1, fire_key="fk-2"))

    assert task.state == TaskState.CANCELLED.value
    assert not sched._heap, "取消的周期任务不得被重新压堆"


def test_generic_exception_still_fails_terminal(run_async):
    """对照：普通异常（非取消）仍走终态 FAILED 路径，修复未误伤。

    max_retries=0 → attempt 1 失败直接进终态路径（确定性，不依赖调度循环）。
    """
    sched = _make_scheduler()
    calls = []

    async def handler():
        calls.append(1)
        raise RuntimeError("boom")

    sched.register_handler("fail_me", handler)
    task = TaskSpec(task_id="t-fail", kind=TaskKind.ONCE.value, handler=handler,
                    handler_ref="fail_me", policy={"max_retries": 0})
    sched._active_fire_keys.add("fk-3")

    run_async(sched._run_task(task, attempt=1, fire_key="fk-3"))

    # 终态 FAILED；fire key 在终态路径释放；取消统计不受污染
    assert len(calls) == 1
    assert task.state == TaskState.FAILED.value
    assert "fk-3" not in sched._active_fire_keys
    assert sched._stats["failed"] == 1
    assert sched._stats.get("cancelled", 0) == 0