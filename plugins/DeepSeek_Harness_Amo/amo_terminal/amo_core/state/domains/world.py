# -*- coding: utf-8 -*-
"""世界状态：时间 / 地点 / 场景 / 天气。数据来自 HumanState.snapshot()。"""

from __future__ import annotations


def sync(world, snap, now=0.0) -> dict:
    snap = snap or {}
    activity = snap.get("activity") or {}
    scene = activity.get("scene") or {}
    world.update({
        "date": str(snap.get("date") or ""),
        "time": str(snap.get("time") or ""),
        "weekday": str(snap.get("weekday") or ""),
        "weather": str(snap.get("weather_text") or ""),
        "place": str(activity.get("place") or scene.get("place") or ""),
        "zone": str(activity.get("zone") or scene.get("zone") or ""),
        "scene": str(activity.get("activity") or ""),
        "category": str(activity.get("category") or ""),
        "activity": str(activity.get("activity") or ""),
        "outfit": str(activity.get("outfit") or ""),
        "hairstyle": str(activity.get("hairstyle") or ""),
    })
    return world


__all__ = ["sync"]
