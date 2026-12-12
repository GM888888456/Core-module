# -*- coding: utf-8 -*-
"""关系状态：当前对话对象的关系快照（真源在 RelationshipStore / AmoDB）。"""

from __future__ import annotations


def _f(value, default=0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def sync(relation, profile, *, now=0.0) -> dict:
    profile = profile or {}
    relation.update({
        "uid": str(profile.get("uid") or ""),
        "name": str(profile.get("name") or profile.get("alias") or ""),
        "relation": str(profile.get("relation") or ""),
        "closeness": round(_f(profile.get("closeness") or profile.get("intimacy")), 3),
        "at": _f(now),
    })
    return relation


def is_lover(relation) -> bool:
    return str((relation or {}).get("relation") or "") == "相恋"


__all__ = ["sync", "is_lover"]
