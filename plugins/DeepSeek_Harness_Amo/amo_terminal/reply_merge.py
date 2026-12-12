# -*- coding: utf-8 -*-
"""多条回复合并 / 防刷屏窗口（挖矿自 astrbot_plugin_reply_merge，2026-12-06）。

presence._debounce_private 已有「同一会话连发合并」的最小版；本模块抄的是
reply_merge 里更完整的窗口语义，纯逻辑、不 import astrbot，方便单测：

  · MergeWindow：滑动窗口。首条开窗，后续消息 donate() 进来；安静期
    quiet_seconds 到点、或撞上硬上限 max_window 才收口合并回复。
  · add_ambient()：窗口开着时**其他群友**的插话只读记录——不续期、不唤醒、
    不算 unseen，旁聊不会把用户的防抖窗口越拉越长（防刷屏的关键一条）。
  · take_messages()：被新窗口顶替的旧窗口把未答内容**搬走**（rescued），
    而不是复制——迟到的旧请求不会把同一批消息答两遍。
  · 孤儿宽限：ORPHAN_GRACE_SECONDS 内旧窗口内容可被新窗口收编，
    超过 ORPHAN_MAX_AGE_SECONDS 直接丢弃，给「再也不回来的会话」封住内存。
  · parse_decision()：思考层尾缀标记 <<reply>> / <<wait 秒>> / <<ignore>>，
    以及 ignore 时可选的表情reaction标签（IGNORE_EMOJI_MAP）。

接入点（wiring 最小化，先不动 main.py/reply.py）：
  presence._debounce_private 的 buffer 可升级为 MergeWindow；
  思考层注入处用 format_thought_trajectory 渲染多轮心路。
"""

from __future__ import annotations

import re
import time
import uuid

#: 窗口被新窗口顶替后，内容可被收编的宽限秒数。
ORPHAN_GRACE_SECONDS = 5.0
#: 孤儿窗口超过这个年龄直接丢弃，给不再回来的会话封住内存。
ORPHAN_MAX_AGE_SECONDS = 600.0
#: ambient 插话单条截断与窗口内最大条数。
AMBIENT_CHARS = 120
AMBIENT_LIMIT = 6
#: 不支持转发的附件占位标签（只折一行占位，不静默丢）。
ATTACHMENT_LABELS = ("语音消息", "视频", "文件", "合并转发消息")
#: ignore 判定允许的表情 reaction 白名单。
IGNORE_EMOJI_MAP = ("OK", "赞", "鼓掌", "委屈", "疑问", "菜刀", "爱心")

#: <<reply>> / <<wait 12>> / <<ignore>>（含可选 reaction 标签）尾缀标记。
_DECISION_MARKER = re.compile(
    r"<<\s*(reply|wait|ignore)\b(?:\s+(\d+(?:\.\d+)?))?\s*(?::\s*(\S+))?\s*>>",
    re.IGNORECASE,
)
#: 默认安静期秒数（模型没给可读 wait 时的兜底）。
THINK_REPLY_PAUSE = 8.0


def merge_key(umo: str, sender_id: str) -> str:
    """防抖键：一个会话一个发送者一个窗口。"""
    return "%s:%s" % (umo, sender_id)


class BufferedMessage:
    """一条消息：到达序 + 渲染好的行（含附件占位）。"""

    __slots__ = ("order", "lines")

    def __init__(self, order, lines):
        self.order = order
        self.lines = list(lines or [])

    def has_content(self):
        return bool(self.lines)


