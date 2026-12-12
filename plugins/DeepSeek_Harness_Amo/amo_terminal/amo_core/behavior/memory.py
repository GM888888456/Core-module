# -*- coding: utf-8 -*-
"""行为记忆（BehaviorMemory）2026-12-04。

以前每个行为自己实现一套计时器：
``_last_ritual`` / ``greeting_last`` / ``pending`` / ``ignored_count`` / …

现在统一放这里：``last_action`` / ``last_action_at`` / ``recent_actions``，
每个行为只在 priority.py 里声明 ``cooldown`` / ``repeat_policy`` / ``priority``。

注意：**只有动作真的完成才写**（ACTION_COMPLETED），机会作废不写。
"""

from __future__ import annotations

import time

from . import priority

MAX_RECENT = 40


def _f(value, default=0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


class BehaviorMemory:
    def __init__(self, behavior: dict, *, clock=None):
        self.clock = clock or time.time
        self.data = behavior.setdefault("memory", {})
        if not isinstance(self.data.get("last"), dict):
            self.data["last"] = {}
        if not isinstance(self.data.get("recent"), list):
            self.data["recent"] = []
        if not isinstance(self.data.get("counts"), dict):
            self.data["counts"] = {}

    # --- 读 ---------------------------------------------------------------
    def last_at(self, kind) -> float:
        return _f(self.data["last"].get(str(kind or "")))

    def last_action(self, kind) -> str:
        item = (self.data.get("recent") or [{}])[0]
        return str(item.get("kind") or "")

    def cooldown_left(self, kind, now=None, cooldown=None) -> float:
        now = float(now if now is not None else self.clock())
        gap = priority.cooldown_of(kind) if cooldown is None else float(cooldown)
        if gap <= 0:
            return 0.0
        last = self.last_at(kind)
        return max(0.0, gap - (now - last)) if last else 0.0

    def blocked(self, kind, now=None, cooldown=None) -> tuple:
        left = self.cooldown_left(kind, now, cooldown)
        return (left > 0, left)

    def repeated(self, kind, now=None, window=None) -> bool:
        now = float(now if now is not None else self.clock())
        window = priority.REPEAT_WINDOW if window is None else float(window)
        for item in (self.data.get("recent") or [])[:6]:
            if str(item.get("kind") or "") != str(kind or ""):
                continue
            if now - _f(item.get("at")) <= window:
                return True
        return False

    def ignored(self, umo) -> int:
        counts = self.data.setdefault("ignored", {})
        if not isinstance(counts, dict):
            counts = {}
            self.data["ignored"] = counts
        try:
            return int(counts.get(str(umo or "")) or 0)
        except (TypeError, ValueError):
            return 0

    def recent(self, limit: int = 8) -> list:
        return list((self.data.get("recent") or [])[:max(1, int(limit or 8))])

    # --- 写 ---------------------------------------------------------------
    def note(self, kind, *, now=None, umo="", ok=True, meta=None) -> dict:
        now = float(now if now is not None else self.clock())
        kind = str(kind or "")
        # 只有真的做成才写 last → 冷却从「做成」开始算。
        # 失败仍然留在 recent 里，日志能看到「试过、没发出去」。
        if ok:
            self.data["last"][kind] = now
        entry = {"kind": kind, "at": now, "umo": str(umo or ""), "ok": bool(ok)}
        if isinstance(meta, dict) and meta:
            entry["meta"] = dict(meta)
        recent = [entry] + list(self.data.get("recent") or [])
        self.data["recent"] = recent[:MAX_RECENT]
        counts = self.data.setdefault("counts", {})
        if isinstance(counts, dict):
            key = kind if ok else kind + ":fail"
            counts[key] = int(counts.get(key) or 0) + 1
        return entry

    def note_ignored(self, umo) -> int:
        counts = self.data.setdefault("ignored", {})
        if not isinstance(counts, dict):
            counts = {}
            self.data["ignored"] = counts
        key = str(umo or "")
        counts[key] = int(counts.get(key) or 0) + 1
        return counts[key]

    def clear_ignored(self, umo) -> None:
        counts = self.data.get("ignored")
        if isinstance(counts, dict):
            counts.pop(str(umo or ""), None)


__all__ = ["BehaviorMemory"]
