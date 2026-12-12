# -*- coding: utf-8 -*-
"""Fact Resolver：把一条新事实落到 NOOP / UPDATE / NEW_EVENT / CONFLICT。

它只做判断，不写库：
- NOOP：和当前状态相同，调用方只刷新 last_seen/confidence；
- UPDATE：明确、可确认的状态变化，写 current_state + history；
- NEW_EVENT：过去发生的事件，写 episodic memory，不动 current_state；
- CONFLICT：模糊/推测/未来计划，保留 current_state，记 possible_change 或证据；
- EVIDENCE：弱证据，累积到阈值后才允许 UPDATE（内部动作，不对外暴露为状态）。

判断不再只看 confidence：
``decision_score = semantic_strength × source_reliability × temporal_certainty``
"""
from __future__ import annotations

#: 对外四种结果
NOOP = "noop"
UPDATE = "update"
NEW_EVENT = "new_event"
CONFLICT = "conflict"

#: 内部：弱证据累计
EVIDENCE = "evidence"

#: UPDATE 的最低 decision_score
UPDATE_THRESHOLD = 0.55

#: 低于这个分只算“证据”，不覆盖
EVIDENCE_THRESHOLD = 0.30

_SOURCE_RELIABILITY = {
    "user_explicit": 1.0,
    "user": 1.0,
    "accumulated": 0.85,
    "inferred": 0.5,
    "bot_commitment": 0.6,
    "bot": 0.3,
    "unknown": 0.3,
}


def _float(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _same(current, fact):
    if not isinstance(current, dict):
        return False
    left = str(current.get("value") or "").strip().lower()
    right = str(fact.get("value") or "").strip().lower()
    if left != right:
        return False
    left_status = str(current.get("status") or "").strip().lower()
    right_status = str(fact.get("status") or "").strip().lower()
    return not left_status or not right_status or left_status == right_status


def decision_score(fact):
    strength = _float((fact or {}).get("strength"), 0.0)
    reliability = _float((fact or {}).get("source_reliability"),
                         _SOURCE_RELIABILITY.get(str((fact or {}).get("source") or ""), 1.0))
    temporal = _float((fact or {}).get("temporal_certainty"), 0.9)
    if strength <= 0:
        strength = _float((fact or {}).get("confidence"), 0.0)
    return round(max(0.0, min(1.0, strength)) *
                 max(0.0, min(1.0, reliability)) *
                 max(0.0, min(1.0, temporal)), 4)


def resolve(fact, current=None, now=0.0):
    """返回动作字符串。

    ``fact`` 必须已规范化：decision/strength/source_reliability/
    temporal_certainty/valid_from/valid_to/topic/slot/value/status。
    """
    if not isinstance(fact, dict):
        return CONFLICT
    decision = str(fact.get("decision") or "update").strip().lower()
    if decision == "event":
        # schedule 是「计划表」，不是 episodic 事件；即使模型写成 event 也落 schedule
        return UPDATE if str(fact.get("topic") or "") == "schedule" else NEW_EVENT
    if decision == "conflict":
        return CONFLICT
    if decision == "noop":
        return NOOP
    if decision == "evidence":
        return EVIDENCE
    if _same(current, fact):
        return NOOP
    # 未来计划不是当前状态；只有 schedule 可以带未来 valid_from
    try:
        valid_from = float(fact.get("valid_from") or 0)
    except (TypeError, ValueError):
        valid_from = 0.0
    if (str(fact.get("topic") or "") != "schedule"
            and valid_from and valid_from > float(now or 0) + 3600):
        return CONFLICT
    score = decision_score(fact)
    if decision == "update" and score >= UPDATE_THRESHOLD:
        return UPDATE
    if score >= UPDATE_THRESHOLD:
        return UPDATE
    if score >= EVIDENCE_THRESHOLD:
        return EVIDENCE
    return CONFLICT


__all__ = ["NOOP", "UPDATE", "NEW_EVENT", "CONFLICT", "EVIDENCE",
           "UPDATE_THRESHOLD", "EVIDENCE_THRESHOLD",
           "decision_score", "resolve"]
