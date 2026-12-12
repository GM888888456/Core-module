# -*- coding: utf-8 -*-
"""社交状态：最近一次联系、主动消息欠着的、被忽略次数。"""

from __future__ import annotations


def note_contact(social, *, now=0.0, umo="") -> dict:
    social["last_contact"] = float(now or 0.0)
    social["at"] = float(now or 0.0)
    if umo:
        social["last_umo"] = str(umo)
    return social


def note_ignored(social, *, now=0.0) -> dict:
    try:
        social["ignored"] = int(social.get("ignored") or 0) + 1
    except (TypeError, ValueError):
        social["ignored"] = 1
    social["at"] = float(now or 0.0)
    return social


def note_pending(social, uid, kind="", now=0.0) -> dict:
    pending = social.get("pending")
    if not isinstance(pending, dict):
        pending = {}
        social["pending"] = pending
    pending[str(uid or "")] = {"kind": str(kind or ""), "at": float(now or 0.0)}
    return social


def clear_pending(social, uid) -> dict:
    pending = social.get("pending")
    if isinstance(pending, dict):
        pending.pop(str(uid or ""), None)
    return social


__all__ = ["note_contact", "note_ignored", "note_pending", "clear_pending"]
