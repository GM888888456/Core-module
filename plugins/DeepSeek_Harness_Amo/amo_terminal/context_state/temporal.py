# -*- coding: utf-8 -*-
"""
context_state.temporal
~~~~~~~~~~~~~~~~~~~~~~
时间上下文处理与事件时间差分析。
提供客观的时间差计算（如距离上次进食 4 小时），禁止无依据时间跳跃。
"""

from datetime import datetime, timedelta
from typing import Optional, Dict, Any
from .state import get_now, RecentEvent, BEIJING_TZ


def format_duration(seconds: float) -> str:
    """人类可读的时间差描述"""
    if seconds < 0:
        return "刚刚"
    minutes = int(seconds // 60)
    hours = int(minutes // 60)
    mins = minutes % 60
    if hours == 0:
        return f"{max(1, mins)}分钟"
    if mins == 0:
        return f"{hours}小时"
    return f"{hours}小时{mins}分钟"


def get_day_period(dt: datetime) -> str:
    """时间段划分"""
    hour = dt.hour
    if 5 <= hour < 9:
        return "清晨/早晨"
    elif 9 <= hour < 11:
        return "上午"
    elif 11 <= hour < 13:
        return "中午"
    elif 13 <= hour < 18:
        return "下午"
    elif 18 <= hour < 22:
        return "晚上"
    else:
        return "深夜/凌晨"


class TemporalContext:
    @staticmethod
    def inspect_event_timing(event: RecentEvent, now: Optional[datetime] = None) -> Dict[str, Any]:
        now = now or get_now()
        diff = (now - event.event_time).total_seconds()
        return {
            "event_time_str": event.event_time.strftime("%H:%M"),
            "event_period": get_day_period(event.event_time),
            "elapsed_seconds": diff,
            "elapsed_human": format_duration(diff),
            "is_today": event.event_time.date() == now.date()
        }

    @staticmethod
    def get_summary_block(now: Optional[datetime] = None) -> str:
        now = now or get_now()
        period = get_day_period(now)
        return f"当前时间：{now.strftime('%Y-%m-%d %H:%M')}（{period}）"
