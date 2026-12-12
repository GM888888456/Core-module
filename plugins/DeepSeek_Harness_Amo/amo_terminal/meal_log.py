# -*- coding: utf-8 -*-
"""一日三餐记录＋滚动一周＋周总结＋检索应答（2026-12-06 Agent 10）。

用户反馈：「一日三餐这些最会被问到的，没给她加」——「你吃了吗/吃的啥/
早上吃的什么」是高频问题，她答不上来（"我哪记得一碗粉还是两个包子"）。

用户要的链路：

1. **每日记录**：``record_from_schedule`` 从当天日程/生活模拟里解析早午晚
   （``parse_meals``）——日程里没有的餐就不记，**不凭空编**；
2. **滚动一周**：kv ``meal_log_<day>`` 逐日存明细，``meal_log_days`` 索引
   只留最近 7 天；
3. **满一周总结**：``maybe_summarize`` 近 7 天记满 7 天时统计
   频率/在家做 vs 外食/口味关键词/饭点规律（``weekly_summary_text``），
   落本地 kv ``meal_summary_<day>``＋``meal_summary_last``，并由调用方
   （human_state.ensure_schedule）写长期记忆（_write_memory_checked，
   可检索）；每 7 天总结一次，不重复刷同一周；
4. **检索应答**：``meal_memory_context`` 检测到三餐问题就产出一行上下文——
   近几天给明细、更早给周总结（注入 context 的世界状态 parts）。

纯函数为主（解析/统计/窗口可单测）；持久化只写插件本地 kv，
长期记忆走既有记忆接口（调用方负责），不直接写生产库。
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Optional

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

#: 三餐时段（分钟，左闭右开）：早 04:00-10:00 / 午 10:00-15:00 / 晚 15:00-22:00
SLOT_SPANS = (
    ("breakfast", 4 * 60, 10 * 60, "早饭"),
    ("lunch", 10 * 60, 15 * 60, "午饭"),
    ("dinner", 15 * 60, 22 * 60, "晚饭"),
)
SLOT_LABEL = {"breakfast": "早饭", "lunch": "午饭", "dinner": "晚饭"}

#: 餐食活动词（category=meal 之外的兜底识别，如「和朋友吃饭」是 social）
_MEAL_WORDS = ("早饭", "早餐", "午饭", "午餐", "晚饭", "晚餐", "吃饭",
               "聚餐", "煮", "做饭", "做点吃的", "外卖", "食堂")

#: 外食 vs 在家做（周总结统计用；外食词优先）
_EAT_OUT_WORDS = ("食堂", "馆", "外卖", "聚餐", "朋友", "餐厅", "店", "宴", "约")
_HOME_COOK_WORDS = ("家", "厨房", "做", "煮", "蒸", "炖", "郑师傅", "李姐")

#: 口味关键词（从吃了什么里数频次——只统计记录里真出现过的，不编）
_TASTE_WORDS = ("粉", "面", "饭", "粥", "包子", "饺", "火锅", "烧烤", "麻辣",
                "米线", "炒饭", "蒸饺", "奶茶", "咖啡", "蛋糕", "水果", "蔬菜",
                "肉", "鱼", "虾", "蛋", "豆腐", "汤", "甜", "辣", "清淡")

#: 三餐问题的触发词（命中才注入三餐记忆行，避免每条消息都带）
#: 2026-12-06（记忆幻视）：补宵夜/做什么吃/吃好了没这类问法——
#: 「今天都吃了啥好东西」靠「吃了啥」能中，但「晚上整点宵夜不」
#: 「做什么好吃的」以前漏检，漏检＝三餐行不注入＝更容易编。
_MEAL_QUESTION_WORDS = (
    "吃了吗", "吃过", "吃的啥", "吃什么", "吃了啥", "吃的什么", "吃啥",
    "早饭", "早餐", "午饭", "午餐", "晚饭", "晚餐", "三餐", "食堂",
    "外卖", "做饭", "煮", "菜单", "饭点", "中午吃", "晚上吃", "早上吃",
    "昨天吃", "前天吃", "饿",
    # 2026-12-06 补：漏检的餐食问法
    "宵夜", "夜宵", "做什么吃", "吃得咋", "吃得怎么", "吃好了没",
    "吃完了没", "吃了没", "好吃的",
)

#: 滚动窗口/总结节奏
WINDOW_DAYS = 7
SUMMARY_INTERVAL_DAYS = 7


# ---------------------------------------------------------------------------
# 解析：日程格 → 三餐记录
# ---------------------------------------------------------------------------

def slot_of(start_min: int) -> str:
    """一个时间点属于哪一餐（不在任何餐段 → ""）。"""
    try:
        minute = int(start_min)
    except (TypeError, ValueError):
        return ""
    for slot, lo, hi, _label in SLOT_SPANS:
        if lo <= minute < hi:
            return slot
    return ""


def _parse_hhmm(value, default=0) -> int:
    try:
        parts = str(value or "").split(":")
        return int(parts[0]) * 60 + int(parts[1])
    except Exception:
        return default


def _is_meal_item(item: dict) -> bool:
    if str(item.get("category") or "") == "meal":
        return True
    text = str(item.get("activity") or "")
    return any(word in text for word in _MEAL_WORDS)


def parse_meals(items, day: str) -> list:
    """日程格子 → 三餐明细（每餐段最多一条，取第一条=主餐）。

    只认日程里真有的餐食格：what=活动文本、place=地点、time=开始时间。
    日程没排的餐不记录——宁可少记，不凭空编。
    """
    by_slot: dict = {}
    for item in items or []:
        if not isinstance(item, dict) or not _is_meal_item(item):
            continue
        start_min = _parse_hhmm(item.get("start"), -1)
        slot = slot_of(start_min)
        if not slot or slot in by_slot:
            continue
        by_slot[slot] = {
            "day": str(day or ""),
            "slot": slot,
            "time": str(item.get("start") or ""),
            "what": str(item.get("activity") or "")[:60],
            "place": str(item.get("place") or "")[:40],
        }
    order = {"breakfast": 0, "lunch": 1, "dinner": 2}
    return [by_slot[s] for s in sorted(by_slot, key=lambda x: order[x])]


def record_from_schedule(db, day: str, items) -> int:
    """把当天三餐落本地 kv（幂等：日程重建就覆盖重记）；返回记了几餐。"""
    day = str(day or "")
    if not db or not day:
        return 0
    meals = parse_meals(items, day)
    if not meals:
        return 0
    try:
        from datetime import datetime
        db.kv_set("meal_log_%s" % day, {
            "day": day, "meals": meals,
            "recorded_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        })
        days = db.kv_get("meal_log_days", []) or []
        if not isinstance(days, list):
            days = []
        if day not in days:
            days.append(day)
        days = sorted(set(days))[-WINDOW_DAYS:]
        db.kv_set("meal_log_days", days)
        return len(meals)
    except Exception:
        return 0


# ---------------------------------------------------------------------------
# 滚动一周窗口
# ---------------------------------------------------------------------------

def rolling_week(db, today: str) -> dict:
    """近 7 天（含今天）的三餐明细：{"days": [...], "entries": [...]}。"""
    today = str(today or "")
    days = []
    entries = []
    try:
        raw_days = db.kv_get("meal_log_days", []) or []
        if isinstance(raw_days, list):
            cutoff = (date.fromisoformat(today)
                      - timedelta(days=WINDOW_DAYS - 1)).isoformat()
            days = sorted(d for d in raw_days
                          if isinstance(d, str) and cutoff <= d <= today)
        for day in days:
            row = db.kv_get("meal_log_%s" % day, {}) or {}
            if isinstance(row, dict):
                entries.extend(m for m in (row.get("meals") or [])
                               if isinstance(m, dict))
    except Exception:
        pass
    return {"days": days, "entries": entries}


# ---------------------------------------------------------------------------
# 周总结：频率/在家做 vs 外食/口味/饭点规律
# ---------------------------------------------------------------------------

def _avg_clock_minutes(entries, slot: str) -> Optional[int]:
    minutes = []
    for entry in entries:
        if entry.get("slot") == slot and entry.get("time"):
            try:
                parts = str(entry["time"]).split(":")
                minutes.append(int(parts[0]) * 60 + int(parts[1]))
            except Exception:
                continue
    if len(minutes) < 3:
        return None
    return int(sum(minutes) / len(minutes))


def _clock_phrase(minute: int) -> str:
    """分钟 → 「8点/8点半/19点左右」这类口语。"""
    hour = minute // 60
    half = "半" if (minute % 60) >= 30 else ""
    return "%d点%s" % (hour, half)


def weekly_summary_text(entries) -> str:
    """一周三餐 → 一句总结（只统计记录里真出现过的，不编）。"""
    entries = [e for e in (entries or []) if isinstance(e, dict)]
    if not entries:
        return ""
    by_day: dict = {}
    for entry in entries:
        by_day.setdefault(str(entry.get("day") or ""), []).append(entry)
    slot_days = {"breakfast": set(), "lunch": set(), "dinner": set()}
    home_cook = eat_out = 0
    taste: dict = {}
    for _day, meals in by_day.items():
        for meal in meals:
            slot = str(meal.get("slot") or "")
            if slot in slot_days:
                slot_days[slot].add(str(meal.get("day") or ""))
            text = str(meal.get("what") or "") + str(meal.get("place") or "")
            if any(word in text for word in _EAT_OUT_WORDS):
                eat_out += 1
            elif any(word in text for word in _HOME_COOK_WORDS):
                home_cook += 1
            # 口味统计先剥掉通用餐词：「吃了早饭/午饭」的「饭」不是口味词
            taste_text = text
            for generic in ("吃了", "吃饭", "早饭", "早餐", "午饭", "午餐",
                            "晚饭", "晚餐", "聚餐"):
                taste_text = taste_text.replace(generic, "")
            for word in _TASTE_WORDS:
                if word in taste_text:
                    taste[word] = taste.get(word, 0) + 1
    parts = ["这周早饭吃了 %d 天、午饭 %d 天、晚饭 %d 天" % (
        len(slot_days["breakfast"]), len(slot_days["lunch"]),
        len(slot_days["dinner"]))]
    if home_cook or eat_out:
        parts.append("在家做 %d 次、外食 %d 次" % (home_cook, eat_out))
    top = sorted(taste.items(), key=lambda kv: (-kv[1], kv[0]))[:2]
    if top:
        parts.append("吃得最多的是" + "、".join(
            "%s（%d 次）" % (word, count) for word, count in top))
    clocks = []
    for slot, label in (("breakfast", "早饭"), ("dinner", "晚饭")):
        minute = _avg_clock_minutes(entries, slot)
        if minute is not None:
            clocks.append("%s多在 %s 左右" % (label, _clock_phrase(minute)))
    if clocks:
        parts.append("，".join(clocks))
    return "；".join(parts) + "。"


def latest_summary(db) -> dict:
    """最近一次周总结（本地 kv；空 dict=还没有）。"""
    try:
        row = db.kv_get("meal_summary_last", {}) or {}
        return row if isinstance(row, dict) else {}
    except Exception:
        return {}


def maybe_summarize(db, today: str) -> Optional[str]:
    """满一周（近 7 天记满 7 天）且距上次总结 ≥7 天 → 生成周总结。

    落本地 kv（meal_summary_<day>＋meal_summary_last）；返回总结文本，
    调用方（ensure_schedule）负责再写长期记忆。没满一周/刚总结过 → None。
    """
    today = str(today or "")
    if not db or not today:
        return None
    week = rolling_week(db, today)
    if len(week["days"]) < WINDOW_DAYS:
        return None
    try:
        last = str(db.kv_get("meal_summary_last_day", "") or "")
        if last:
            gap = (date.fromisoformat(today) - date.fromisoformat(last)).days
            if 0 <= gap < SUMMARY_INTERVAL_DAYS:
                return None
    except Exception:
        pass
    summary = weekly_summary_text(week["entries"])
    if not summary:
        return None
    try:
        from datetime import datetime
        payload = {
            "day": today,
            "window": week["days"],
            "summary": summary,
            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        db.kv_set("meal_summary_%s" % today, payload)
        db.kv_set("meal_summary_last", payload)
        db.kv_set("meal_summary_last_day", today)
    except Exception:
        return None
    return summary


# ---------------------------------------------------------------------------
# 检索应答：近明细＋远总结
# ---------------------------------------------------------------------------

def is_meal_question(text) -> bool:
    """这条消息是不是在问吃的事。"""
    body = str(text or "")
    if not body.strip():
        return False
    return any(word in body for word in _MEAL_QUESTION_WORDS)


def _day_label(day: str, today: str) -> str:
    try:
        delta = (date.fromisoformat(today) - date.fromisoformat(day)).days
    except Exception:
        return day
    if delta == 0:
        return "今天"
    if delta == 1:
        return "昨天"
    if delta == 2:
        return "前天"
    return day[5:] if len(day) >= 10 else day


def meal_memory_context(db, text, today: str) -> str:
    """被问三餐时的上下文行：近 3 天明细＋更早的周总结。

    不是三餐问题 → ""（不注入）。没有记录 → 老实说记不清，不编。
    """
    if not is_meal_question(text):
        return ""
    today = str(today or "")
    week = rolling_week(db, today)
    by_day: dict = {}
    for entry in week["entries"]:
        by_day.setdefault(str(entry.get("day") or ""), []).append(entry)
    order = {"breakfast": 0, "lunch": 1, "dinner": 2}
    parts = []
    recent_days = [d for d in week["days"] if d <= today][-3:]
    for day in reversed(recent_days):
        meals = sorted(by_day.get(day) or [],
                       key=lambda m: order.get(str(m.get("slot")), 9))
        if not meals:
            continue
        desc = "、".join(
            "%s%s" % (SLOT_LABEL.get(str(m.get("slot")), ""),
                       str(m.get("what") or ""))
            for m in meals)
        parts.append("%s（%s）%s" % (_day_label(day, today), day, desc))
    if not parts:
        return ("【三餐记忆】最近没有三餐记录；被问吃了什么就老实说记不太清，"
                "别编。")
    line = "【三餐记忆】近几天明细：" + "；".join(parts)
    summary = latest_summary(db)
    summary_text = str(summary.get("summary") or "")
    if summary_text:
        line += ("；更早的周总结：%s（被问这之前的明细用这个答，"
                 "别编具体吃了什么）" % summary_text)
    return line