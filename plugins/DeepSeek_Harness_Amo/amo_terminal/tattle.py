# -*- coding: utf-8 -*-
"""告状 / 背后说话（挖矿自 astrbot_plugin_tattle，2026-12-06）。

tattle 的核心是「LLM 工具向配置好的 receiver 私聊发小话 + 违规累计自动封禁」。
本模块抄它的判定逻辑，纯内存、不 import astrbot，发送由调用方接：

  · ViolationTracker：时间窗内违规计数 → 到上限自动封禁（封禁时长可配），
    封禁到期自动解除；receiver 列表解析（支持逗号分隔字符串）。
  · notice_slot：封禁提示冷却槽——被封用户每条消息都撞闸门时，
    冷却内只回一次提示，其余静默拦截（防刷屏的关键一条）。
  · addressing_bot：「这条消息是不是冲 Bot 来的」判定（@Bot / @全体 /
    引用 / 唤醒词 / 指令 / 私聊）；不是冲 Bot 来的照样拦但不出声。
  · render_complaint / render_ban：小话与封禁提示的模板渲染
    （SafeDict：缺键不炸，模型乱填也不崩）。

接入点：main.py 注册 llm_tool 时调用 tracker.complain()；
事件闸门调用 gate_decision() 决定「静默拦 / 回提示 / 放行」。
"""

from __future__ import annotations

import time

SECONDS_PER_HOUR = 3600.0

# ---------------------------------------------------------------- 默认参数
DEFAULT_BAN_WINDOW_HOURS = 24.0
DEFAULT_BAN_MAX_VIOLATIONS = 3
DEFAULT_BAN_DURATION_HOURS = 1.0
DEFAULT_NOTICE_COOLDOWN_MINUTES = 10.0

#: 唤醒词/指令前缀（判定「是不是冲 Bot 来的」用，调用方可覆盖）。
DEFAULT_WAKE_PREFIXES = ("/", "！", "!")


class _SafeDict(dict):
    """模板渲染用：缺键渲染成空串而不是 KeyError。"""

    def __missing__(self, key):  # pragma: no cover - dict 子类约定
        return ""


# ---------------------------------------------------------------- 违规 → 封禁
class ViolationTracker:
    """时间窗违规计数 + 自动封禁。全内存；重启最多漏判一次，可接受。"""

    def __init__(self, window_hours=DEFAULT_BAN_WINDOW_HOURS,
                 max_violations=DEFAULT_BAN_MAX_VIOLATIONS,
                 duration_hours=DEFAULT_BAN_DURATION_HOURS,
                 notice_cooldown_minutes=DEFAULT_NOTICE_COOLDOWN_MINUTES,
                 now=None):
        self.window_hours = float(window_hours)
        self.max_violations = int(max_violations)
        self.duration_hours = float(duration_hours)
        self.notice_cooldown = float(notice_cooldown_minutes) * 60.0
        self._now = now or time.time
        self._violations = {}   # key -> [ts]
        self._bans = {}         # key -> 解禁 ts
        self._notice_at = {}    # key -> 上次提示 ts

    # ---- 时间 ----
    def _t(self):
        return self._now()

    # ---- 违规记账 ----
    def record(self, key):
        """记一次违规；到上限返回封禁时长（小时），否则返回 None。"""
        if self.window_hours <= 0 or self.max_violations < 1 or self.duration_hours <= 0:
            return None
        now = self._t()
        if self.ban_remaining(key) is not None:
            return None  # 已在封禁中，不重复计
        stamps = [s for s in self._violations.get(key, [])
                  if now - s < self.window_hours * SECONDS_PER_HOUR]
        stamps.append(now)
        if len(stamps) >= self.max_violations:
            self._violations.pop(key, None)
            self._bans[key] = now + self.duration_hours * SECONDS_PER_HOUR
            self._notice_at.pop(key, None)  # 解封槽位随封禁重置
            return self.duration_hours
        self._violations[key] = stamps
        return None

    # ---- 封禁查询 ----
    def ban_remaining(self, key):
        """封禁剩余小时数；未封或已到期返回 None（到期自动清）。"""
        until = self._bans.get(key)
        if until is None:
            return None
        now = self._t()
        if until <= now:
            self._bans.pop(key, None)
            self._notice_at.pop(key, None)
            return None
        return (until - now) / SECONDS_PER_HOUR

    def is_banned(self, key):
        return self.ban_remaining(key) is not None

    def lift(self, key):
        """人工解封；返回是否真的解了。"""
        existed = key in self._bans
        self._bans.pop(key, None)
        self._notice_at.pop(key, None)
        self._violations.pop(key, None)
        return existed

    def list_bans(self):
        """当前有效封禁 [(key, 剩余小时)]。"""
        out = []
        for key in list(self._bans):
            remaining = self.ban_remaining(key)
            if remaining is not None:
                out.append((key, remaining))
        return sorted(out, key=lambda item: -item[1])

    # ---- 提示冷却槽 ----
    def claim_notice(self, key):
        """占这条用户的提示槽；冷却内再撞闸门返回 False（静默）。"""
        if self.notice_cooldown > 0:
            last = self._notice_at.get(key)
            if last is not None and self._t() - last < self.notice_cooldown:
                return False
        self._notice_at[key] = self._t()
        return True

    # ---- 小话 ----
    def complain(self, key, sender_at_fault=False):
        """complain_to_receivers 的记账半边：只有 sender_at_fault 才算违规。

        返回 (封禁时长小时 or None, 是否 stop_event)。
        对方处于危险中/替人报错/求助时绝不因「告状本身」被封。
        """
        if str(sender_at_fault).lower() != "true" and sender_at_fault is not True:
            return None, False
        duration = self.record(key)
        if duration is None:
            return None, False
        return duration, True


