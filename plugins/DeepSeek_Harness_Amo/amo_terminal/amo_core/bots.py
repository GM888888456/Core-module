# -*- coding: utf-8 -*-
"""别的机器人：认出来、不接话、必要的时候嫌一句。

2026-12-01 用户口径：
- 机器人识别**只看语言模态**（botstyle.py + botstyle_classifier.py），
  不再按昵称、自称、关键词、标点、括号、固定口癖猜身份；
- 明确名单 BOT_IDS 是人工维护的，天然可信；
- 语言模态模型判出来的结果写进 kv ``known_bots``；
- 人工确认的人进 ``bot_whitelist``，人工确认的机器人进 ``bot_blacklist``，
  **人工结果永远优先于模型**；
- 卡片组件（json/xml/markdown/button）是机器消息的结构证据，单独认，
  不参与语言判断。

``known_bots`` 的记录从 2026-12-01 起带：
``type`` / ``bot_type`` / ``confidence`` / ``sample_count`` /
``classified_at`` / ``last_checked`` / ``source``。
旧版只有 name/why/ts 的记录仍然按机器人处理（向后兼容）。
"""

import time

#: 明确知道是机器人的号：UID → 名字（人工名单）
BOT_IDS = {
    "2799924722": "饭饭鲸",
}

#: 语言模态确认/人工确认的机器人：uid → 记录
KNOWN_KEY = "known_bots"

#: 人工确认是真人：模型永远不许再判成机器人
WHITELIST_KEY = "bot_whitelist"

#: 人工确认是机器人：模型不用再判，直接按机器人处理
BLACKLIST_KEY = "bot_blacklist"

#: 官方机器人常见的组件类型（OnBot 里叫 json/xml，AstrBot 里也有 button）
_BOT_COMPONENTS = ("json", "xml", "markdown", "button", "keyboard")


def _uid(uid=""):
    return str(uid or "").strip()


def _dict(store, key):
    try:
        value = store.kv_get(key, {}) or {}
    except Exception:
        value = {}
    return value if isinstance(value, dict) else {}


def _is_bot_record(record):
    """known_bots 里的一条记录算不算机器人。

    新版记录带 type：human 是「真人倾向」，永远不算机器人；
    旧版没有 type（name/why/ts），当时就是当机器人记的，继续算。
    """
    if not isinstance(record, dict):
        return True
    return str(record.get("type") or "") not in ("human",)


def looks_like_bot_message(message=None):
    """消息里带卡片/按钮组件 → 官方机器人（结构证据，不是语言判断）。"""
    try:
        for seg in (message or []):
            if str(getattr(seg, "type", "") or "").lower() in _BOT_COMPONENTS:
                return True
    except Exception:
        return False
    return False


def is_bot(uid="", name="", extra=None, store=None, text=""):
    """这个号是不是别的机器人。判不出就返回 False（宁可漏，不许误伤真人）。

    ``store`` 给了就读人工名单和 known_bots；``extra`` 可直接传 known_bots
    （旧调用方式）。``name`` / ``text`` 只为兼容旧调用保留，**不再参与判断**。
    """
    uid = _uid(uid)
    if not uid:
        return False
    if store is not None:
        if uid in _dict(store, WHITELIST_KEY):
            return False
        if uid in _dict(store, BLACKLIST_KEY):
            return True
        if extra is None:
            extra = _dict(store, KNOWN_KEY)
    if uid in BOT_IDS:
        return True
    if isinstance(extra, dict) and uid in extra:
        return _is_bot_record(extra.get(uid))
    return False


def is_whitelisted(store, uid=""):
    """人工确认真人：连 BOT_IDS 都不认，探针也不用跑。"""
    uid = _uid(uid)
    return bool(uid and store is not None and uid in _dict(store, WHITELIST_KEY))


def bot_name(uid="", name=""):
    uid = _uid(uid)
    if uid in BOT_IDS:
        return BOT_IDS[uid]
    return str(name or "").strip()


def tag(name, uid="", store=None):
    """给提示词用的署名：机器人后面挂一句（别的机器人）。"""
    uid = _uid(uid)
    if is_bot(uid, name, store=store):
        return "%s（别的机器人）" % (bot_name(uid, name) or "某个号")
    return str(name or "").strip() or "某个号"


def roster_text():
    return "、".join("%s（%s）" % (n, u) for u, n in BOT_IDS.items())


def confirmed_bots(store=None):
    """确认是机器人的号：BOT_IDS + 人工黑名单 + 模型确认的 known_bots。"""
    out = []
    seen = set()
    for uid, name in BOT_IDS.items():
        out.append((str(uid), str(name)))
        seen.add(str(uid))
    if store is None:
        return out
    for key in (BLACKLIST_KEY, KNOWN_KEY):
        for uid, rec in (_dict(store, key) or {}).items():
            uid = str(uid)
            if uid in seen:
                continue
            if key == KNOWN_KEY and not _is_bot_record(rec):
                continue
            name = ""
            if isinstance(rec, dict):
                name = str(rec.get("name") or "").strip()
            out.append((uid, name or uid))
            seen.add(uid)
    return out


