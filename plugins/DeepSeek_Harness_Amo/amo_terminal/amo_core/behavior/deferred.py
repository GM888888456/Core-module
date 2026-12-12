# -*- coding: utf-8 -*-
"""延迟机会（Deferred Opportunities）2026-12-04。

一次性事件（天气预警、纪念日）不该因为「他正在跟她聊天」就当天丢掉，
也不该硬插进一段真实对话。做法：先记进队列，等对话结束再问一次。

    Opportunity → 被对话挡下 → DeferredQueue（落盘，带 TTL）
        → 每 60 秒重试 → 能做了就执行，做不了就继续等 → 过期丢弃

注意：只有**一次性、错过就没了**的机会才进这个队列。主动聊天/拍照/说说本来
就是反复产生的，不需要排队。
"""

from __future__ import annotations

import time

MAX_ITEMS = 8
DEFAULT_TTL = 6 * 3600.0


def _f(value, default=0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def entries(behavior) -> list:
    bucket = behavior.get("deferred")
    if not isinstance(bucket, list):
        bucket = []
        behavior["deferred"] = bucket
    return bucket


def add(behavior, opp, *, now=None, ttl=None, reason="") -> dict:
    """同 key 只留一条（刷新时间和理由），最多 MAX_ITEMS 条。"""
    now = float(now if now is not None else time.time())
    ttl = DEFAULT_TTL if ttl is None else _f(ttl, DEFAULT_TTL)
    bucket = entries(behavior)
    payload = dict(getattr(opp, "payload", {}) or {})
    for item in bucket:
        if str(item.get("key") or "") == str(opp.key):
            item.update({"at": now, "expires_at": now + ttl, "payload": payload,
                         "score": _f(opp.score, 0.0), "reason": str(reason or "")})
            item["tries"] = int(item.get("tries") or 0) + 1
            return item
    item = {
        "key": str(opp.key), "kind": str(opp.kind), "umo": str(opp.umo or ""),
        "uid": str(opp.uid or ""), "score": _f(opp.score, 0.0), "payload": payload,
        "reason": str(reason or ""), "at": now, "expires_at": now + ttl, "tries": 1,
    }
    bucket.append(item)
    del bucket[:-max(1, int(MAX_ITEMS))]
    return item


def active(behavior, now=None) -> list:
    """还没过期的条目（顺手丢掉过期的）。"""
    now = float(now if now is not None else time.time())
    bucket = entries(behavior)
    kept = [item for item in bucket if _f(item.get("expires_at")) > now]
    if len(kept) != len(bucket):
        behavior["deferred"] = kept
    return kept


def drop(behavior, key) -> bool:
    bucket = entries(behavior)
    kept = [item for item in bucket if str(item.get("key") or "") != str(key or "")]
    behavior["deferred"] = kept
    return len(kept) != len(bucket)


__all__ = ["MAX_ITEMS", "DEFAULT_TTL", "entries", "add", "active", "drop"]
