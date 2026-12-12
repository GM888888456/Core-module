# -*- coding: utf-8 -*-
"""把日程里真正出门的社交安排，落成关系库里的「社会事件」。

为什么要有这个（2026-12-04）：关系面板的「社会事件」一直空着 —— 那张表
只有面板手动新建一条写入路径，她自己的生活从来不进去。于是「邀请、聚会、
纪念日与共同活动」永远是一条也没有。

做法很克制：

1. 只收「出门」的安排：餐厅 / 景点 / 商场 / 街上 / 公园 / 咖啡 / 酒吧，
   睡觉、上班、通勤、在家吃饭一概不要；
2. ``event_id`` 用「日期 + 开始时间」定死（``S-2026-12-03-1900``），
   同一格日程重复同步不会写出第二条；
3. 已经开始的活动记 ``done``，还没到的记 ``planned``；
4. 同步窗口是昨天 / 今天 / 明天 —— 日程本身是滚动生成的，这三天的数据最全。

``collect_events()`` 是纯函数（不碰数据库、不读时钟），单测直接喂假数据。
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta

SKIP_CATEGORIES = {"sleep", "commute"}   # work 只在办公室跳过，酒局/饭局也是 work
SOCIAL_ZONES = {"restaurant", "scenic", "mall", "street", "park", "cafe", "bar"}
#: 这些场景一律不算社交，哪怕正文里带「吃」字（在家吃早饭）
HOME_ZONES = {"home", "office"}
#: 没有 zone 的老数据，靠措辞兜底
KEEP_WORDS = ("吃", "喝", "酒", "咖啡", "茶", "聚", "约", "逛", "电影", "玩", "看展", "散步")

#: 纯凑数的过场句，记成事件只会变噪音
VAGUE_PREFIXES = ("在外面",)


def clean_place(value):
    """地点里的占位词（「外面」「你有自己…」）不要往事件里写。"""
    place = str(value or "").strip()
    if place in ("外面", "路上") or place.startswith("你有自己"):
        return ""
    return place[:80]


def _ts(day, start):
    """日期 + HH:MM → 本地时间戳；解析不了返回 None。"""
    try:
        return datetime.strptime(
            "%s %s" % (str(day), str(start or "")[:5]), "%Y-%m-%d %H:%M"
        ).timestamp()
    except Exception:
        return None


def days_for_sync(schedule, now=None):
    """同步窗口：昨天 / 今天 / 明天，只保留日程里真有的那几天。"""
    now = float(now if now is not None else time.time())
    try:
        base = datetime.fromtimestamp(now)
    except Exception:
        return []
    days = [(base + timedelta(days=offset)).strftime("%Y-%m-%d") for offset in (-1, 0, 1)]
    return [day for day in days if day in (schedule or {})]


def collect_events(schedule, days, now=None):
    """从日程里挑出社交活动，返回可以直接写库的事件 dict 列表。"""
    now = float(now if now is not None else time.time())
    rows = []
    for day in days or []:
        for item in (schedule or {}).get(str(day)) or []:
            if not isinstance(item, dict):
                continue
            if str(item.get("category") or "") in SKIP_CATEGORIES:
                continue
            text = str(item.get("activity") or "").strip()
            if not text:
                continue
            zone = str(item.get("zone") or "")
            place = clean_place(item.get("place"))
            if zone in HOME_ZONES:
                continue
            if text.startswith(VAGUE_PREFIXES):
                continue
            # zone=road 但有具体去处（酒楼/餐厅）算出门，只有「在路上」才是通勤
            if zone == "road" and not place:
                continue
            if zone not in SOCIAL_ZONES and not any(word in text for word in KEEP_WORDS):
                continue
            start = str(item.get("start") or "")[:5]
            stamp = _ts(day, start)
            if stamp is None:
                continue
            rows.append({
                "event_id": "S-%s-%s" % (str(day), start.replace(":", "")),
                "title": text[:60],
                "location": place,
                "starts_at": stamp,
                "status": "done" if stamp <= now else "planned",
                "metadata": {"source": "schedule", "day": str(day), "start": start, "zone": zone},
            })
    return rows


class SocialEventsMixin:
    """心跳里每小时把最近三天的日程同步成社会事件。"""

    async def _sync_social_events(self):
        store = getattr(self, "relationship_store", None)
        if store is None:
            return
        schedule = getattr(getattr(self, "state", None), "schedule", None) or {}
        if not isinstance(schedule, dict) or not schedule:
            return
        days = days_for_sync(schedule)
        if not days:
            return
        written = 0
        for row in collect_events(schedule, days):
            try:
                store.record_social_event(
                    row["title"], event_type="schedule", starts_at=row["starts_at"],
                    location=row["location"], participant_ids=[],
                    status=row["status"], metadata=row["metadata"], event_id=row["event_id"],
                )
                written += 1
            except Exception as exc:                       # 单条失败不影响后面的
                try:
                    from astrbot.api import logger
                except Exception:
                    logger = None
                if logger is not None:
                    logger.debug("[amo] 社会事件同步失败（%s）: %s"
                                 % (row.get("event_id"), exc))
        if written:
            try:
                from astrbot.api import logger
            except Exception:
                logger = None
            if logger is not None:
                logger.debug("[amo] 社会事件同步：%d 条（%s）" % (written, ",".join(days)))
