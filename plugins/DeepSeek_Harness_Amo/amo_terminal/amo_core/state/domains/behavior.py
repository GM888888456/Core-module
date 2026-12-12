# -*- coding: utf-8 -*-
"""行为状态：这一刻在做什么、上一个做完的是什么、活跃机会列表。"""

from __future__ import annotations


def enter(behavior, kind, *, now=0.0, payload=None) -> dict:
    behavior["current"] = str(kind or "")
    behavior["since"] = float(now or 0.0)
    behavior["payload"] = dict(payload or {})
    return behavior


def finish(behavior, kind="", *, now=0.0, ok=True) -> dict:
    """行为结束才回写状态——「机会」不等于「已经做了」。"""
    behavior["last"] = str(kind or behavior.get("current") or "")
    behavior["last_ok"] = bool(ok)
    behavior["current"] = ""
    behavior["finished_at"] = float(now or 0.0)
    return behavior


def set_opportunities(behavior, items, *, now=0.0) -> dict:
    behavior["opportunities"] = list(items or [])[:12]
    behavior["opportunities_at"] = float(now or 0.0)
    return behavior


__all__ = ["enter", "finish", "set_opportunities"]