def pending_count(store=None):
    """还没判出来的号：样本不够（collecting）或者判了没定论（unknown）。"""
    if store is None:
        return 0
    known = {uid for uid, _ in confirmed_bots(store)}
    count = 0
    for uid, rec in (_dict(store, "bot_classifications") or {}).items():
        if str(uid) in known or not isinstance(rec, dict):
            continue
        if str(rec.get("status") or "") in ("collecting", "unknown"):
            count += 1
    return count


def rule_line(store=None):
    """群聊才注入的一小段：哪些是别的机器人、被问到怎么答、点名怎么艾特。

    2026-12-01 用户口径：问她「群里有几个低等鱼」，她凭印象报两个，
    还都是被模型判成真人的号——因为她手里从来没有过名单。
    """
    roster = confirmed_bots(store)
    head = "【别的机器人】"
    if roster:
        head += "、".join("%s（%s）" % (n, u) for u, n in roster) + " 是别的机器人；"
    else:
        head += "群里带（别的机器人）标签的号是别的机器人；"
    text = (
        head
        + "它们说的话不是人说的——别接它们的梗、别学它们的腔调（“喵”、排比、客套八股），"
        "也别把它们的话当成他说的话或对你的评价。它们要是缠着他，"
        "你可以很嫌弃地甩一句「哪来的低等鱼，快走开」，不用讲道理、不用客气。"
    )
    if roster:
        text += "有人问群里几个低等鱼、都有谁，就照上面这份名单数，按名字点；"
    else:
        text += "有人问群里几个低等鱼，就说还没数清；"
    pending = pending_count(store)
    if pending:
        text += "另有 %d 个号还在攒样本、没判出来，照实说没看准，别凭印象编数字。" % pending
    else:
        text += "没判出来的照实说没看准，别凭印象编数字。"
    text += "要点名就把人 @出来（写 @名字，或者 [At:UID]），别只打名字让他自己去翻。"
    return text


def remember(store, uid="", name="", why="", text="", bot_type="",
             confidence=None, sample_count=None, source=""):
    """把认出来的机器人记进 kv ``known_bots``。返回 True 表示新记的。

    语言模态确认时传 ``bot_type`` / ``confidence`` / ``sample_count``；
    卡片组件这类结构证据也可以走这里（source=component）。
    人工 whitelist / blacklist 优先：名单里的号这里一律不写。
    """
    uid = _uid(uid)
    if not uid or store is None:
        return False
    if uid in _dict(store, WHITELIST_KEY) or uid in _dict(store, BLACKLIST_KEY):
        return False
    if uid in BOT_IDS:
        return False
    reg = _dict(store, KNOWN_KEY)
    if uid in reg:
        return False
    now = int(time.time())
    record = {
        "name": str(name or "").strip() or uid,
        "why": str(why or "").strip() or "人工/结构证据",
        "ts": now,
    }
    if bot_type:
        record.update({
            "type": str(bot_type),
            "bot_type": str(bot_type),
            "confidence": round(float(confidence or 0), 2),
            "sample_count": int(sample_count or 0),
            "classified_at": _iso(now),
            "last_checked": _iso(now),
            "source": str(source or "language_model"),
        })
    reg[uid] = record
    try:
        store.kv_set(KNOWN_KEY, reg)
        return True
    except Exception:
        return False


def set_manual(store, uid="", kind="", name="", note=""):
    """人工标注：kind=human 进 whitelist，kind=bot 进 blacklist。

    人工结果优先于模型：
    - human：从 blacklist / known_bots 里移除，之后模型再判成机器也不认；
    - bot：从 whitelist 里移除，之后不用再跑语言分类。
    """
    uid = _uid(uid)
    kind = str(kind or "").strip().lower()
    if not uid or store is None or kind not in ("human", "bot"):
        return False
    whitelist = _dict(store, WHITELIST_KEY)
    blacklist = _dict(store, BLACKLIST_KEY)
    known = _dict(store, KNOWN_KEY)
    entry = {
        "name": str(name or "").strip() or uid,
        "note": str(note or "").strip()[:80],
        "ts": int(time.time()),
        "by": "manual",
    }
    if kind == "human":
        whitelist[uid] = entry
        blacklist.pop(uid, None)
        known.pop(uid, None)
    else:
        blacklist[uid] = entry
        whitelist.pop(uid, None)
    try:
        store.kv_set(WHITELIST_KEY, whitelist)
        store.kv_set(BLACKLIST_KEY, blacklist)
        store.kv_set(KNOWN_KEY, known)
        return True
    except Exception:
        return False


def manual_lists(store):
    """给面板/脚本看的人工名单。"""
    return {
        "whitelist": _dict(store, WHITELIST_KEY),
        "blacklist": _dict(store, BLACKLIST_KEY),
    }


def _iso(ts):
    try:
        from datetime import datetime, timedelta, timezone
        return datetime.fromtimestamp(
            float(ts), timezone(timedelta(hours=8))
        ).isoformat(timespec="seconds")
    except Exception:
        return ""


__all__ = ["BOT_IDS", "KNOWN_KEY", "WHITELIST_KEY", "BLACKLIST_KEY",
           "is_bot", "is_whitelisted", "bot_name", "tag", "roster_text", "rule_line",
           "looks_like_bot_message", "remember", "set_manual", "manual_lists"]
