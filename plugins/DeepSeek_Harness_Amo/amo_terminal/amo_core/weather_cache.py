# -*- coding: utf-8 -*-
"""天气缓存的降级判定（WEATHER002 / WEATHER003，2026-12-02）。

接口挂了的时候不能再「顺手模拟一份」覆盖掉手里那份真天气——
模型分不出来，会把编的当成实时天气讲。这里只做一件事：
**有好的旧数据就继续用并标 stale，没有才退到模拟。**

纯函数，方便单测。
"""

from __future__ import annotations


def is_good(current) -> bool:
    """手里这份是不是真实接口拿到的、没坏的数据。"""
    if not isinstance(current, dict) or not current:
        return False
    if str(current.get("source") or "") != "qweather":
        return False
    return bool(current.get("ok", True))


def weather_fallback(current, simulated, reason: str = "api_failed") -> dict:
    """接口失败时决定用哪份天气（不会污染好数据）。

    - 有好的旧数据：原样带出去，只加 stale / stale_reason / stale_at；
    - 没有：用模拟数据，同样标 stale，source 保留 simulated 语义。
    """
    if is_good(current):
        data = dict(current)
        data["stale"] = True
        data["stale_reason"] = reason
        data["stale_at"] = float(data.get("ts") or 0)
        return data
    data = dict(simulated or {})
    data["stale"] = True
    data["stale_reason"] = "simulated"
    data["stale_at"] = float(data.get("ts") or 0)
    return data


def city_changed(current, city_key: str) -> bool:
    """城市换了没有（WEATHER001）。比较的是真正拿去查天气的值，不是显示名。"""
    if not city_key:
        return False
    if not isinstance(current, dict) or not current:
        return True
    return str(current.get("city_key") or "") != str(city_key)


__all__ = ["is_good", "weather_fallback", "city_changed"]
