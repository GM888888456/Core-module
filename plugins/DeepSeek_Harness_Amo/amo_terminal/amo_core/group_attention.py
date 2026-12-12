# -*- coding: utf-8 -*-
"""群聊注意力层（Group Attention）2026-12-04。

用户口径：截图那套「潜水 → 被叫 → 关注 3 分钟 → 回潜」可以并入，但要变成
Amo 的注意力层，放在 Audience Gate 后面、主模型前面：

    群消息 → Audience Gate → Group Attention ─┬─ 丢弃（潜水态无关刷屏）
                                              └─ 激活/续期（关注窗口）

三个状态：

    DORMANT    潜水：只留 3 条预览，不进主模型
    ATTENTIVE  关注：窗口内「有效」消息才进主模型，每次有效互动续期
    RECENT     刚参与过：给私聊用的一句话快照（不是长期状态，也不重放群聊）

几条硬规矩（都是踩过的坑）：

1. **窗口起点不写死**：``attention_until = 最后一次有效互动 + window``，
   不是「被叫之后固定 180 秒」——有人 4 分钟后接话也必须还在窗口里。
2. **不让模型逐条判断有没有意思**：只有硬信号（@ / 回复 / 叫名字 / 他说话）
   才开窗，窗口内只用结构规则（话题词重合、同一批人、回她）续期，不调模型。
3. **窗口内 ≠ 全部进模型**：无关刷屏只进预览缓冲，不进 prompt；否则只是把
   「永久群上下文」换成「3 分钟群上下文」，成本照样爆。
4. **私聊只读 RECENT**：他问「刚才群里聊什么」时读快照，不把整段群聊塞回去。

模块纯标准库、可注入时钟，宿主可直接跑 ``tests/test_group_attention.py``。
"""

from __future__ import annotations

import random
import re
import time

DORMANT = "dormant"
ATTENTIVE = "attentive"
RECENT = "recent"

TRIGGER_NONE = ""
TRIGGER_AT = "at"          # @ 她
TRIGGER_REPLY = "reply"    # 回复她 / 接她的话
TRIGGER_NAME = "name"      # 叫了她的名字
TRIGGER_HIM = "him"        # 他（恋人/主人）在群里说话
TRIGGER_TOPIC = "topic"    # 续着刚才的话题
TRIGGER_PEEK = "peek"      # 潜水态偶尔探头（限频）

DEFAULT_WINDOW = 180.0          # 3 分钟关注窗口
DEFAULT_RECENT_TTL = 45 * 60.0  # RECENT 给私聊留 45 分钟
DEFAULT_PEEK_GAP = 10 * 60.0    # 潜水态探头：同群 10 分钟最多一次
MAX_BUFFER = 24                 # 预览缓冲（只进内存，不进 prompt）
MAX_THREAD = 8                  # 窗口内真正给模型看的条数
MAX_ANCHORS = 4                 # 话题锚点（最近几句有效话）
MAX_SEED = 6                    # 开窗时先垫几句前因：不然她只看到「被叫的那一句」
MAX_CONTEXT = 6                 # 潜水探头时给模型看的「刚才群里」条数
PEEK_CONTEXT_TTL = 180.0        # 探头之后这段时间内，还给这几句上下文
AFTER_REPLY_GRACE = 90.0        # 她刚说完话，接着她话的人再开口算同一段

