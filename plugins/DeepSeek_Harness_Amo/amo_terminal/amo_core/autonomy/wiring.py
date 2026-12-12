# -*- coding: utf-8 -*-
"""自主生命循环接线 2026-12-07（系统 09 attach 入口）。

把 autonomy 包接到 live 插件上：

- GoalDriver + AutonomyPlatformClient（fail-open 同步）；
- ActionPermissionGate（三级矩阵，裁决前最后一闸）；
- LightweightScheduler（时间/事件/状态，纯规则 tick）；
- BehaviorClosedLoop（行为十步闭环）；
- LifeCycleOrchestrator（三模式）+ ReflectionPipeline（深度反思）；
- 实时模式：事件总线的 USER_MESSAGE/BOT_MESSAGE → interrupt 标记
  （实时优先，自主循环让位）+ 调度器事件分发。

``attach(plugin)`` 幂等；任何一步失败只降级（autonomy 不可用≠插件不可用），
绝不把异常抛进插件初始化。
"""

from __future__ import annotations

import logging
import time
from typing import Any

from . import client as _client_mod
from . import cycle as _cycle_mod
from . import permissions as _perm_mod
from . import reflection as _reflect_mod
from . import scheduler as _sched_mod
from ..behavior import closed_loop as _loop_mod
from ..behavior import goals as _goals_mod

try:
    from astrbot.api import logger  # type: ignore
except Exception:  # pragma: no cover - 测试环境无 astrbot
    import logging as _logging
    logger = _logging.getLogger("amo.autonomy")

ATTR = "amo_autonomy"


def _owner_of(plugin) -> str:
    for attr in ("owner_entity_id", "owner", "amo_owner"):
        value = getattr(plugin, attr, None)
        if value:
            return str(value)
    return "amo"


def attach(plugin) -> dict | None:
    """给插件挂上 autonomy 套件；返回套件 dict（挂失败返回 None）。"""
    existing = getattr(plugin, ATTR, None)
    if existing:
        return existing
    try:
        return _build(plugin)
    except Exception as exc:
        try:
            logger.debug("[amo] autonomy 挂载跳过: %s" % exc)
        except Exception:
            pass
        return None


def _build(plugin) -> dict:
    now = time.time

    # ① 平台客户端 + 目标驱动（fail-open 同步）
    platform = _client_mod.AutonomyPlatformClient()
    driver = _goals_mod.GoalDriver(clock=now)
    if platform.enabled:
        _client_mod.sync_driver(platform, driver, owner=_owner_of(plugin))

    # ② 权限闸（三级矩阵）
    gate = _perm_mod.ActionPermissionGate(clock=now)

    # ③ 调度器（纯规则 tick；预算默认 3 次模型调用/轮）
    scheduler = _sched_mod.LightweightScheduler(clock=now, budget_limit=3)

    # ④ 行为闭环（权限闸接入；经历/人格写入接 psyche）
    loop = _loop_mod.BehaviorClosedLoop(
        goal_driver=driver, gate=gate, clock=now,
        persona_updater=_persona_updater(plugin),
        behavior_memory=_behavior_memory(plugin),
    )

    # ⑤ 反思管线（REVIEW 来源目标调整；人格输入恒为提案）
    reflection = _reflect_mod.ReflectionPipeline(
        goal_driver=driver, clock=now)

    # ⑥ 生命循环编排器（三模式；实时优先）
    interrupt_flag = {"raised": False}

    def _interrupt_check() -> bool:
        if interrupt_flag["raised"]:
            interrupt_flag["raised"] = False
            return True
        return False

    orchestrator = _cycle_mod.LifeCycleOrchestrator(
        clock=now,
        interrupt_check=_interrupt_check,
        reflector=lambda cycle: reflection.run(force=True),
        on_cycle=_cycle_recorder(plugin, platform),
        goal_generator=_goal_generator(driver),
        attention=_attention(driver),
    )

    suite = {
        "platform": platform, "driver": driver, "gate": gate,
        "scheduler": scheduler, "loop": loop,
        "reflection": reflection, "orchestrator": orchestrator,
        "interrupt_flag": interrupt_flag,
    }
    try:
        setattr(plugin, ATTR, suite)
    except Exception:
        pass

    # ⑦ 事件总线接入：实时触发（USER_MESSAGE 等）→ interrupt + 事件分发
    _wire_events(plugin, scheduler, interrupt_flag)

    # ⑧ 自主心跳接入：ticker 的 _tick_slow 可调用 autonomous_tick(plugin)
    scheduler.schedule_every("autonomy_cycle", 1800.0, intent="tick",
                             payload={"mode": "autonomous"})
    try:
        logger.info("[amo] 自主生命循环已挂载（goals=%d，矩阵=%d 项）"
                    % (len(driver.goals),
                       len(_perm_mod.AUTONOMOUS_ACTIONS)
                       + len(_perm_mod.AUTHORIZED_ACTIONS)
                       + len(_perm_mod.FORBIDDEN_ACTIONS)))
    except Exception:
        pass
    return suite