# ---------------------------------------------------------------- 闸门判定
def addressing_bot(event, wake_prefixes=DEFAULT_WAKE_PREFIXES):
    """这条消息是不是冲 Bot 来的。

    用 event 上的现成属性（鸭子类型，方便假对象单测）：
      is_at / is_at_all / quote 含 Bot / message_str 以唤醒词或指令前缀开头 /
      私聊（group_id 为空）。
    注意：**不能**用 is_wake——它在任何 handler 过滤器通过时都会翻真，
    普通群聊也会被判成「冲 Bot 来的」（tattle 上游踩过这个坑）。
    """
    try:
        if not getattr(event, "group_id", None):
            return True  # 私聊
    except AttributeError:
        return True
    text = str(getattr(event, "message_str", "") or "").strip()
    if text:
        for prefix in wake_prefixes:
            if text.startswith(prefix):
                return True
    if getattr(event, "is_at", False) or getattr(event, "is_at_all", False):
        return True
    quote = getattr(event, "quote", None)
    if quote is not None and getattr(quote, "is_bot_quoted", False):
        return True
    return False


def gate_decision(ban_remaining_hours, addressing, claim_slot):
    """封禁闸门三选一：("notify", 提示) / ("silent", None) / ("pass", None)。"""
    if ban_remaining_hours is None:
        return "pass", None
    if not addressing:
        return "silent", None  # 没冲 Bot 来的：拦但不吭声
    if claim_slot:
        return "notify", ban_remaining_hours
    return "silent", None      # 冷却内：拦，提示攒着


# ---------------------------------------------------------------- 模板渲染
def parse_receivers(raw):
    """receiver 名单：list 或逗号/分号/换行分隔字符串 → [uid]，去重保序。"""
    if not raw:
        return []
    if isinstance(raw, str):
        parts = [p for p in raw.replace(";", "\n").replace(",", "\n").split("\n")]
    else:
        parts = list(raw)
    out = []
    for item in parts:
        uid = str(item or "").strip()
        if uid and uid not in out:
            out.append(uid)
    return out


def render_complaint(content, accused="未说明", reason="未说明", evidence=""):
    """小话正文模板：谁、因为什么、原委、（可选）证据。

    对象/原因两行始终渲染（上游模板口径：缺省补「未说明」，方便 receiver
    一眼看出模型没填全）。
    """
    values = _SafeDict(content=content.strip(),
                       accused=accused.strip() or "未说明",
                       reason=reason.strip() or "未说明",
                       evidence=evidence)
    body = "她托我跟你说件事：{content}".format(**values)
    body += "\n对象：{accused}".format(**values)
    body += "\n原因：{reason}".format(**values)
    if values["evidence"]:
        body += "\n---\n{evidence}".format(**values)
    return body


def render_ban(remaining_hours):
    """封禁提示：说清还剩多久，不吓唬人。"""
    if remaining_hours >= 1:
        span = "%d 小时" % round(remaining_hours)
    else:
        span = "%d 分钟" % max(1, round(remaining_hours * 60))
    return "你最近几次都有点越界，先安静 %s 再来找我玩。" % span


def format_hours(hours):
    """日志用的时长格式化（8.0 → '8小时'；0.5 → '30分钟'）。"""
    if hours >= 1:
        value = hours if abs(hours - round(hours)) > 1e-9 else int(round(hours))
        return "%s小时" % value
    return "%d分钟" % max(1, round(hours * 60))