_INVISIBLE_RE = re.compile(r"[\u200b-\u200f\u2060\ufeff]")
_PUNCT_RE = re.compile(r"^[\W_]+$")
_LAUGH_RE = re.compile(r"^(?:[哈呵嘿嘻h]{3,}|2{3,}|6{3,}|草+|笑死|233+|awsl)+$", re.I)
_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")
#: 这些字出现的位置基本是虚词，拿它们组的双字不算话题词
_STOP_CHARS = set("的了是我你他她它在有和就不都一个上也很到说要去会着没看这那些吗呢吧啊哦嗯好对的什怎样们咱把被给还又才再")
#: 这些双字到处都有，拿来判「同一个话题」等于没判
_STOP_BIGRAMS = set("""
今天 明天 昨天 现在 刚才 刚刚 时候 我们 你们 他们 她们 这个 那个 这些 那些
什么 怎么 怎样 可以 不是 没有 就是 还是 但是 因为 所以 然后 感觉 真的 有点
一下 知道 觉得 应该 可能 其实 反正 之类 这种 那种 一直 不过 要是 如果 已经
""".split())
#: 问句结尾（跟 audience.QUESTION_RE 同口径，别在两边各写一份）
_QUESTION_RE = re.compile(
    r"(?:[？?]|吗|呢|怎么|为什么|多少|几点|哪[个里儿]|是不是|有没有"
    r"|是吧|对吧|对不对|好不好|行不行|可不可以|咋样|咋办|如何)\s*$"
)
#: 「贵不贵 / 去不去 / 好不好吃」型问句
_ABU_A_RE = re.compile(r"([\u4e00-\u9fff])不\1")


def _clean(text) -> str:
    return re.sub(r"\s+", " ", _INVISIBLE_RE.sub("", str(text or ""))).strip()


def short(text, limit=80) -> str:
    body = _clean(text)
    if limit and len(body) > limit:
        return body[: max(0, limit - 1)] + "…"
    return body


def keywords(text) -> set:
    """话题词：中文双字（去虚词）+ 英文/数字词（≥3 位）。

    不追求分词准确，只求「同一件事」能撞上两三个词、不同的事撞不上。
    """
    body = _clean(text).lower()
    out = set()
    for word in re.findall(r"[a-z0-9]{3,}", body):
        out.add(word)
    for run in _CJK_RE.findall(body):
        for i in range(len(run) - 1):
            gram = run[i:i + 2]
            if gram[0] in _STOP_CHARS or gram[1] in _STOP_CHARS:
                continue
            if gram in _STOP_BIGRAMS:
                continue
            out.add(gram)
    return out


def is_junk(text) -> bool:
    """没有信息量的一行：空、纯标点、纯表情、哈哈哈、666。"""
    body = _clean(text)
    if not body:
        return True
    if len(body) <= 1:
        return True
    if _PUNCT_RE.match(body):
        return True
    if _LAUGH_RE.match(body.lower()):
        return True
    if not re.search(r"[\u4e00-\u9fffA-Za-z0-9]", body):
        return True
    return False


def is_substantive(text) -> bool:
    body = _clean(text)
    return (not is_junk(body)) and len(body) >= 3


def is_question(text) -> bool:
    body = _clean(text)
    return bool(_QUESTION_RE.search(body) or _ABU_A_RE.search(body))


def topic_hit(a: str, b: str) -> bool:
    """两句话是不是一个话题：长句要撞 2 个词；很短的句子（「火锅」）撞 1 个就算。"""
    ka, kb = keywords(a), keywords(b)
    if not ka or not kb:
        return False
    overlap = len(ka & kb)
    if overlap <= 0:
        return False
    if overlap >= 2:
        return True
    a_body, b_body = _clean(a), _clean(b)
    if len(a_body) <= 3 or len(b_body) <= 3:
        return True
    # 短句之间撞一个实词就是同一件事（「那家火锅店排队吗」↔「火锅我也想吃了」）
    return len(a_body) <= 12 and len(b_body) <= 12


