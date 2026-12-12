# -*- coding: utf-8 -*-
"""sim_discipline 回归：补写截止纪律文案 + 决策闸门三件事（单 pending/频率/恢复）。"""
from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from amo_core import sim_discipline as sd


# ---------------------------------------------------------------------------
# 补写截止纪律
# ---------------------------------------------------------------------------

def test_backfill_rule_mentions_cutoff():
    rule = sd.BACKFILL_CUTOFF_RULE
    assert "截止时间以前" in rule
    assert "补写" in rule
    # 我们的语境：补写时刻的状态不能倒灌进过去
    assert "补写时刻" in rule


# ---------------------------------------------------------------------------
# 决策闸门：单 pending + merge
# ---------------------------------------------------------------------------

def test_enqueue_single_pending_merge():
    gate = sd.DecisionGate()
    state, created = gate.enqueue({}, "risk", ["止损触发"], now=100.0)
    assert created and state["pending"]["events"] == ["止损触发"]
    # 第二个触发来了：merge 进同一个 pending，不堆叠
    state, created = gate.enqueue(state, "periodic", ["定时看盘", "止损触发"], now=110.0)
    assert not created
    assert state["pending"]["events"] == ["止损触发", "定时看盘"]  # 去重 + 顺序保留


def test_next_allowed_hourly_limit():
    gate = sd.DecisionGate(hourly_limit=3, attempt_window=3600.0)
    state = {}
    for ts in (100.0, 200.0, 300.0):
        ok, _ = gate.next_allowed(state, now=ts + 1)
        assert ok
        state = gate.record_attempt(state, now=ts)
    # 3 次已满，最早一次（100）还在窗口内 → 不放行
    ok, next_at = gate.next_allowed(state, now=2000.0)
    assert not ok
    assert next_at == 100.0 + 3600.0
    # 窗口过了 → 放行
    ok, _ = gate.next_allowed(state, now=100.0 + 3600.0 + 1)
    assert ok


def test_recover_running_merges_or_resumes():
    gate = sd.DecisionGate()
    # 情况一：已有更新的 pending → running 标 interrupted 并 merge
    state = {
        "pending": {"trigger": "manual", "events": ["新事件"], "created": 300.0},
        "running": {"trigger": "risk", "events": ["旧事件"], "started": 250.0},
    }
    state, action = gate.recover(state, now=310.0)
    assert action == "interrupted"
    assert "running" not in state
    assert state["interrupted"]["trigger"] == "risk"
    assert state["pending"]["events"] == ["新事件", "旧事件"]
    # 情况二：没有 pending → running 回 pending 续跑
    state = {"running": {"trigger": "risk", "events": ["旧事件"], "started": 250.0}}
    state, action = gate.recover(state, now=310.0)
    assert action == "resumed"
    assert state["pending"]["trigger"] == "risk"
    # 情况三：没有 running → 什么都不做
    state, action = gate.recover({"pending": None}, now=310.0)
    assert action == "none"


def test_take_and_finish_keeps_attempts():
    gate = sd.DecisionGate(hourly_limit=2)
    state = gate.record_attempt({}, now=100.0)
    state, running = gate.take_pending(state, now=101.0)
    # 没有 pending 时 take 返回 None，状态不变
    assert running is None
    state = gate.enqueue(state, "risk", ["x"], now=102.0)[0]
    state, running = gate.take_pending(state, now=103.0)
    assert running and running["trigger"] == "risk"
    state = gate.finish(state, result="ok")
    assert "running" not in state
    # 频率闸的尝试记录不能因为任务结束被清掉
    assert len(state["attempts"]) == 1


def test_state_is_plain_dict_serializable():
    import json
    gate = sd.DecisionGate()
    state = gate.enqueue({}, "risk", ["x"], now=1.0)[0]
    state = gate.record_attempt(state, now=2.0)
    clone = json.loads(json.dumps(state))
    ok, _ = gate.next_allowed(clone, now=3.0)
    assert ok