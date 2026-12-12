# -*- coding: utf-8 -*-
"""情绪状态：九维内在状态的只读快照（真源仍在 mental_state）。"""

from __future__ import annotations


def _f(value, default=0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def sync(emotion, inner, *, mood="", now=0.0) -> dict:
    if isinstance(inner, dict) and inner:
        emotion["inner"] = {
            str(key): round(_f(value), 4) for key, value in inner.items()
            if isinstance(value, (int, float))
        }
    emotion["mood"] = str(mood or "")
    emotion["at"] = _f(now)
    return emotion


def strongest(emotion, limit: int = 3) -> list:
    inner = (emotion or {}).get("inner") or {}
    items = sorted(((k, _f(v)) for k, v in inner.items()), key=lambda kv: kv[1], reverse=True)
    return items[:max(1, int(limit or 3))]


__all__ = ["sync", "strongest"]
