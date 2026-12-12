# -*- coding: utf-8 -*-
"""轻量调度器 2026-12-07（蓝图②-09 / T31）。

管三样东西：**时间 / 事件 / 状态**。核心纪律：

    只有需要理解/推理/规划/反思时才调模型；规则可决的不调。
    纯规则轮次 = 0 次模型调用（验收测试锁死这条）。

实现方式：调度器自己**从不调模型**。它只做便宜的事（到期检查、事件
分发、状态对比、排序、预算记账），把「需要模型」的工作项标出来交给
编排器；编排器按预算消费。没有每秒循环调模型这种事——tick 是纯规则
的，模型工作只在 DECIDING/REFLECTING 等阶段按预算发生。

模型档位（与蓝图④五档对齐的子集）：
    UNDERSTAND 理解 / REASON 推理 / PLAN 规划 / REFLECT 反思 / NONE 规则。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

# ---------------------------------------------------------------------------
# 模型需求分级
# ---------------------------------------------------------------------------

NEED_NONE = "NONE"          # 规则可决：到期/冷却/排序/去重/阈值比较
NEED_UNDERSTAND = "UNDERSTAND"   # 理解：语义线索/事件解释
NEED_REASON = "REASON"            # 推理：复杂决策/价值冲突
NEED_PLAN = "PLAN"                # 规划：分解步骤
NEED_REFLECT = "REFLECT"          # 反思：复盘/人格输入

MODEL_NEEDS = (NEED_NONE, NEED_UNDERSTAND, NEED_REASON, NEED_PLAN, NEED_REFLECT)

#: 意图 → 是否需要模型。规则可决的意图显式列全；未知意图保守按 REASON
#: （不能假设一个没见过的意图是规则可决的）。
_INTENT_NEEDS: dict[str, str] = {
    # --- 规则可决（0 模型调用）---
    "check_due": NEED_NONE,
    "cooldown": NEED_NONE,
    "sort": NEED_NONE,
    "dedupe": NEED_NONE,
    "threshold": NEED_NONE,
    "route": NEED_NONE,
    "state_diff": NEED_NONE,
    "tick": NEED_NONE,
    "permission_check": NEED_NONE,     # 权限矩阵是常量查表
    "commitment_scan": NEED_NONE,
    # --- 需要模型 ---
    "understand": NEED_UNDERSTAND,
    "interpret": NEED_UNDERSTAND,
    "classify": NEED_UNDERSTAND,
    "decide": NEED_REASON,
    "reason": NEED_REASON,
    "evaluate": NEED_REASON,
    "plan": NEED_PLAN,
    "decompose": NEED_PLAN,
    "reflect": NEED_REFLECT,
    "summarize": NEED_REFLECT,
}


def needs_model(intent: str) -> str:
    """意图 → 模型需求档；规则意图返回 NONE。"""
    return _INTENT_NEEDS.get(str(intent or "").strip().lower(), NEED_REASON)


def model_required(need: str) -> bool:
    return need != NEED_NONE


# ---------------------------------------------------------------------------
# 模型调用预算（记入 cycle 记录）
# ---------------------------------------------------------------------------


class ModelBudget:
    """一轮循环内的模型调用预算；用完即止，剩余工作留下轮。"""

    def __init__(self, limit: int = 3):
        self.limit = max(0, int(limit))
        self.used = 0
        self.calls: list[str] = []

    @property
    def remaining(self) -> int:
        return max(0, self.limit - self.used)

    @property
    def exhausted(self) -> bool:
        return self.remaining <= 0

    def consume(self, need: str) -> bool:
        """申请一次模型调用；预算不足返回 False（不消费）。"""
        if not model_required(need):
            return True  # 规则工作不占预算
        if self.exhausted:
            return False
        self.used += 1
        self.calls.append(str(need))
        return True

    def reset(self) -> None:
        self.used = 0
        self.calls = []

    def to_dict(self) -> dict:
        return {"limit": self.limit, "used": self.used,
                "remaining": self.remaining, "calls": list(self.calls)}


# ---------------------------------------------------------------------------
# 触发器与调度器
# ---------------------------------------------------------------------------

TRIGGER_TIME = "time"
TRIGGER_EVENT = "event"
TRIGGER_STATE = "state"


@dataclass
class DueItem:
    """一次 tick 产出的待办工作项（调度器不执行模型工作）。"""

    key: str
    trigger: str                 # time / event / state
    intent: str                  # 意图（needs_model 的输入）
    need: str = NEED_NONE        # 模型需求档
    payload: dict = field(default_factory=dict)
    handler: Callable[..., Any] | None = None   # 规则项的执行体

    @property
    def uses_model(self) -> bool:
        return model_required(self.need)

    def to_dict(self) -> dict:
        return {"key": self.key, "trigger": self.trigger, "intent": self.intent,
                "need": self.need, "payload": dict(self.payload or {})}


class LightweightScheduler:
    """时间/事件/状态三源调度。tick() 纯规则，零模型调用。"""

    def __init__(self, *, clock=None, budget_limit: int = 3):
        self._clock = clock or time.time
        self.budget = ModelBudget(budget_limit)
        self._timers: dict[str, dict] = {}     # key → {at, interval, intent, payload}
        self._event_handlers: dict[str, list] = {}   # kind → [(intent, fn)]
        self._state_getter: Callable[[], dict] | None = None
        self._last_state: dict = {}
        self.pending: list[DueItem] = []
        self.trace: list[dict] = []

    # --- 注册 -----------------------------------------------------------------

    def schedule_at(self, key: str, when: float, *, intent: str = "check_due",
                    interval: float | None = None, payload: dict | None = None) -> None:
        """时间触发：到点产工作项；interval>0 则周期重排。"""
        self._timers[str(key)] = {
            "at": float(when), "interval": float(interval) if interval else None,
            "intent": str(intent or "check_due"), "payload": dict(payload or {}),
        }

    def schedule_every(self, key: str, seconds: float, *, intent: str = "tick",
                       payload: dict | None = None) -> None:
        self.schedule_at(key, self._clock() + float(seconds),
                         intent=intent, interval=float(seconds), payload=payload)

    def on_event(self, kinds, handler: Callable[..., Any], *,
                 intent: str = "understand") -> None:
        """事件触发：总线 emit 某类事件时产工作项/直接跑规则 handler。"""
        if isinstance(kinds, str):
            kinds = (kinds,)
        for kind in kinds:
            self._event_handlers.setdefault(str(kind), []).append(
                (str(intent or "understand"), handler))

    def watch_state(self, getter: Callable[[], dict], *,
                    intent: str = "state_diff") -> None:
        """状态触发：tick 时对比状态快照，变化才产工作项。"""
        self._state_getter = getter
        try:
            self._last_state = dict(getter() or {})
        except Exception:
            self._last_state = {}

    # --- 分发 -----------------------------------------------------------------

    def notify_event(self, kind: str, payload: dict | None = None) -> list[DueItem]:
        """事件总线接入点：实时模式由此进入（USER_MESSAGE 等）。"""
        items: list[DueItem] = []
        kind = str(kind or "")
        for intent, handler in list(self._event_handlers.get(kind, ())):
            need = needs_model(intent)
            item = DueItem(key="event:%s" % kind, trigger=TRIGGER_EVENT,
                           intent=intent, need=need,
                           payload=dict(payload or {}), handler=handler)
            items.append(item)
        # 通配处理器
        for intent, handler in list(self._event_handlers.get("*", ())):
            need = needs_model(intent)
            items.append(DueItem(key="event:*", trigger=TRIGGER_EVENT,
                                 intent=intent, need=need,
                                 payload=dict(payload or {}), handler=handler))
        self.pending.extend(items)
        self._trace("notify_event", {"kind": kind, "items": len(items)})
        return items

    def tick(self, now: float | None = None) -> list[DueItem]:
        """跑一次调度（纯规则）：到期/状态变化 → 工作项；模型项只标记。"""
        now = float(now if now is not None else self._clock())
        due: list[DueItem] = []

        # ① 时间触发
        for key, timer in list(self._timers.items()):
            if now >= float(timer["at"]):
                intent = timer["intent"]
                due.append(DueItem(
                    key=key, trigger=TRIGGER_TIME, intent=intent,
                    need=needs_model(intent), payload=dict(timer["payload"])))
                if timer["interval"]:
                    timer["at"] = now + timer["interval"]
                else:
                    self._timers.pop(key, None)

        # ② 状态触发（变化才报）
        if self._state_getter is not None:
            try:
                snapshot = dict(self._state_getter() or {})
            except Exception:
                snapshot = {}
            if snapshot != self._last_state:
                changed = [k for k, v in snapshot.items()
                           if self._last_state.get(k) != v]
                self._last_state = snapshot
                if changed:
                    due.append(DueItem(
                        key="state:diff", trigger=TRIGGER_STATE,
                        intent="state_diff", need=NEED_NONE,
                        payload={"changed": changed[:16]}))

        # ③ 事件触发累积的工作项
        due.extend(self.pending)
        self.pending = []
        for item in due:
            self._trace("due", item.to_dict())
        return due

    def run_rule_items(self, items: list[DueItem]) -> list[DueItem]:
        """执行不需要模型的工作项；需要模型的返回给编排器。"""
        model_items = []
        for item in items:
            if item.uses_model:
                model_items.append(item)
                continue
            if item.handler is not None:
                try:
                    item.handler(item.payload)
                except Exception:
                    pass  # 一条坏规则不拖垮 tick
        return model_items

    def _trace(self, event: str, payload: dict) -> None:
        self.trace.append({"event": event, "at": self._clock(),
                           "payload": payload})
        del self.trace[:-128]

    def stats(self) -> dict:
        return {
            "timers": len(self._timers),
            "event_kinds": len(self._event_handlers),
            "budget": self.budget.to_dict(),
            "pending": len(self.pending),
        }


__all__ = [
    "LightweightScheduler", "ModelBudget", "DueItem",
    "NEED_NONE", "NEED_UNDERSTAND", "NEED_REASON", "NEED_PLAN", "NEED_REFLECT",
    "MODEL_NEEDS", "needs_model", "model_required",
    "TRIGGER_TIME", "TRIGGER_EVENT", "TRIGGER_STATE",
]