# -*- coding: utf-8 -*-
"""对话状态（ConversationState）2026-12-04。

这是这次重构的最高优先级之一：截图里「00:24 晚安，00:25 还早，再熬会儿」
之后晚安仪式还要抢着发，根因就是没有一个足够强的「当前正在进行一段真实对话」。

    idle     没在聊
    incoming 他刚开口，还没回
    active   一来一回
    flowing  正聊得起劲（连续几句都在 90 秒内）
    closing  他在道别（晚安/睡了/明天见），但还可能再补一句
    ended    五分钟没动静

状态只是事实。要不要说话由 BehaviorJudge 决定。
"""

from __future__ import annotations

import re

from .. import transition

FLOW_GAP = 90.0        # 两句之间 ≤90s 算同一段对话
INCOMING_TTL = 45.0    # 「他刚开口」最多挂 45 秒
ACTIVE_TTL = 300.0     # 5 分钟没新消息 → ended
CLOSING_TTL = 240.0    # 道别后 4 分钟内还算 closing
SESSION_GAP = 1800.0   # 半小时没说话 → 新会话
MAX_ROOMS = 24
TEXT_KEEP = 120

#: 道别类说法；后面接「吗/么/没/不」的是在问，不算道别
_CLOSING_RE = re.compile(
    r"(晚安|睡了|睡觉了|去睡了|休息了|先这样|拜拜|再见|明天见|明早见|我走了|"
    r"我下线了|不聊了|困了|眯一会儿?|先睡)(?!吗|么|没|不)"
)


def is_closing_text(text) -> bool:
    try:
        return bool(_CLOSING_RE.search(str(text or "")))
    except Exception:
        return False


