# -*- coding: utf-8 -*-
"""日程 = 唯一世界状态源：Timeline / Scene / Appearance / Behavior（2026-12-04）。

用户口径：日程不该只是「今天几点干什么」的表，而是她此刻所在的世界；其他模块
（聊天 / 生图 / 主动行为）不许自己猜当前状态，只读这里给出的一格。

    Schedule ── Timeline    什么时候
             ├─ Scene       在哪里（place / zone）
             ├─ Appearance  穿什么、头发什么样（outfit / hairstyle）
             └─ Behavior    这格能做什么（主动聊天 / 拍照 / 社交 / 在不在）

对外只给「当前这一格」的极小子集：

    current_activity()  → 叠加 hairstyle / appearance / behavior / scene
    minimal(activity)   → 聊天只要的那三行
    opportunities(...)  → 这一格允许出现的分镜机会（不代表一定执行）

发型按「日期 + 类别」稳定取一个：同一天不会一分钟换一个发型，跨天会自然变化；
类别来自日程，不来自模型。纯函数，宿主与容器都能跑测试。
"""

from __future__ import annotations

import zlib

#: 各类别下的发型候选；同一天固定取一个（重启也不变）
_HAIR_POOL = {
    "sleep": ("松松散着", "散着头发"),
    "exercise": ("扎成高马尾", "丸子头"),
    "work": ("低马尾", "自然披肩发"),
    "commute": ("自然披肩发", "低马尾"),
    "meal": ("自然披肩发", "半扎发"),
    "rest": ("自然披肩发", "慵懒丸子头"),
    "life": ("半扎发", "自然披肩发"),
    "play": ("自然披肩发", "半扎发"),
    "social": ("半扎发", "自然披肩发"),
    "other": ("自然披肩发",),
}
DEFAULT_HAIRSTYLE = "自然披肩发"

#: 行为：这一格允许什么。False 只是「默认不该」，不是禁止——他明确要就照做。
_QUIET = {"proactive": False, "photo": False, "social": False, "available": False}
_BUSY = {"proactive": False, "photo": False, "social": False, "available": True}
_OPEN = {"proactive": True, "photo": True, "social": True, "available": True}

_BEHAVIOR = {
    "sleep": _QUIET,
    "work": _BUSY,
    # 2026-12-04（用户口径）：老周开车，她坐后排——手是空的，能聊天、能发说说、
    # 也能顺手自拍一张。以前按「忙」处理，主动/拍照/说说全 False，路上大半天
    # 一点动静都没有（面板上就是「她现在不怎么活跃」）。
    "commute": _OPEN,
    "exercise": {"proactive": False, "photo": True, "social": False, "available": True},
    "meal": _OPEN,
    "rest": _OPEN,
    "life": _OPEN,
    "play": _OPEN,
    "social": _OPEN,
    "other": _OPEN,
}


def _category(activity) -> str:
    return str((activity or {}).get("category") or "").strip().lower()


def hairstyle_for(activity, day="") -> str:
    """这一格的发型：类别给候选，日期定选择，稳定不跳。"""
    category = _category(activity) or "other"
    pool = _HAIR_POOL.get(category) or _HAIR_POOL["other"]
    seed = "%s|%s" % (str(day or ""), category)
    return pool[zlib.crc32(seed.encode("utf-8")) % len(pool)]


def behavior_for(activity) -> dict:
    """这一格允许做什么（返回副本，调用方改了也不影响下一个人）。"""
    category = _category(activity) or "other"
    return dict(_BEHAVIOR.get(category) or _OPEN)


def decorate(activity, day="") -> dict:
    """把「日程一格」补成「世界状态一格」；已有字段原样保留。"""
    item = dict(activity or {})
    outfit = str(item.get("outfit") or "").strip()
    hairstyle = str(item.get("hairstyle") or "").strip() or hairstyle_for(item, day)
    item["hairstyle"] = hairstyle
    item["appearance"] = {"outfit": outfit, "hairstyle": hairstyle}
    if not isinstance(item.get("behavior"), dict) or not item["behavior"]:
        item["behavior"] = behavior_for(item)
    item["scene"] = {"place": str(item.get("place") or ""),
                     "zone": str(item.get("zone") or "").strip().lower()}
    return item


def minimal(activity) -> dict:
    """聊天只需要这几项：在哪、在干嘛、能不能马上接话。"""
    item = decorate(activity) if "appearance" not in (activity or {}) else dict(activity or {})
    behavior = item.get("behavior") or behavior_for(item)
    return {
        "activity": str(item.get("activity") or ""),
        "scene": item.get("scene") or {"place": str(item.get("place") or ""),
                                       "zone": str(item.get("zone") or "")},
        "appearance": item.get("appearance") or {"outfit": "", "hairstyle": ""},
        "behavior": behavior,
        "available": bool(behavior.get("available", True)),
    }


def opportunities(activity) -> dict:
    """这一格允许出现的分镜机会——是「可以」，不是「到点执行」。"""
    behavior = (activity or {}).get("behavior") or behavior_for(activity)
    outfit = str((activity or {}).get("outfit") or "").strip()
    return {
        "photo": bool(behavior.get("photo")) and bool(outfit),
        "chat": bool(behavior.get("available")),
        "proactive": bool(behavior.get("proactive")),
    }


def state_line(activity) -> str:
    """一句极小的状态（聊天用）：在哪儿、在干嘛。"""
    item = activity or {}
    what = str(item.get("activity") or "休息").strip() or "休息"
    where = str(item.get("place") or "").strip()
    return "在%s，%s" % (where, what) if where else what


def new_stage(activity, day="", now=0.0) -> dict:
    """进了一格新场景：记下这一格的世界状态（场景 + 外观 + 行为 + 机会）。

    ``opp`` 是机会引擎的槽位：什么时候、什么机会由它掷，不在这里决定。
    """
    item = activity if "appearance" in (activity or {}) else decorate(activity, day)
    behavior = dict(item.get("behavior") or behavior_for(item))
    return {
        "key": scene_key(item),
        "day": str(day or ""),
        "ts": float(now or 0),
        "activity": str(item.get("activity") or ""),
        "place": str(item.get("place") or ""),
        "zone": str(item.get("zone") or ""),
        "outfit": str(item.get("outfit") or ""),
        "hairstyle": str(item.get("hairstyle") or ""),
        "end": str(item.get("end") or ""),
        "behavior": behavior,
        "opportunities": opportunities(item),
        #: 机会引擎排的下一次机会：{"kind": ..., "next_ts": ..., "count": ...}
        "opp": {},
    }


def scene_key(activity) -> str:
    """场景指纹：变了就说明换了一格（SCENE_ACTIVE 用）。"""
    item = activity or {}
    return "%s|%s|%s" % (str(item.get("place") or ""),
                         str(item.get("activity") or ""),
                         str(item.get("outfit") or ""))


__all__ = [
    "DEFAULT_HAIRSTYLE", "hairstyle_for", "behavior_for", "decorate",
    "minimal", "opportunities", "state_line", "scene_key", "new_stage",
]
