# -*- coding: utf-8 -*-
"""amo_core.he_context —— 他的近况（跨会话）

问题（2026-12-02 用户口径）：
    他在群里说「我已经吃饭了」、还发了食堂照片，私聊的主动消息还在问
    「要不要吃饭」。原因是群聊和私聊各有各的 ContextState，而且只在他
    触发回复时才抽；记忆状态里也从来没有「吃饭」这一条。

做法：
    on_message 每收到一条他的消息（群聊也算），先用规则把他的近况落成
    一条带时间的事实（吃了/没吃/上班/下班/睡了/醒了/不舒服），存在 kv
    `he_context:<uid>` 里，跨会话、跨重启都在。
    主动消息和回复上下文都读这一份，问之前先看看他是不是刚说过。

只记他自己说的话；他问「你吃了吗」不算他吃过。规则宁可漏，不要反。
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timedelta, timezone

KEY = "he_context:%s"
MAX_ITEMS = 12

#: 一条事实最多留多久（秒）；过期的只在「最近说过」里消失，不删库
KEEP_SECONDS = 12 * 3600

#: 问句/打听她的句子，不当作他的状态
_QUESTION = re.compile(r"(吗|嘛|\?|？|几点|啥时候|要不要|有没有|是不是)\s*$")
_ASKING_HER = re.compile(r"你(吃|睡|醒|在|要|饿|忙)")

_MEAL_NO_RE = re.compile(r"(还没吃|没吃饭|没吃|不想吃|吃不下|没胃口|不饿|不吃|饿着)")
_HUNGRY_RE = re.compile(r"(我饿了|饿了|好饿|饿死|饿得)")
_MEAL_DONE_RE = re.compile(
    r"(我?吃过了?|已经吃了|吃饭了|吃完饭|吃好|吃饱|在吃饭|正在吃|我在吃|吃了饭|干饭|开吃|吃食堂|食堂吃)")
_SLEEP_RE = re.compile(r"(我睡了|睡觉了|去睡了|先睡了|晚安|躺下了|要睡了)")
_WAKE_RE = re.compile(r"(醒了|起床了|我起了|刚起|睡醒了)")
_WORK_RE = re.compile(r"(在上班|上班中|到公司|在单位|在开会|加班|忙死了|在忙)")
_OFFWORK_RE = re.compile(r"(下班了|下班|收工|到家了|回家了)")
_SICK_RE = re.compile(r"(不舒服|难受|头疼|头有点疼|发烧|感冒|胃疼|肚子疼|拉肚子|有点疼)")
#: 他发食堂/餐桌照片 = 他在吃饭（图片理解给的 caption 里带这些词）
_PHOTO_MEAL_RE = re.compile(r"(\[图片\]|<image_caption>)[\s\S]{0,300}(食堂|餐盘|用餐|饭菜|盒饭|餐食|餐桌|餐厅)")
_ASK_RE = re.compile(r"(吃(了|过)?没|吃了吗|吃了没|你吃|你饿|你睡了|醒了吗|你在干嘛)")
_OWN_MEAL_RE = re.compile(r"(我吃了|我吃过了|吃完了|刚吃完|我已经吃了|吃好了)")

LABELS = {
    "meal": "吃了饭",
    "no_meal": "还没吃/不饿",
    "hungry": "饿了",
    "sleep": "准备睡了",
    "wake": "起床了",
    "work": "在上班",
    "offwork": "下班/回家了",
    "sick": "人不舒服",
}

#: 这些事发生后，主动消息不该再往反方向问
DONT_ASK = {
    "meal": "他已经吃过饭了，别再问「吃了没 / 要不要吃饭 / 饿不饿」",
    "no_meal": "他还没吃饭，别催",
    "hungry": "他饿了，可以问一句想吃什么，别问「要不要吃饭」",
    "sleep": "他说要睡了，别再拉着他聊",
    "wake": "他已经醒了，别再问「醒了没 / 起床没」",
    "work": "他在上班，别问「在干嘛 / 忙不忙」",
    "sick": "他不舒服，先关心身体，别拉去吃饭/出去玩",
}


def _clip(text, limit=48):
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return text[:limit]


def _hit(text, words):
    for word in words:
        index = text.find(word)
        if index < 0:
            continue
        # 「你吃了吗」不是他吃过；「他吃了」也不是他
        head = text[:index]
        if ("你" in head[-4:]) and ("我" not in head[-4:]):
            continue
        return True
    return False


def detect(text):
    """把一句话认成 0~1 条近况；认不出返回空。"""
    raw = str(text or "").strip()
    if not raw or len(raw) > 800:
        return {}
    if _ASK_RE.search(raw) and not _OWN_MEAL_RE.search(raw):
        # 「你吃了吗」「吃了没」是在问，不是在报
        return {}
    if _QUESTION.search(raw) and not _OWN_MEAL_RE.search(raw):
        return {}
    if _ASKING_HER.search(raw) and "我" not in raw:
        return {}
    if _PHOTO_MEAL_RE.search(raw):
        # 食堂照片 / 餐桌照片：他在吃饭，不用等他打出「吃」字
        return {"kind": "meal", "text": "发了食堂/餐桌的照片"}
    for kind, pattern in (
        ("no_meal", _MEAL_NO_RE),
        ("hungry", _HUNGRY_RE),
        ("meal", _MEAL_DONE_RE),
        ("sleep", _SLEEP_RE),
        ("wake", _WAKE_RE),
        ("sick", _SICK_RE),
        ("offwork", _OFFWORK_RE),
        ("work", _WORK_RE),
    ):
        if pattern.search(raw):
            return {"kind": kind, "text": _clip(raw)}
    return {}


def _load(db, uid):
    try:
        data = db.kv_get(KEY % str(uid), {}) or {}
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    items = data.get("items")
    if not isinstance(items, list):
        items = []
    return {"items": items, "last": data.get("last") if isinstance(data.get("last"), dict) else {}}


def note(db, uid, text, umo="", ts=None):
    """记一条他的近况。返回记下的那条（没认出来就返回空 dict）。"""
    uid = str(uid or "").strip()
    if not uid:
        return {}
    got = detect(text)
    if not got:
        return {}
    at = float(ts or time.time())
    item = {
        "kind": got["kind"],
        "text": got["text"],
        "ts": at,
        "umo": str(umo or ""),
        "group": ":GroupMessage:" in str(umo or ""),
    }
    data = _load(db, uid)
    items = [row for row in data["items"] if isinstance(row, dict)]
    items.append(item)
    # 同一类只留最近一条在 last 里，items 留时间线
    items = [row for row in items if at - float(row.get("ts") or 0) <= KEEP_SECONDS]
    items = items[-MAX_ITEMS:]
    last = dict(data.get("last") or {})
    last[item["kind"]] = item
    if item["kind"] == "meal":
        last.pop("no_meal", None)
    if item["kind"] == "no_meal":
        last.pop("meal", None)
    try:
        db.kv_set(KEY % uid, {"items": items, "last": last})
    except Exception:
        return item
    return item


def latest(db, uid, kind):
    data = _load(db, uid)
    item = (data.get("last") or {}).get(kind)
    if isinstance(item, dict) and item.get("ts"):
        return item
    return {}


def recent(db, uid, limit=5, hours=12):
    data = _load(db, uid)
    now = time.time()
    rows = [row for row in data.get("items") or []
            if isinstance(row, dict) and now - float(row.get("ts") or 0) <= hours * 3600]
    return rows[-max(1, int(limit)):]


def _tz_offset():
    """容器的本地时间是 UTC，插件用的是配置时区（北京时间）。
    这里跟着插件时钟走，别再写出 07:29 这种差 8 小时的饭点。"""
    try:
        from .timeutil import _now
        return _now() - datetime.now(timezone.utc).replace(tzinfo=None)
    except Exception:
        return timedelta(0)


def _clock(ts):
    base = datetime.fromtimestamp(float(ts), timezone.utc).replace(tzinfo=None)
    return (base + _tz_offset()).strftime("%H:%M")


def _ago(seconds):
    seconds = max(0, int(seconds))
    if seconds < 60:
        return "刚刚"
    if seconds < 3600:
        return "%d 分钟前" % (seconds // 60)
    return "%d 小时前" % (seconds // 3600)


def render(db, uid, now=None, limit=5):
    """给提示词用的一段话；没有记录就返回空串。"""
    uid = str(uid or "").strip()
    if not uid:
        return ""
    now = float(now or time.time())
    rows = [row for row in recent(db, uid, limit=limit)
            if now - float(row.get("ts") or 0) <= KEEP_SECONDS]
    if not rows:
        return ""
    lines = []
    for row in rows:
        clock = _clock(row.get("ts") or 0)
        where = "群里" if row.get("group") else "私聊"
        kind = str(row.get("kind") or "")
        label = LABELS.get(kind, kind)
        lines.append("· %s（%s，%s）他说：%s" % (clock, _ago(now - float(row.get("ts") or 0)),
                                                 where, row.get("text") or ""))
    out = ["【他刚说过的话（群聊+私聊，按时间）】"] + lines
    # 只给最近 6 小时内的「别再问」提醒，免得翻旧账
    tips = []
    for kind in ("meal", "no_meal", "hungry", "sleep", "wake", "work", "sick"):
        item = latest(db, uid, kind)
        if not item or now - float(item.get("ts") or 0) > 6 * 3600:
            continue
        tip = DONT_ASK.get(kind)
        if tip and tip not in tips:
            tips.append(tip)
    if tips:
        out.append("据此：" + "；".join(tips) + "。")
    return "\n".join(out)


def meal_line(db, uid, now=None):
    """单独一句：他最近吃没吃。给主动消息的吃饭话题兜底。"""
    now = float(now or time.time())
    meal = latest(db, uid, "meal")
    no_meal = latest(db, uid, "no_meal")
    if meal and now - float(meal.get("ts") or 0) <= 6 * 3600:
        if no_meal and float(no_meal.get("ts") or 0) > float(meal.get("ts") or 0):
            return ""
        return "他%s已经吃过饭了（%s），别再问他要不要吃饭。" % (
            _ago(now - float(meal.get("ts") or 0)), _clip(meal.get("text"), 20))
    if no_meal and now - float(no_meal.get("ts") or 0) <= 6 * 3600:
        return "他%s说自己还没吃/不饿，别催他吃。" % _ago(now - float(no_meal.get("ts") or 0))
    return ""


__all__ = ["detect", "note", "latest", "recent", "render", "meal_line"]
