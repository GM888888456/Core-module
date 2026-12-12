# -*- coding: utf-8 -*-
"""模拟纪律（抄自 astrbot_plugin_kurumi_simulator，两块可直接复用的策略）。

kurumi 的「角色模拟」主体是外汇交易台，交易账本对我们没用；但它有两条
与题材无关、验证过的纪律，收进来做成纯策略对象：

1. **补写截止纪律**（diary/writer.py PROMPT）：补写过去的日记/摘要时，
   只能依据截止时间以前的事实，不能用后来的信息假装当时就知道。
   我们的 ticker._maybe_chat_digest 补写路径目前没这条——补写时把
   「现在在做什么/穿着什么」当事实喂给模型，模型会拿补写时刻的状态
   倒推当时的自己。BACKFILL_CUTOFF_RULE 就是这条纪律的提示词文案，
   接线时并进补写 prompt 即可。

2. **决策闸门**（agent/decisions.py DecisionService）：手动、定时、风险
   触发共用一条持久队列，三件事值得抄——
   * 每实例只允许一个 pending（唯一索引，新事件 merge 进旧事件，不堆叠）；
   * 小时频率上限（按最近 N 次尝试的时间戳判）；
   * 崩溃恢复：running 状态的任务，若已有更新的 pending 就标 interrupted
     并 merge，否则回到 pending 继续（重启不重放旧任务）。
   DecisionGate 把这三条做成无存储的策略对象：调用方拿 dict 当队列状态，
   gate 只做判定/合并/恢复，不碰 DB。我们的主动消息/看盘式后台任务将来
   要加频率闸时直接套。

纯标准库，不 import astrbot，方便单测。
"""
from __future__ import annotations

import time

# ---------------------------------------------------------------------------
# 1. 补写截止纪律（提示词文案，照 kurumi writer.PROMPT 那句改写成我们的语境）
# ---------------------------------------------------------------------------

BACKFILL_CUTOFF_RULE = (
    "只依据截止时间以前的事实。补写时不能使用补写时刻之后的聊天、当前的"
    "状态或后来的事情来假装当时就知道；补写时刻正在做的事（在哪、在做什么、"
    "穿着什么）不属于过去那一小时，不能写进去。"
)

# ---------------------------------------------------------------------------
# 2. 决策闸门（kurumi DecisionService 的无存储版）
# ---------------------------------------------------------------------------

#: 默认小时上限（kurumi decision_settings 同口径：每小时最多 N 次尝试）。
DEFAULT_HOURLY_LIMIT = 6


class DecisionGate:
    """主动/后台任务的频率与队列策略。

    队列状态就是一个可序列化 dict::

        {"pending": {"trigger": ..., "events": [...], "created": ts} | None,
         "running": {...} | None,
         "attempts": [ts, ...]}          # 最近若干次尝试时间戳

    gate 不存任何东西：每个方法收状态、返回（新状态, 决定）。调用方决定
    何时落库。语义对齐 kurumi：

    * ``enqueue``：已有 pending 就把新 trigger/events merge 进去（不违反
      单 pending），没有就新建；
    * ``next_allowed``：按最近 hourly_limit 次尝试的最早时间判小时上限；
    * ``recover``：重启后 running 的任务——已有 pending 则标 interrupted
      并 merge 事件，否则回 pending。
    """

    def __init__(self, hourly_limit=DEFAULT_HOURLY_LIMIT, attempt_window=3600.0):
        self.hourly_limit = int(hourly_limit)
        self.attempt_window = float(attempt_window)

    # -- 入队（单 pending + merge） ---------------------------------------
    def enqueue(self, state, trigger, events=None, now=None):
        """把一次触发放进队列。返回 (新状态, 是否新建)。"""
        now = float(now if now is not None else time.time())
        events = list(events or [])
        state = dict(state or {})
        attempts = list(state.get("attempts") or [])
        pending = state.get("pending")
        if isinstance(pending, dict):
            # 已有 pending：merge，不堆叠（kurumi 的 unique index 语义）。
            merged = list(pending.get("events") or [])
            for item in events:
                if item not in merged:
                    merged.append(item)
            pending = dict(pending)
            pending["events"] = merged
            pending["trigger"] = pending.get("trigger") or trigger
            state["pending"] = pending
            state["attempts"] = attempts
            return state, False
        state["pending"] = {"trigger": str(trigger or ""), "events": events,
                            "created": now}
        state["attempts"] = attempts
        return state, True

    # -- 频率闸 -------------------------------------------------------------
    def next_allowed(self, state, now=None):
        """小时上限判定。返回 (是否放行, 下次可放行时刻或 0.0)。

        口径照 kurumi next_allowed：取最近 hourly_limit 次尝试，若次数已满，
        最早的那次还在窗口内就不放行；放行时刻 = 最早那次 + 窗口。
        """
        now = float(now if now is not None else time.time())
        attempts = sorted(float(t) for t in ((state or {}).get("attempts") or []))
        if len(attempts) < self.hourly_limit:
            return True, 0.0
        earliest = attempts[-self.hourly_limit]
        if now - earliest >= self.attempt_window:
            return True, 0.0
        return False, earliest + self.attempt_window

    def record_attempt(self, state, now=None):
        """记一次尝试（无论成败），保持窗口长度 = hourly_limit + 余量。"""
        now = float(now if now is not None else time.time())
        state = dict(state or {})
        attempts = list(state.get("attempts") or []) + [now]
        keep = self.hourly_limit + 4
        state["attempts"] = attempts[-keep:]
        return state

    # -- 崩溃恢复 ------------------------------------------------------------
    def recover(self, state, now=None):
        """重启恢复：running → interrupted(merge 进 pending) 或回 pending。

        返回 (新状态, 动作标签)：动作 ∈ {"interrupted", "resumed", "none"}。
        """
        now = float(now if now is not None else time.time())
        state = dict(state or {})
        running = state.get("running")
        if not isinstance(running, dict):
            return state, "none"
        pending = state.get("pending")
        if isinstance(pending, dict):
            # 已有更新的 pending：running 标 interrupted，事件 merge 过去。
            merged = list(pending.get("events") or [])
            for item in running.get("events") or []:
                if item not in merged:
                    merged.append(item)
            pending = dict(pending)
            pending["events"] = merged
            state["pending"] = pending
            state["interrupted"] = dict(running)
            state.pop("running", None)
            return state, "interrupted"
        # 没有 pending：running 回 pending 继续（不重放，只续跑）。
        state["pending"] = running
        state.pop("running", None)
        return state, "resumed"

    # -- 消费 -----------------------------------------------------------------
    def take_pending(self, state, now=None):
        """取出 pending 转入 running（调用方执行完调 finish）。"""
        now = float(now if now is not None else time.time())
        state = dict(state or {})
        pending = state.get("pending")
        if not isinstance(pending, dict):
            return state, None
        state.pop("pending", None)
        running = dict(pending)
        running["started"] = now
        state["running"] = running
        return state, running

    def finish(self, state, result=""):
        """任务结束：清 running，保留 attempts（频率闸继续生效）。"""
        state = dict(state or {})
        state.pop("running", None)
        if result:
            state["last_result"] = str(result)[:200]
        return state


__all__ = ["BACKFILL_CUTOFF_RULE", "DEFAULT_HOURLY_LIMIT", "DecisionGate"]