class MergeWindow:
    """一个打开的滑动窗口（纯内存，调用方负责 asyncio 唤醒）。"""

    def __init__(self, quiet_seconds, max_window, first_message="",
                 leader_order=(0, 0, 0), leader_message_id=""):
        self.first_message = first_message
        self.leader_order = leader_order
        self.last_message_id = str(leader_message_id or "")
        self.buffer = []            # BufferedMessage 列表
        self.ambient = []           # [(order, speaker, text)] 只读插话
        self.rescued = False        # 内容是否已被新窗口搬走
        self.unseen = 0             # 未读跟随条数
        self.close_reason = ""
        self.thoughts = []          # 已渲染的心路文本（多轮）
        now = time.monotonic()
        self.started_at = now
        self.last_activity = now
        self.hard_cap = now + max(1.0, max_window)
        self.deadline = min(self.hard_cap, now + quiet_seconds)
        self.nonce = uuid.uuid4().hex[:8]

    # ---- 进件 ----
    def donate(self, order, text, extras=(), message_id=""):
        """跟随消息进窗：文本 + 附件占位折成行；唤醒窗口。"""
        lines = ["- %s" % text] if text else []
        lines.extend("- [%s]" % label for label in extras or ())
        if lines:
            self.buffer.append(BufferedMessage(order, lines))
            self.unseen += 1
        if message_id:
            self.last_message_id = str(message_id)
        self.last_activity = time.monotonic()

    def add_ambient(self, order, speaker, text):
        """其他群友的插话：只读记录，不续期、不唤醒、不算 unseen。"""
        cleaned = " ".join((text or "").split())[:AMBIENT_CHARS].strip()
        if not cleaned:
            return
        safe_speaker = " ".join((speaker or "").split())[:20].strip()
        self.ambient.append((order, safe_speaker, cleaned))
        self.ambient.sort(key=lambda item: item[0])
        if len(self.ambient) > AMBIENT_LIMIT:
            self.ambient = self.ambient[-AMBIENT_LIMIT:]

    def ambient_lines(self):
        """按到达序渲染群友插话（给 prompt 用）。"""
        return [
            "- 群友（%s）：%s" % (speaker, text) if speaker else "- 群友：%s" % text
            for _, speaker, text in self.ambient
        ]

    # ---- 出件 ----
    def all_messages(self):
        """含首条在内的全部消息，按到达序。"""
        leader = BufferedMessage(
            self.leader_order,
            ["- %s" % self.first_message] if self.first_message else [],
        )
        return sorted([*self.buffer, leader], key=lambda m: m.order)

    def take_messages(self):
        """被顶替窗口把未答内容搬走（标记 rescued，不能答第二遍）。"""
        messages = self.all_messages()
        self.rescued = True
        self.first_message = ""
        self.buffer = []
        self.unseen = 0  # 内容已搬走，没有未读剩在旧窗口
        return [m for m in messages if m.has_content()]

    def is_expired(self, now=None):
        """安静期或硬上限是否已到。"""
        now = time.monotonic() if now is None else now
        return now >= self.deadline or now >= self.hard_cap

    def orphan_age(self, now=None):
        now = time.monotonic() if now is None else now
        return now - self.started_at


def render_window(window):
    """把窗口渲染成给模型的「这一批连发」文本块。"""
    out = []
    for msg in window.all_messages():
        out.extend(msg.lines)
    out.extend(window.ambient_lines())
    return "\n".join(out)


def parse_decision(raw, default_wait=THINK_REPLY_PAUSE, random_wait=None):
    """解析思考层尾缀标记。

    返回 (action, wait, reaction)：
      action ∈ {"reply", "wait", "ignore"}；解析不出来一律 ("wait", random_wait, "")
      ——失败即等，不替模型乱回。
    """
    if random_wait is None:
        random_wait = default_wait
    text = str(raw or "")
    matches = list(_DECISION_MARKER.finditer(text))
    if matches:
        marker = matches[-1]
        action = marker.group(1).lower()
        try:
            wait = float(marker.group(2) or 0)
        except (TypeError, ValueError):
            wait = 0.0
        if action in ("reply", "ignore"):
            if not (0 < wait < 3600):
                wait = default_wait
        elif action == "wait":
            if not (0 < wait < 3600):
                wait = random_wait
        reaction = ""
        if action == "ignore":
            tag = (marker.group(3) or "").strip()
            if tag:
                normalized = "OK" if tag.lower() == "ok" else tag
                if normalized in IGNORE_EMOJI_MAP:
                    reaction = normalized
        return action, wait, reaction
    return "wait", random_wait, ""


def format_thought_trajectory(thoughts, max_entries=3):
    """多轮心路 → 注入文本：保留最近若干条不同的，用 → 串起来。"""
    usable = [t.strip() for t in thoughts if t and t.strip()]
    deduped = []
    for item in usable:
        if not deduped or deduped[-1] != item:
            deduped.append(item)
    recent = deduped[-max(1, max_entries):]
    if len(recent) == 1:
        return recent[0]
    return "\n".join(t if i == 0 else "→ %s" % t for i, t in enumerate(recent))


def claim_orphans(pending, now=None, grace=ORPHAN_GRACE_SECONDS,
                  max_age=ORPHAN_MAX_AGE_SECONDS):
    """整理 pending 窗口表：返回 (可收编的孤儿列表, 过期丢弃的键列表)。

    pending: {key: MergeWindow}。宽限期内、且没被 rescued 的旧窗口内容可以
    被新窗口 take_messages() 收编；超过 max_age 的直接丢弃。
    """
    now = time.monotonic() if now is None else now
    orphans, dropped = [], []
    for key, window in list(pending.items()):
        age = now - window.started_at
        if age > max_age:
            dropped.append(key)
        elif age > grace and not window.rescued and window.unseen:
            orphans.append(key)
    return orphans, dropped