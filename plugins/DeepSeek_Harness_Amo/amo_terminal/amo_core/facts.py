# -*- coding: utf-8 -*-
"""facts.py —— 自然语言事实解析（唯一入口，2026-12-01）

只做「格式/事实抽取」，不做回复决策：
- 相对日期：明天/后天/昨天…
- 工作状态：加班/上班/下班
- 用户所在城市：只在明确「我在X」句式里认

以后新增表达方式，只改这里；不允许在 context.py 再塞一条 re.search。
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta


class WorkStatus:
    OVERTIME = "overtime"
    WORKING = "working"
    OFF_WORK = "off_work"
    UNKNOWN = ""


#: 明确说出的城市。只认「我/我现在/我人在/我在 + 城市」。
CITY_NAMES = (
    "金华", "贵阳", "杭州", "上海", "北京", "广州", "深圳", "成都", "重庆",
    "东莞", "苏州", "南京", "武汉", "西安", "长沙", "昆明", "厦门", "福州",
    "宁波", "温州", "台州", "义乌", "绍兴", "嘉兴", "合肥", "南昌", "济南",
    "青岛", "郑州", "天津", "大连", "沈阳", "长春", "哈尔滨", "海口", "珠海",
    "佛山", "中山", "惠州", "香港", "澳门",
)

_CITY_RE = re.compile(r"(?:我|我现在|我人在|我在)\s*(%s)" % "|".join(map(re.escape, CITY_NAMES)))

#: 他本人说不舒服：只用来记一个短期时间戳，不是永久健康事实。
_HEALTH_RE = re.compile(
    r"(感冒|发烧|咳嗽|头疼|头痛|肚子疼|牙疼|不舒服|难受|疼得|病了|吃药|打针|输液)"
)


def _shift_day(today, days):
    try:
        return (datetime.strptime(str(today), "%Y-%m-%d") + timedelta(days=days)).strftime("%Y-%m-%d")
    except Exception:
        return str(today or "")


def extract_relative_day(text, today):
    """返回 {'target_day': 'YYYY-MM-DD'|'', 'future': bool, 'past': bool}。

    - 明天/明儿 → 明天
    - 后天 → 后天
    - 昨天/昨晚/前天 → target_day=''（过去的事不写进当天状态）
    - 其他 → 今天
    """
    body = str(text or "")
    target = str(today or "")
    future = False
    past = False
    if re.search(r"(明天|明儿)", body):
        target = _shift_day(today, 1)
        future = True
    elif re.search(r"后天", body):
        target = _shift_day(today, 2)
        future = True
    elif re.search(r"(昨天|昨晚|前天)", body):
        target = ""
        past = True
    return {"target_day": target, "future": future, "past": past}


def extract_work_status(text, target_day="", day=""):
    """返回 {'status': WorkStatus, 'current': bool, 'future': bool}。

    只有「今天/现在」的明确陈述才算 current；明天/后天单独算 future，
    不许把「明天加班」写成今天加班。
    """
    body = str(text or "")
    target_day = str(target_day or "")
    day = str(day or "")
    has_future_word = bool(re.search(r"(明天|明儿|后天|昨天|昨晚|前天)", body))

    status = WorkStatus.UNKNOWN
    # 明确否定（不上班/不用加班）先排除，避免把「不上班」当成 working
    if re.search(r"(?:不用|不需要|不想|不|没|别)\s*(?:加(?:会|一)?儿?班|上班|下班)", body):
        return {"status": WorkStatus.UNKNOWN, "current": False, "future": False}
    if re.search(r"加(?:会|一)?儿?班", body):
        status = WorkStatus.OVERTIME
    elif re.search(r"下班", body):
        status = WorkStatus.OFF_WORK
    elif re.search(r"上班", body):
        status = WorkStatus.WORKING

    if not status:
        return {"status": WorkStatus.UNKNOWN, "current": False, "future": False}
    if target_day and day and target_day != day:
        return {"status": status, "current": False, "future": True}
    if target_day == "" or has_future_word:
        return {"status": status, "current": False, "future": False}
    return {"status": status, "current": True, "future": False}


def extract_user_city(text):
    """明确「我在X」才返回城市名；否则空串。"""
    m = _CITY_RE.search(str(text or ""))
    return m.group(1) if m else ""


def extract_health_signal(text):
    """他这句话里有没有明确说不舒服；只给 TTL 时间戳用，不写成永久事实。"""
    return bool(_HEALTH_RE.search(str(text or "")))


__all__ = ["WorkStatus", "CITY_NAMES", "extract_relative_day", "extract_work_status", "extract_user_city"]