def _f(value, default=0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def rooms(conv) -> dict:
    bucket = conv.get("rooms")
    if not isinstance(bucket, dict):
        bucket = {}
        conv["rooms"] = bucket
    return bucket


def room(conv, umo) -> dict:
    umo = str(umo or "").strip()
    bucket = rooms(conv)
    item = bucket.get(umo)
    if not isinstance(item, dict):
        item = {
            "umo": umo, "group": False, "status": transition.IDLE,
            "started_at": 0.0, "updated_at": 0.0,
            "last_user_at": 0.0, "last_bot_at": 0.0,
            "last_user_text": "", "last_user_uid": "",
            "user_turns": 0, "bot_turns": 0, "flow_streak": 0,
            "addressed": False, "closing_at": 0.0, "interrupted": 0,
        }
        bucket[umo] = item
    return item


def status_of(item, now) -> str:
    """从时间戳算出这一刻的阶段（不写状态，读多少次都一样）。"""
    if not isinstance(item, dict):
        return transition.IDLE
    now = _f(now)
    last_user = _f(item.get("last_user_at"))
    last_bot = _f(item.get("last_bot_at"))
    if not last_user and not last_bot:
        return transition.IDLE
    last = max(last_user, last_bot)
    if now - last > ACTIVE_TTL:
        return transition.ENDED
    closing_at = _f(item.get("closing_at"))
    if closing_at and closing_at >= last_user and now - closing_at <= CLOSING_TTL:
        return transition.CLOSING
    if last_bot >= last_user:
        return transition.ACTIVE
    gap = now - last_user
    if gap <= INCOMING_TTL and int(_f(item.get("flow_streak"), 1)) <= 1:
        return transition.INCOMING
    if gap <= FLOW_GAP and int(_f(item.get("flow_streak"), 1)) >= 2:
        return transition.FLOWING
    if gap <= ACTIVE_TTL:
        return transition.ACTIVE
    return transition.ENDED


def note_user(conv, umo, *, now, uid="", text="", addressed=False, group=False) -> dict:
    """他说话了。返回 ``{status, prev, changed, started}``。"""
    now = _f(now)
    item = room(conv, umo)
    prev = status_of(item, now)
    last_user = _f(item.get("last_user_at"))
    last_bot = _f(item.get("last_bot_at"))
    last = max(last_user, last_bot)
    started = False
    if not last or now - last > SESSION_GAP:
        item["started_at"] = now
        item["user_turns"] = 0
        item["bot_turns"] = 0
        item["flow_streak"] = 0
        item["closing_at"] = 0.0
        started = True
        conv["session"] = int(_f(conv.get("session"))) + 1
    gap = now - last_user if last_user else 1e9
    item["flow_streak"] = int(_f(item.get("flow_streak"))) + 1 if gap <= FLOW_GAP else 1
    item["user_turns"] = int(_f(item.get("user_turns"))) + 1
    item["last_user_at"] = now
    item["last_user_uid"] = str(uid or "")
    item["last_user_text"] = str(text or "")[:TEXT_KEEP]
    item["addressed"] = bool(addressed)
    item["group"] = bool(group)
    item["closing_at"] = now if is_closing_text(text) else 0.0
    item["updated_at"] = now
    conv["last_umo"] = str(umo or "")
    status = status_of(item, now)
    item["status"] = status
    return {
        "status": status,
        "prev": prev,
        "changed": status != prev,
        "started": started,
        "closing": bool(item["closing_at"]),
    }


def note_bot(conv, umo, *, now, text="") -> dict:
    """她说话了（包括主动消息）。"""
    now = _f(now)
    item = room(conv, umo)
    prev = status_of(item, now)
    item["last_bot_at"] = now
    item["bot_turns"] = int(_f(item.get("bot_turns"))) + 1
    item["updated_at"] = now
    conv["last_umo"] = str(umo or "")
    status = status_of(item, now)
    item["status"] = status
    return {"status": status, "prev": prev, "changed": status != prev}


def live(conv, umo, now, *, window: float = 180.0) -> dict:
    """这个会话现在是不是「正在聊」。返回 ``{live, status, age, umo, directed}``。

    ``directed`` 才是「他是不是在跟我说话」：私聊永远算；群里只有 @/点名/回她，
    或者她刚在那个群开过口，才算。群里别人之间的闲聊不该压住她的主动行为——
    不然她会被一场跟她无关的群聊按死十分钟。
    """
    item = room(conv, umo)
    status = status_of(item, now)
    last_user = _f(item.get("last_user_at"))
    last_bot = _f(item.get("last_bot_at"))
    last = max(last_user, last_bot)
    age = (_f(now) - last) if last else 1e9
    group = bool(item.get("group"))
    spoke_recently = bool(last_bot) and (_f(now) - last_bot) <= max(float(window), ACTIVE_TTL)
    directed = (not group) or bool(item.get("addressed")) or spoke_recently
    return {
        "live": status in transition.LIVE or status == transition.CLOSING,
        "status": status,
        "age": age,
        "umo": str(umo or ""),
        "addressed": bool(item.get("addressed")),
        "directed": bool(directed),
    }


def busy(conv, now, *, window: float = 600.0) -> dict:
    """整棵树里有没有一段「压得住主动行为」的对话。

    主动消息/仪式用它当硬边界：不是冷却，是「他正在跟我说话」。
    """
    best = None
    for umo in list(rooms(conv).keys()):
        info = live(conv, umo, now, window=window)
        if info["status"] == transition.ENDED or info["status"] == transition.IDLE:
            continue
        if info["age"] > float(window or 0):
            continue
        if info["status"] not in transition.LIVE and info["status"] != transition.CLOSING:
            continue
        if not info.get("directed", True):
            continue
        if best is None or info["age"] < best["age"]:
            best = info
    return best or {"live": False, "status": transition.IDLE, "age": 1e9, "umo": ""}


def prune(conv, now, *, keep: int = MAX_ROOMS) -> None:
    bucket = rooms(conv)
    if len(bucket) <= keep:
        return
    ordered = sorted(bucket.items(), key=lambda kv: _f((kv[1] or {}).get("updated_at")), reverse=True)
    for umo, _item in ordered[max(1, int(keep)):]:
        bucket.pop(umo, None)


def line(conv, umo, now) -> str:
    """给日志/提示词用的一句话；没在聊就返回空串。"""
    info = live(conv, umo, now, window=ACTIVE_TTL)
    status = info["status"]
    if status in (transition.IDLE, transition.ENDED):
        return ""
    age = int(max(0, info["age"]))
    if status == transition.CLOSING:
        return "他在道别（%d 秒前）" % age
    if status == transition.INCOMING:
        return "他刚开口（%d 秒前）" % age
    if status == transition.FLOWING:
        return "正聊得起劲（%d 秒前）" % age
    return "聊着（%d 秒前）" % age


__all__ = ["is_closing_text", "room", "rooms", "status_of", "note_user", "note_bot",
           "live", "busy", "prune", "line"]