# ---------------------------------------------------------------------------
# 钩子适配（全部 fail-open / 可注入）
# ---------------------------------------------------------------------------


def _event_bus(plugin):
    for attr in ("amo_event_bus", "event_bus"):
        bus = getattr(plugin, attr, None)
        if bus is not None:
            return bus
    state = getattr(plugin, "amo_state", None)
    return getattr(state, "event_bus", None)


def _wire_events(plugin, scheduler, interrupt_flag) -> None:
    bus = _event_bus(plugin)
    if bus is None or not hasattr(bus, "subscribe"):
        return

    def _realtime(event, state):
        kind = str(getattr(event, "kind", "") or "")
        # 实时模式：用户消息到达 → 自主循环让位（实时优先）
        if kind in ("USER_MESSAGE", "BOT_MESSAGE"):
            interrupt_flag["raised"] = True
        scheduler.notify_event(kind, {"source": getattr(event, "source", "")})
        return None

    try:
        bus.subscribe("*", _realtime)
    except Exception:
        pass


def _persona_updater(plugin):
    """psyche.note_outcome 适配（闭环第⑩步：经历/教训 → 人格记忆）。"""
    def _update(kind, ok, *, umo="", topic="", note="", lesson=""):
        try:
            from .. import state_wiring as _sw
            psyche = _sw.psyche_of(plugin)
            if psyche is None:
                return None
            return psyche.note_outcome(kind, bool(ok), umo=umo, topic=topic,
                                       note=note, lesson=lesson)
        except Exception:
            return None
    return _update


def _behavior_memory(plugin):
    try:
        from .. import state_wiring as _sw
        engine = getattr(plugin, "amo_state", None)
        behavior = getattr(engine, "behavior", None) if engine else None
        if behavior is not None:
            return behavior
    except Exception:
        pass
    return None


def _goal_generator(driver):
    """注意力需求 → 目标（规则：worth_forming 通过才形成）。"""
    def _generate(needs):
        for need in (needs or [])[:4]:
            if not isinstance(need, dict):
                continue
            worth, _reason = driver.worth_forming(need)
            if not worth:
                continue
            source = str(need.get("source") or "PROBLEM_FOUND").upper()
            try:
                goal = _goals_mod.Goal(
                    title=str(need.get("title") or need.get("kind") or "目标"),
                    source=source if source in _goals_mod.GOAL_SOURCES
                    else "PROBLEM_FOUND",
                    priority=int(need.get("priority") or 3),
                    deadline=need.get("deadline"),
                    success_criteria=str(need.get("success_criteria") or ""),
                )
            except _goals_mod.GoalError:
                continue
            driver.upsert(goal)
            return goal
        return None
    return _generate


def _attention(driver):
    """注意力/需求：活跃目标本身就是最优先的「需求」（目标驱动的核心）。"""
    def _attend(internal):
        out = []
        for goal in driver.open_goals()[:6]:
            out.append({
                "title": goal.title,
                "source": goal.source,
                "priority": goal.priority,
                "deadline": goal.deadline,
                "success_criteria": goal.success_criteria,
                "kind": "goal_attention",
            })
        return out
    return _attend


def _cycle_recorder(plugin, platform):
    def _record(cycle_dict):
        if not platform.enabled:
            return
        try:
            platform.record_cycle(_owner_of(plugin), cycle_dict)
        except Exception:
            pass
    return _record


def autonomous_tick(plugin) -> dict | None:
    """ticker 接入点：心跳里调用（纯规则，0 模型调用；模型工作返回给上层）。

    返回 {"due": [...], "model_work": [...], "cycle": <LifeCycle|None>}；
    编排器跑一轮自主循环（预算内），结果落平台（fail-open）。
    """
    suite = getattr(plugin, ATTR, None)
    if not suite:
        return None
    scheduler = suite["scheduler"]
    orchestrator = suite["orchestrator"]
    try:
        due = scheduler.tick()
        model_work = scheduler.run_rule_items(due)
        cycle = None
        # 每 10 次 tick 跑一轮自主循环（1800s 周期项只作触发信号）
        due_keys = {item.key for item in due}
        if "autonomy_cycle" in due_keys:
            cycle = orchestrator.run(mode="autonomous", trigger_kind="scheduler")
        return {"due": [i.to_dict() for i in due],
                "model_work": [i.to_dict() for i in model_work],
                "cycle": cycle.to_dict() if cycle else None}
    except Exception as exc:
        try:
            logger.debug("[amo] autonomy tick 失败: %s" % exc)
        except Exception:
            pass
        return None


def reflection_tick(plugin, *, force: bool = False) -> dict | None:
    """深度反思接入点（低频，默认每日 1 次；空闲才跑）。"""
    suite = getattr(plugin, ATTR, None)
    if not suite:
        return None
    reflection = suite["reflection"]
    try:
        result = reflection.run(force=force)
        if result and suite["platform"].enabled:
            suite["platform"].record_reflection(_owner_of(plugin), result)
        return result
    except Exception:
        return None


__all__ = ["attach", "autonomous_tick", "reflection_tick", "ATTR"]