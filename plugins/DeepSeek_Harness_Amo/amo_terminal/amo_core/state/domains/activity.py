# -*- coding: utf-8 -*-
"""活动状态：planned（日程说该做什么）vs actual（其实在做什么）。

用户定的铁律：``actual > planned``。
日程说「在家休息」，不代表她不能正在跟他聊天。
"""

from __future__ import annotations

from .. import transition


def _f(value, default=0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def sync(activity, snap, now=0.0, conversation_status: str = "", asleep=None) -> dict:
    """``asleep=None`` 表示不知道（不覆盖日程）；True/False 是睡眠状态的实况。

    actual > expected 是铁律：日程说「在睡觉」，人却醒着熬夜，那 actual 就是「还没睡」，
    不能因为一条期望把她的主动/拍照/时机全按死。
    """
    snap = snap or {}
    planned = dict(snap.get("activity") or {})
    activity["planned"] = planned
    # P2：日程只说明「按生活规律，她现在大概率在做什么」，不说明「必须做什么」。
    # expected 是这份日程的**期望**（带可信度与这一格允不允许被打扰），
    # actual 才是她真正的现在——两者不相等时，永远以 actual 为准。
    behavior = planned.get("behavior") if isinstance(planned.get("behavior"), dict) else {}
    activity["expected"] = {
        "kind": str(planned.get("category") or ""),
        "label": str(planned.get("activity") or ""),
        "zone": str(planned.get("zone") or ""),
        "confidence": _f(planned.get("confidence"), 0.6),
        "available": bool(behavior.get("available", True)),
        "source": "schedule",
    }
    activity["at"] = _f(now)
    expected_kind = str(activity["expected"].get("kind") or "")
    zone = str(planned.get("zone") or "")
    activity.pop("divergence", None)
    if conversation_status in transition.LIVE or conversation_status == transition.CLOSING:
        activity["actual"] = {
            "kind": "chatting", "label": "在跟他聊天", "zone": zone, "source": "conversation",
        }
        activity["source"] = "conversation"
        activity["confidence"] = 0.92
    elif asleep is False and expected_kind == "sleep":
        activity["actual"] = {"kind": "awake", "label": "还没睡", "zone": zone,
                              "source": "sleep_cycle"}
        activity["source"] = "sleep_cycle"
        activity["confidence"] = 0.9
        activity["divergence"] = {"expected": "sleep", "actual": "awake"}
    elif asleep is True and expected_kind != "sleep":
        activity["actual"] = {"kind": "sleep", "label": "在睡觉", "zone": zone,
                              "source": "sleep_cycle"}
        activity["source"] = "sleep_cycle"
        activity["confidence"] = 0.9
        activity["divergence"] = {"expected": expected_kind or "other", "actual": "sleep"}
    else:
        activity["actual"] = {
            "kind": expected_kind, "label": str(planned.get("activity") or ""),
            "zone": zone, "source": "schedule",
        }
        activity["source"] = "schedule"
        activity["confidence"] = _f(planned.get("confidence"), 0.6)
    return activity


def actual_label(activity) -> str:
    actual = (activity or {}).get("actual") or {}
    label = str(actual.get("label") or "").strip()
    if label:
        return label
    return str(((activity or {}).get("planned") or {}).get("activity") or "").strip()


__all__ = ["sync", "actual_label"]