def _ago(seconds: float) -> str:
    seconds = max(0.0, float(seconds or 0))
    if seconds < 60:
        return "刚刚"
    if seconds < 3600:
        return "%d 分钟前" % int(seconds // 60)
    return "%d 小时前" % int(seconds // 3600)


class GroupAttention:
    """每个群一间「注意力房间」，状态全在内存（窗口本来就短）。"""

    def __init__(self, *, window=DEFAULT_WINDOW, recent_ttl=DEFAULT_RECENT_TTL,
                 peek_gap=DEFAULT_PEEK_GAP, max_buffer=MAX_BUFFER,
                 max_thread=MAX_THREAD, clock=None, window_jitter=0.0, rng=None):
        self.window = max(30.0, float(window or DEFAULT_WINDOW))
        # 2026-12-04：关注窗口不再固定 N 秒，每次开窗/续期现掷一个时长，
        # 免得群里出现「精准 3 分钟后突然失忆」的机械感。
        self.window_jitter = max(0.0, min(0.9, float(window_jitter or 0)))
        self._rng = rng or random
        self.recent_ttl = max(60.0, float(recent_ttl or DEFAULT_RECENT_TTL))
        self.peek_gap = max(0.0, float(peek_gap or 0))
        self.max_buffer = max(4, int(max_buffer or MAX_BUFFER))
        self.max_thread = max(2, int(max_thread or MAX_THREAD))
        self._clock = clock or time.time
        self._rooms: dict[str, dict] = {}
        self._recent: dict[str, dict] = {}

    # ---------- 内部 ----------
    def _now(self, now=None) -> float:
        return float(self._clock() if now is None else now)

    def _room(self, umo, now=None) -> dict:
        umo = str(umo or "")
        room = self._rooms.get(umo)
        if room is None:
            room = {
                "umo": umo, "name": "", "state": DORMANT, "until": 0.0,
                "buffer": [], "thread": [], "anchors": [],
                "participants": {}, "trigger": {},
                "last_msg": "", "last_who": "", "last_ts": 0.0,
                "last_valid_ts": 0.0,
                "amo_last_reply": "", "amo_reply_ts": 0.0, "amo_reply_is_q": False,
                "peek_ts": 0.0, "peek_until": 0.0,
            }
            self._rooms[umo] = room
        return room

    @staticmethod
    def _push(bucket: list, row: dict, cap: int) -> None:
        bucket.append(row)
        if len(bucket) > cap:
            del bucket[: len(bucket) - cap]

    def _expire(self, room: dict, now: float) -> bool:
        """窗口到点就回潜：预览只留最后 3 条，RECENT 由 note_reply 留着。"""
        if room.get("state") != ATTENTIVE:
            return False
        if float(room.get("until") or 0) > now:
            return False
        room["state"] = DORMANT
        room["until"] = 0.0
        room["thread"] = []
        room["anchors"] = []
        room["trigger"] = {}
        if len(room.get("buffer") or []) > 3:
            room["buffer"] = room["buffer"][-3:]
        return True

    def _draw_window(self) -> float:
        """这一次关注窗口多长：以 window 为均值上下浮动，夹在 45~900 秒。"""
        if self.window_jitter <= 0:
            return self.window
        low = max(0.2, 1.0 - self.window_jitter)
        high = 1.0 + self.window_jitter
        try:
            factor = float(self._rng.uniform(low, high))
        except Exception:
            factor = 1.0
        return max(45.0, min(900.0, self.window * factor))

    def _open(self, room: dict, text: str, who: str, kind: str, now: float) -> None:
        room["state"] = ATTENTIVE
        room["until"] = now + self._draw_window()
        room["last_valid_ts"] = now
        room["trigger"] = {"text": short(text, 80), "who": str(who or ""), "kind": kind, "ts": now}
        self._anchor(room, text)
        # 2026-12-03：开窗先把刚才群里那几句垫进去。以前只写「被叫的这一句」，
        # 于是她醒来先问「在说什么」——被注意力层跳过的群消息根本不在会话历史里。
        self._seed(room, now)
        self._thread(room, "user", who, text, now)

    def _seed(self, room: dict, now: float) -> None:
        """把缓冲区里刚说过的几句写进 thread（当前这条由 _open 自己写，不重复）。"""
        rows = [row for row in (room.get("buffer") or [])
                if isinstance(row, dict) and not row.get("junk")
                and str(row.get("text") or "").strip()]
        if rows:
            rows = rows[:-1]
        for row in rows[-MAX_SEED:]:
            self._thread(room, "user", row.get("who") or "", row.get("text") or "",
                         float(row.get("ts") or now))

    @staticmethod
    def _anchor(room: dict, text: str) -> None:
        body = short(text, 100)
        if not body:
            return
        anchors = [item for item in room.get("anchors") or [] if item != body]
        anchors.append(body)
        room["anchors"] = anchors[-MAX_ANCHORS:]

    def _thread(self, room: dict, role: str, who: str, text: str, now: float) -> None:
        body = short(text, 120)
        if not body:
            return
        label = "你" if role == "bot" else (who or "群友")
        room["thread"].append({"role": role, "who": label, "text": body, "ts": now})
        if len(room["thread"]) > self.max_thread:
            del room["thread"][: len(room["thread"]) - self.max_thread]

    def _relevant(self, room: dict, text: str, uid: str, now: float = 0.0) -> bool:
        if any(topic_hit(text, anchor) for anchor in room.get("anchors") or []):
            return True
        uid = str(uid or "")
        in_thread = bool(uid) and uid in (room.get("participants") or {})
        spoke_at = float(room.get("amo_reply_ts") or 0)
        fresh = bool(spoke_at) and 0 <= now - spoke_at <= AFTER_REPLY_GRACE
        # 她刚说完话的 90 秒里，刚跟她说话的人再开口就是同一段。
        # 2026-12-03 实测：她问了句「你在说啥」，对方回答不带任何话题词，
        # 整段窗口全判「换了话题」→ 她开口一句之后四分钟装死。
        if in_thread and fresh and not is_junk(text):
            return True
        # 她上一句是问句 → 别人回来什么都算接上（答案本来就不会撞话题词）
        if room.get("amo_reply_is_q") and not is_junk(text):
            if spoke_at and 0 <= now - spoke_at <= self.window + 60:
                return True
        # 刚才在说话的人问了一句 → 算延续（「那后来呢？」）
        if in_thread and is_question(text):
            return True
        return False

    def _peek_allowed(self, room: dict, now: float) -> bool:
        if self.peek_gap <= 0:
            return False
        return now - float(room.get("peek_ts") or 0) >= self.peek_gap

    @staticmethod
    def _result(room: dict, now: float, *, trigger=TRIGGER_NONE, wake=False,
                extend=False, skip_llm=True, peek=False, reason="") -> dict:
        return {
            "state": room.get("state") or DORMANT,
            "trigger": trigger,
            "wake": bool(wake),
            "extend": bool(extend),
            "skip_llm": bool(skip_llm),
            "peek": bool(peek),
            "reason": reason,
            "window_left": max(0, int(float(room.get("until") or 0) - now)),
            "preview": len(room.get("buffer") or []),
        }

    # ---------- 对外 ----------
    def observe(self, umo, text, *, who="", uid="", group_name="",
                mentions_me=False, replies_to_me=False, named_me=False,
                targets_other=False, is_lover=False, is_spam=False, now=None) -> dict:
        """收到一条群消息：记预览、判触发、决定要不要进主模型。"""
        now = self._now(now)
        room = self._room(umo, now)
        if group_name and not room["name"]:
            room["name"] = short(group_name, 30)
        body = _clean(text)
        junk = is_junk(body)
        substantive = is_substantive(body)
        self._expire(room, now)
        self._push(room["buffer"], {"role": "user", "who": str(who or "群友")[:20],
                                    "uid": str(uid or ""), "text": short(body, 120),
                                    "ts": now, "junk": junk}, self.max_buffer)
        if uid:
            room["participants"][str(uid)] = str(who or "群友")[:20]
        room["last_msg"] = short(body, 120)
        room["last_who"] = str(who or "群友")[:20]
        room["last_ts"] = now

        # 1) 硬触发：@ / 回她 / 叫名字 / 他说话（他 @ 别人时不算）
        trigger = TRIGGER_NONE
        if mentions_me:
            trigger = TRIGGER_AT
        elif replies_to_me:
            trigger = TRIGGER_REPLY
        elif named_me:
            trigger = TRIGGER_NAME
        elif is_lover and substantive and not is_spam and not targets_other:
            trigger = TRIGGER_HIM
        if trigger:
            self._open(room, body, who, trigger, now)
            return self._result(room, now, trigger=trigger, wake=True, extend=True,
                                skip_llm=False, reason="硬触发：" + trigger)

        # 2) 关注窗口内：只有有效互动才续期并放行
        if room["state"] == ATTENTIVE:
            if is_spam or junk or targets_other or not substantive:
                return self._result(room, now, skip_llm=True, reason="窗口内无关/刷屏")
            if self._relevant(room, body, uid, now):
                room["until"] = now + self._draw_window()
                room["last_valid_ts"] = now
                self._anchor(room, body)
                self._thread(room, "user", who, body, now)
                return self._result(room, now, trigger=TRIGGER_TOPIC, extend=True,
                                    skip_llm=False, reason="续上刚才的话题")
            return self._result(room, now, skip_llm=True, reason="窗口内但换了话题")

        # 3) 潜水态：默认不看；偶尔探头（限频），问句/长一点的才值得
        if is_spam or junk or targets_other or not substantive:
            return self._result(room, now, skip_llm=True, reason="潜水态无关")
        if self._peek_allowed(room, now) and (is_question(body) or len(body) >= 8):
            room["peek_ts"] = now
            room["peek_until"] = now + PEEK_CONTEXT_TTL
            room["trigger"] = {"text": short(body, 80), "who": str(who or ""),
                               "kind": TRIGGER_PEEK, "ts": now}
            return self._result(room, now, trigger=TRIGGER_PEEK, skip_llm=False,
                                peek=True, reason="潜水态探头")
        return self._result(room, now, skip_llm=True, reason="潜水态：只看不接")

    def note_reply(self, umo, text, *, now=None) -> dict:
        """她在这个群开口了 → 续窗 + 写 RECENT（给私聊那句「刚才聊什么」）。"""
        now = self._now(now)
        body = _clean(text)
        if not body:
            return {}
        room = self._room(umo, now)
        self._expire(room, now)
        # 先开窗（把前因垫进 thread），再写她这一句，顺序才对得上
        if room["state"] != ATTENTIVE:
            anchor = room.get("last_msg") or ""
            self._open(room, anchor, room.get("last_who") or "", TRIGGER_TOPIC, now)
        room["amo_last_reply"] = short(body, 160)
        room["amo_reply_ts"] = now
        room["amo_reply_is_q"] = is_question(body)
        self._thread(room, "bot", "", body, now)
        room["until"] = now + self._draw_window()
        room["last_valid_ts"] = now
        # 「在说什么」这种空问句不该当话题锚点，否则后面谁说话都撞不上
        if not (len(body) <= 8 and is_question(body)):
            self._anchor(room, body)   # 她自己的话也是话题锚点
        names = []
        for name in (room.get("participants") or {}).values():
            name = str(name or "")
            if name and name not in names:
                names.append(name)
        snap = {
            "umo": str(umo or ""),
            "name": room.get("name") or "",
            "topic": short((room.get("trigger") or {}).get("text") or room.get("last_msg") or body, 80),
            "last_message": short(room.get("last_msg") or "", 80),
            "last_who": short(room.get("last_who") or "", 20),
            "amo_last_reply": short(body, 120),
            "participants": names[-4:],
            "ts": now,
        }
        self._recent[str(umo or "")] = snap
        return snap

    def state_of(self, umo, *, now=None) -> str:
        now = self._now(now)
        room = self._rooms.get(str(umo or ""))
        if room is not None:
            self._expire(room, now)
            if room.get("state") == ATTENTIVE:
                return ATTENTIVE
        snap = self._recent.get(str(umo or ""))
        if snap and 0 <= now - float(snap.get("ts") or 0) <= self.recent_ttl:
            return RECENT
        return DORMANT

    def window_block(self, umo, *, now=None, limit=MAX_THREAD) -> str:
        """关注窗口内真正给模型看的那几行（压缩过、只留相关的）。"""
        now = self._now(now)
        room = self._rooms.get(str(umo or ""))
        if room is None:
            return ""
        self._expire(room, now)
        if room.get("state") != ATTENTIVE:
            return ""
        rows = [row for row in (room.get("thread") or [])
                if now - float(row.get("ts") or 0) <= self.window + 60][-max(2, int(limit or MAX_THREAD)):]
        if not rows:
            return ""
        merged: list[list[str]] = []
        for row in rows:
            who = str(row.get("who") or "群友")
            text = short(row.get("text") or "", 100)
            if not text:
                continue
            if merged and merged[-1][0] == who and row.get("role") != "bot":
                merged[-1][1] = short(merged[-1][1] + " / " + text, 140)
            else:
                merged.append([who, text])
        body = "\n".join("%s：%s" % (who, text) for who, text in merged)
        head = "【群聊关注】你正在听这个群，刚才群里是这么说的（按时间顺序）："
        return (head + "\n" + body
                + "\n（只接与上面有关的；别的刷屏不用理，也别把这几行复述出来。）")

    def context_block(self, umo, *, now=None, limit=MAX_CONTEXT) -> str:
        """这一轮真正该给模型的群聊上下文。

        关注窗口里给 thread；潜水态刚探头、还没回话时给缓冲里最近几句。
        以前潜水探头什么都不给，模型手里只有孤立的一句 →「你在说什么」。
        """
        now = self._now(now)
        room = self._rooms.get(str(umo or ""))
        if room is None:
            return ""
        self._expire(room, now)
        if room.get("state") == ATTENTIVE:
            return self.window_block(umo, now=now)
        if float(room.get("peek_until") or 0) < now:
            return ""
        rows = [row for row in (room.get("buffer") or [])
                if isinstance(row, dict) and not row.get("junk")
                and str(row.get("text") or "").strip()]
        if not rows:
            return ""
        lines = []
        last = ""
        for row in rows[-max(2, int(limit or MAX_CONTEXT)):]:
            who = str(row.get("who") or "群友")[:20]
            text = short(row.get("text") or "", 60)
            if not text:
                continue
            if who == last and lines:
                lines[-1] = short(lines[-1] + " / " + text, 100)
            else:
                lines.append("%s：%s" % (who, text))
            last = who
        if not lines:
            return ""
        return ("【群聊刚才】你没一直跟着，这几句是前因（按时间顺序）：\n"
                + "\n".join(lines)
                + "\n（就着这些说。别问「你们在说什么」，也别把这几行复述出来；"
                  "接不上就挑一句在意的接。）")

    def recent_lines(self, *, now=None, limit=2) -> list:
        """私聊用：刚才在哪个群聊了什么、你最后说了什么。"""
        now = self._now(now)
        rows = []
        for snap in sorted(self._recent.values(), key=lambda item: -float(item.get("ts") or 0)):
            age = now - float(snap.get("ts") or 0)
            if age < 0 or age > self.recent_ttl:
                continue
            topic = str(snap.get("topic") or "").strip()
            reply = str(snap.get("amo_last_reply") or "").strip()
            if not (topic or reply):
                continue
            line = "【刚才在群里】%s：%s" % (snap.get("name") or "那个群", topic or "（没记住具体话题）")
            if reply:
                line += "；你最后说：「%s」" % reply
            line += "（%s）" % _ago(age)
            rows.append(line)
        return rows[:max(1, int(limit or 1))]

    def preview(self, umo, limit=3) -> list:
        room = self._rooms.get(str(umo or ""))
        if room is None:
            return []
        return list(room.get("buffer") or [])[-max(1, int(limit or 1)):]

    def status(self, *, now=None, limit=6) -> dict:
        """面板/排查用：每个群现在的状态、剩多少窗口、刚才在聊什么。"""
        now = self._now(now)
        rooms = []
        for umo, room in list(self._rooms.items())[-max(1, int(limit or 6)):]:
            self._expire(room, now)
            buffer = room.get("buffer") or []
            participants = room.get("participants") or {}
            last_valid = float(room.get("last_valid_ts") or 0)
            rooms.append({
                "umo": umo,
                "name": room.get("name") or "",
                "state": room.get("state") or DORMANT,
                "window_left": max(0, int(float(room.get("until") or 0) - now)),
                "window_total": max(0, int(float(room.get("until") or 0) - last_valid)) if last_valid else 0,
                "trigger": str((room.get("trigger") or {}).get("kind") or ""),
                "trigger_text": str((room.get("trigger") or {}).get("text") or ""),
                "last": (str(room.get("last_who") or "") + "：" + str(room.get("last_msg") or ""))[:80],
                "preview": len(buffer),
                "thread": len(room.get("thread") or []),
                "people": len(participants),
                "since_last": max(0, int(now - float(room.get("last_ts") or now))),
                "since_valid": max(0, int(now - last_valid)) if last_valid else 0,
                "junk": sum(1 for row in buffer if isinstance(row, dict) and row.get("junk")),
                "anchor": str((room.get("anchors") or [""])[-1] or "")[:40],
            })
        return {"window": int(self.window), "window_random": self.window_jitter,
                "rooms": rooms, "recent": self.recent_lines(now=now, limit=3)}

    def export_recent(self) -> dict:
        return {"version": 1, "items": dict(self._recent)}

    def import_recent(self, data) -> int:
        if not isinstance(data, dict):
            return 0
        items = data.get("items") if isinstance(data.get("items"), dict) else data
        count = 0
        for umo, snap in (items or {}).items():
            if not isinstance(snap, dict):
                continue
            self._recent[str(umo)] = dict(snap)
            count += 1
        return count


# ---------------------------------------------------------------------------
# 宿主接线：只在插件里用，函数本身不依赖 astrbot
# ---------------------------------------------------------------------------

def is_group_umo(umo) -> bool:
    text = str(umo or "").lower()
    return "group" in text


def group_name_of(event) -> str:
    for holder in (getattr(event, "message_obj", None), event):
        for attr in ("group", "group_info"):
            group = getattr(holder, attr, None) if holder is not None else None
            if group is None:
                continue
            for key in ("group_name", "name", "group_id"):
                value = getattr(group, key, None)
                if value:
                    return str(value)
    return ""


def setup(plugin) -> None:
    """插件 __init__ 里调一次：建实例 + 把私聊用的 RECENT 从库里捞回来。"""
    try:
        window = float(plugin.cfg_int("group_attention_window", 180) or 180)
    except Exception:
        window = DEFAULT_WINDOW
    try:
        peek_gap = float(plugin.cfg_int("group_attention_peek_gap", 600) or 0)
    except Exception:
        peek_gap = DEFAULT_PEEK_GAP
    try:
        jitter = float(plugin.cfg_float("group_attention_window_random", 0.5) or 0)
    except Exception:
        jitter = 0.5
    plugin.attention = GroupAttention(window=window, peek_gap=peek_gap,
                                      window_jitter=jitter)
    try:
        plugin.attention.import_recent(plugin.db.kv_get("group_attention_recent", {}) or {})
    except Exception:
        pass


def save_recent(plugin, *, force=False) -> None:
    attention = getattr(plugin, "attention", None)
    if attention is None:
        return
    now = time.time()
    last = float(getattr(plugin, "_attention_saved_at", 0) or 0)
    if not force and now - last < 30:
        return
    try:
        plugin.db.kv_set("group_attention_recent", attention.export_recent())
        plugin._attention_saved_at = now
    except Exception:
        pass


def observe_event(plugin, event, text, *, spam_reason="") -> dict:
    """on_message 里调：算硬信号 → 过注意力层 → 把结论挂到 event 上。"""
    attention = getattr(plugin, "attention", None)
    if attention is None:
        return {}
    umo = str(getattr(event, "unified_msg_origin", "") or "")
    if not umo:
        return {}
    try:
        who = str(event.get_sender_name() or "")
    except Exception:
        who = ""
    try:
        uid = str(plugin._canonical_uid(event) or "")
    except Exception:
        uid = ""
    # 她自己的号不参与注意力统计（有的协议端会把机器人自己的消息也推回来）
    try:
        if uid and uid == str(event.get_self_id() or ""):
            return {}
    except Exception:
        pass
    mentions_me = bool(getattr(event, "amo_real_wake", False))
    named = False
    try:
        named = bool(plugin._taunt_mentions_her(event, text))
    except Exception:
        named = False
    replies_to_me = False
    if not mentions_me and not named:
        try:
            replies_to_me = bool(plugin._is_talking_to_me(event))
        except Exception:
            replies_to_me = False
    targets_other = False
    try:
        for comp in (getattr(getattr(event, "message_obj", None), "message", None) or []):
            if comp.__class__.__name__ != "At":
                continue
            qq = str(getattr(comp, "qq", "") or "")
            if qq and qq not in (str(event.get_self_id() or ""), "all"):
                targets_other = True
                break
    except Exception:
        targets_other = False
    is_lover = bool(getattr(event, "amo_sender_is_lover", False))
    result = attention.observe(
        umo, text, who=who, uid=uid, group_name=group_name_of(event),
        mentions_me=mentions_me, replies_to_me=replies_to_me, named_me=named,
        targets_other=targets_other, is_lover=is_lover, is_spam=bool(spam_reason),
    )
    try:
        event.amo_attention = result
        event.amo_attention_state = result.get("state") or DORMANT
    except Exception:
        pass
    return result


def note_reply(plugin, umo, text) -> None:
    """她的消息真的发出去了：续窗 + 写 RECENT。私聊不记。"""
    attention = getattr(plugin, "attention", None)
    if attention is None or not is_group_umo(umo):
        return
    try:
        attention.note_reply(umo, text)
    except Exception:
        return
    save_recent(plugin)


def status_axes(room) -> dict:
    """一间群 → 面板「群聊注意层」雷达的六根轴（0~1）。

    关注=现在是不是在听；窗口=这次关注还剩多少；线索=窗口里攒了几句话；
    参与=几个人在说；温度=离最后一次有效互动多久；纯度=非垃圾消息占比。
    """
    room = room if isinstance(room, dict) else {}
    state = str(room.get("state") or DORMANT)
    level = 1.0 if state == ATTENTIVE else (0.55 if state == RECENT else 0.12)
    window_left = float(room.get("window_left") or 0)
    window_total = float(room.get("window_total") or room.get("window") or DEFAULT_WINDOW)
    window = 0.0
    if level >= 0.5 and window_total > 0:
        window = max(0.0, min(1.0, window_left / window_total))
    thread = min(1.0, float(room.get("thread") or 0) / 8.0)
    people = min(1.0, float(room.get("people") or 0) / 5.0)
    since = float(room.get("since_valid") or 0)
    warmth = max(0.0, 1.0 - since / 900.0) if since else (1.0 if level >= 0.5 else 0.2)
    preview = max(1.0, float(room.get("preview") or 0))
    signal = max(0.0, 1.0 - float(room.get("junk") or 0) / preview)
    return {
        "attention": level,
        "window": window,
        "thread": thread,
        "people": people,
        "warmth": warmth,
        "signal": signal,
    }


def status(plugin) -> dict:
    """面板读取：注意力层当前状态（拿不到就空 dict，面板不会因此报错）。"""
    attention = getattr(plugin, "attention", None)
    if attention is None:
        return {}
    try:
        return attention.status()
    except Exception:
        return {}


def prompt_extra(plugin, event, *, is_group=None) -> list:
    """给系统提示补的两块：群里的关注窗口 / 私聊里的「刚才在群里」。"""
    attention = getattr(plugin, "attention", None)
    if attention is None:
        return []
    umo = str(getattr(event, "unified_msg_origin", "") or "")
    if is_group is None:
        try:
            is_group = not event.is_private_chat()
        except Exception:
            is_group = False
    if is_group:
        block = ""
        try:
            block = attention.context_block(umo)
        except Exception:
            block = ""
        return [block] if block else []
    text = str(getattr(event, "message_str", "") or "")
    if not re.search(r"(群|群里|刚才|刚刚|聊什么|说什么|谁说的|他们)", text):
        return []
    lines = []
    try:
        lines = attention.recent_lines(limit=2)
    except Exception:
        lines = []
    if not lines:
        return []
    return ["\n".join(lines)
            + "\n（这是你刚才在群里参与的对话，只按这几句说；不要编群里的细节，也别复述整段。）"]


__all__ = [
    "DORMANT", "ATTENTIVE", "RECENT",
    "TRIGGER_NONE", "TRIGGER_AT", "TRIGGER_REPLY", "TRIGGER_NAME",
    "TRIGGER_HIM", "TRIGGER_TOPIC", "TRIGGER_PEEK",
    "DEFAULT_WINDOW", "DEFAULT_RECENT_TTL", "DEFAULT_PEEK_GAP",
    "GroupAttention", "keywords", "is_junk", "is_substantive", "is_question",
    "topic_hit", "short", "is_group_umo", "group_name_of",
    "setup", "save_recent", "observe_event", "note_reply", "prompt_extra", "status",
    "status_axes",
]
