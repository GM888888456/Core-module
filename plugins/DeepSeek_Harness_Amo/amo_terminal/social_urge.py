# -*- coding: utf-8 -*-
"""自主社交念头模型 + 冲动层（挖矿自 astrbot_plugin_autonomous_social，2026-12-06）。

现有 proactive.py 是「间隔 + 种类」制：到点选个 kind 发。缺的是「想不想」这个量——
骰子对所有人一视同仁，也不管半小时前才聊完、对方上一条压根没回。本模块抄
desire.py 的**可积累念头**模型与 impulse.py 的**冲动层**，纯计算、不碰磁盘：

    念头增速 = 在意程度 × 现在合不合适（作息） × 我自己此刻的状态（情绪/精力）

  · interest_level()：好感 + 聊过的量 + 对方接不接话 合成在意度（0.05~1.0），
    被连续冷落往下掉（惩罚封顶，防「认识两年被晾几次钉死在最慢档」）；
  · settle()：惰性积分——只在被读到时按经过时间补算；刚聊过清零；
    停机超过 MAX_CATCHUP_HOURS 只挪基准不补算（防升级后全体老用户同时 ready）；
  · after_send/after_reply/after_ignored/after_skip/forgive_late：事件记账。
    关键口径：after_skip 部分保留念头（「想过但算了」不该作废积累，模型的 NO
    才可信）；after_ignored 才抬门槛（被晾才是真代价）；
  · new_fire_gate()/effective_gate()：每次说完重抽门槛（真人有时想说就说有时拖
    两天），被冷落逐次抬高、封顶防自锁；
  · rhythm_factor()：按对方作息画像挑时段攒（凌晨攒得极慢），样本不足保持中性；
  · momentum_factor()：刚聊开有惯性，攒得快（最多 ×1.45）；
  · ImpulseLayer：没新鲜事也可以因为「想」而开口，但限量（每天 1~2 次、
    跨天归零、冷却按分钟、bot 级共享配额；失败不退还配额）。

接入点：主动消息 tick 里对候选 uid 跑 settle()，urge >= effective_gate()
才进「该不该说」判定；发送/被回/被晾分别调 after_* 记账。
"""

from __future__ import annotations

import math
import random
import time

# ---------------------------------------------------------------- 门槛常量
FIRE_THRESHOLD = 2.10       # 念头攒到多少才算「真想说」
FIRE_GATE_SPAN = 0.65       # 每次说完重抽门槛的抖动幅度
FIRE_GATE_MAX = FIRE_THRESHOLD + FIRE_GATE_SPAN
URGE_CEILING = 4.0          # 念头绝对上限（天花板须高于门槛上限，防死锁）
SKIP_KEEP_RATIO = 0.85      # 「想过但算了」保留的念头比例
SENT_URGE = 0.0             # 发送成功后念头清零

BASE_RATE = 0.25            # 在意度对增速的映射：rate=(BASE+INTEREST*interest)/refill
INTEREST_RATE = 1.10
MAX_CATCHUP_HOURS = 6.0     # 补算上限：超过视为「插件不在场」，只挪基准

# 作息画像
MIN_RHYTHM_SAMPLES = 12     # 至少 12 条消息才信作息画像（4 条会画出假铁律）
RHYTHM_ON = 1.45            # 命中活跃时段
RHYTHM_NEAR = 0.95          # 相邻时段
RHYTHM_OFF = 0.48           # 不活跃时段
RHYTHM_UNKNOWN = 1.10       # 画像样本不足时的中性系数
RHYTHM_SMOOTH = (0.25, 0.5, 0.25)  # 直方图平滑：九点常在线意味着八点十点也醒着

# 冷落克制（体现在门槛上，不压天花板——方向反了会更容易发）
STREAK_GATE_STEP = 0.05
STREAK_GATE_MAX_STREAK = 2
STREAK_INTEREST_PENALTY_CAP = 8   # interest 里冷落惩罚封顶格数
STREAK_DECAY_DAYS = 3.0           # 晾这么久退一格冷落计数（「算了再找一次看看」）

FAMILIARITY_SATURATION = 200      # 熟络度满格所需消息条数（log 刻度）

MOMENTUM_WINDOW_HOURS = 14.0      # 势头窗口：刚聊开攒得快
MOMENTUM_MAX = 1.45


# ---------------------------------------------------------------- 容错读取
def clamp(x, lo, hi):
    """nan/inf/非数一律退回下界：评分非有限值不是「很大」而是「没意义」。"""
    try:
        value = float(x)
    except (TypeError, ValueError):
        return lo
    if not math.isfinite(value):
        return lo
    return lo if value < lo else hi if value > hi else value


def _num(value):
    """能读成有限浮点就读，否则 None（nan/inf 视为读不出来）。"""
    if value is None or value == "":
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _float(value, default=0.0):
    out = _num(value)
    return default if out is None else out


def _int(value, default=0):
    out = _num(value)
    if out is None:
        return default
    try:
        return int(out)
    except (OverflowError, ValueError):
        return default


_TRUE_STRINGS = {"1", "true", "yes", "y", "on", "是", "开"}
_FALSE_STRINGS = {"0", "false", "no", "n", "off", "否", "关"}


def truthy(value, default=False):
    """把任意值解析成 bool；认不出来（含 list/dict）退回 default。

    Core 契约里布尔字段常是字符串（"false"），真值判断会把它判成 True。
    """
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        text = value.strip().lower()
        if text in _TRUE_STRINGS:
            return True
        if text in _FALSE_STRINGS:
            return False
    return default


# ---------------------------------------------------------------- 在意程度
def familiarity(messages):
    """聊过多少条 → 0~1 熟络度（log 刻度，200 条满格）。"""
    try:
        msgs = max(0, int(messages))
    except (TypeError, ValueError):
        msgs = 0
    return clamp(math.log1p(msgs) / math.log1p(FAMILIARITY_SATURATION), 0.0, 1.0)


def interest_level(user, affection=None, *, weigh_reply_rate=True):
    """这个人在我心里有多重要（0.05~1.0）。

    好感、聊过的量、对方接不接话合成基线；被连续冷落往下掉。
    返回瞬时值，调用方用 smooth_interest() 写回，避免每轮跳。
    """
    a = 0.5 if affection is None else clamp(_float(affection, 50.0) / 100.0, 0.0, 1.0)
    msgs = _int(user.get("message_count", 0), 0)
    familiar = familiarity(msgs)

    if weigh_reply_rate:
        # 回复率做拉普拉斯收缩：只发过一次没被回，不能就把 TA 当不想理人
        sent = max(0, _int(user.get("proactive_sent", 0), 0))
        replied = max(0, _int(user.get("proactive_replied", 0), 0))
        rate = (replied + 1.0) / (sent + 2.0)
        streak = max(0, _int(user.get("no_reply_streak", 0), 0))
    else:
        rate = 0.5
        streak = 0

    penalty = 0.03 * min(streak, STREAK_INTEREST_PENALTY_CAP)
    raw = 0.12 + 0.34 * a + 0.30 * familiar + 0.24 * rate - penalty
    return clamp(raw, 0.05, 1.0)


def smooth_interest(user, target, now=None, alpha=0.06):
    """把新在意度平滑进旧值（在意度是慢变量，alpha 很低）。"""
    prev = _num(user.get("interest"))
    if prev is None:
        value = clamp(target, 0.05, 1.0)
    else:
        value = clamp(prev * (1 - alpha) + target * alpha, 0.05, 1.0)
    user["interest"] = round(value, 4)
    if now is not None:
        user["interest_at"] = now
    return value


# ---------------------------------------------------------------- 作息与势头
def hour_weight(user, hour):
    """对方在这一小时的历史活跃权重（0 = 从没见过 TA 这个点说话）。"""
    hours = user.get("active_hours")
    if not isinstance(hours, list) or len(hours) != 24:
        return 0.0
    return _float(hours[hour % 24], 0.0)


def smoothed_weight(user, hour):
    """该小时及左右各一小时的加权活跃度。"""
    prev_w, this_w, next_w = RHYTHM_SMOOTH
    return (prev_w * hour_weight(user, hour - 1)
            + this_w * hour_weight(user, hour)
            + next_w * hour_weight(user, hour + 1))


def rhythm_factor(user, hour):
    """按对方作息判断现在合不合适；样本不足保持中性，不误伤新认识的人。"""
    samples = _int(user.get("rhythm_samples", 0), 0)
    if samples < MIN_RHYTHM_SAMPLES:
        return RHYTHM_UNKNOWN
    peak = max((smoothed_weight(user, h) for h in range(24)), default=0.0)
    if peak <= 0:
        return RHYTHM_UNKNOWN
    mine = smoothed_weight(user, hour)
    if mine >= peak * 0.6:
        return RHYTHM_ON
    if mine >= peak * 0.2:
        return RHYTHM_NEAR
    return RHYTHM_OFF


def decay_streak(user, now):
    """被冷落封顶后晾很久：把冷落计数往回退一格/几格。

    锚点取「最后一次被判定没人理」（last_ignored_at），不是 last_sent——
    只要还在发，last_sent 永远刷新，衰减永远等不到。
    """
    streak = _int(user.get("no_reply_streak", 0), 0)
    if streak <= 0:
        return
    anchor = _float(user.get("last_ignored_at", 0), 0.0)
    if anchor <= 0:
        anchor = _float(user.get("last_sent", 0), 0.0)
    if anchor <= 0:
        anchor = _float(user.get("last_seen", 0), 0.0)
    if anchor <= 0:
        return
    window = STREAK_DECAY_DAYS * 86400.0
    if window <= 0:
        return
    steps = _int((now - anchor) // window, 0)
    if steps <= 0:
        return
    # 推进锚点：否则 steps 恒为 1，「每 3 天退一格」变成「每个心跳退一格」
    user["last_ignored_at"] = anchor + steps * window
    user["no_reply_streak"] = max(0, streak - steps)


def momentum_factor(user, now):
    """最近聊得密 → 攒得快（最多 ×1.45）；隔很久 → 回到 1.0。"""
    last_spoken = _num(user.get("last_spoken", 0.0))
    if last_spoken is None or last_spoken <= 0:
        return 1.0
    hours = (now - last_spoken) / 3600.0
    if not math.isfinite(hours) or hours < 0 or hours > MOMENTUM_WINDOW_HOURS:
        return 1.0
    ratio = 1.0 - (hours / MOMENTUM_WINDOW_HOURS)
    return 1.0 + (MOMENTUM_MAX - 1.0) * ratio


# ---------------------------------------------------------------- 结算与记账
def settle(user, now, *, refill_hours, recent_talk_seconds,
           mood_factor=1.0, rhythm=None, quiet=False, live_cue=False):
    """把 urge 惰性积分到现在，返回结算后的念头值。

    refill_hours 只是速率的分母（不是「几小时攒满」）。
    刚聊过清零；停机太久只挪基准不补算；quiet 时段增速 ×0.12；
    live_cue（有到点的由头）额外推一把——「想起来了」不是慢慢攒出来的。
    """
    urge = _float(user.get("urge", 0.0) or 0.0, 0.0)
    since = _float(user.get("urge_at", 0.0), 0.0)
    if since <= 0:
        # 播种只记「从这一刻开始攒」，不补算过去（防升级后老用户一起 ready）
        user["urge_at"] = now
        since = now

    dt = now - since
    if dt < 0:
        user["urge_at"] = now  # 系统时间被改过：只挪基准
        return urge

    last_seen = _float(user.get("last_seen", 0), 0.0)
    if last_seen > 0 and now - last_seen < recent_talk_seconds:
        user["urge"] = 0.0     # 刚聊过：话才说完，不需要再「主动」一次
        user["urge_at"] = now
        return 0.0

    hours = dt / 3600.0
    if hours > MAX_CATCHUP_HOURS:
        user["urge_at"] = now  # 插件不在场的时间不补算
        return urge
    if hours > 0:
        interest = clamp(_float(user.get("interest", 0.35) or 0.35, 0.35), 0.0, 1.0)
        scale = clamp(_float(user.get("urge_scale", 1.0), 1.0), 0.1, 2.0)
        rate = (BASE_RATE + INTEREST_RATE * interest) / max(refill_hours, 0.5) * scale
        rhythm_value = 1.0 if rhythm is None else _num(rhythm)
        if rhythm_value is None:
            rhythm_value = 1.0
        factor = rhythm_value * clamp(_float(mood_factor, 1.0), 0.0, 1.5)
        factor *= momentum_factor(user, now)
        if quiet:
            factor *= 0.12
        urge += hours * rate * factor
        if live_cue:
            urge += 0.55

    urge = clamp(urge, 0.0, URGE_CEILING)
    user["urge"] = round(urge, 4)
    user["urge_at"] = now
    # 门槛归位：只该落在 new_fire_gate() 的抽取区间里（老数据棘轮痕迹夹回）
    gate_now = _float(user.get("fire_gate", FIRE_THRESHOLD), FIRE_THRESHOLD)
    gate_fixed = clamp(gate_now, FIRE_THRESHOLD, FIRE_GATE_MAX)
    if gate_fixed != gate_now:
        user["fire_gate"] = round(gate_fixed, 4)
    return urge


def new_fire_gate():
    """抽下一次门槛：真人有时想到就说，有时拖两天，固定门槛会像闹钟。"""
    return round(FIRE_THRESHOLD + random.uniform(0.0, FIRE_GATE_SPAN), 3)


def effective_gate(user, cap):
    """这一轮真正生效的门槛：随机基准 + 冷落抬升，最后压进念头天花板防自锁。"""
    gate = _float(user.get("fire_gate") or FIRE_THRESHOLD, FIRE_THRESHOLD)
    gate = max(gate, FIRE_THRESHOLD)
    streak = max(0, _int(user.get("no_reply_streak", 0), 0))
    gate += STREAK_GATE_STEP * min(streak, STREAK_GATE_MAX_STREAK)
    return min(gate, cap)


def after_send(user, now, *, expect_reply=True):
    """发出去：念头落地，重抽下次门槛。

    expect_reply=False 用于早安/晚安/收场这类不指望回的话：不点「等回话」
    计时器，否则「从来没回过早安」被算成被冷落。
    """
    user["urge"] = SENT_URGE
    user["urge_at"] = now
    user["fire_gate"] = new_fire_gate()
    if expect_reply:
        user["pending_since"] = now
        user["pending_result"] = "waiting"


def after_reply(user, now):
    """对方接了话：念头被满足，冷落计数归零。"""
    user["no_reply_streak"] = 0
    user["urge"] = SENT_URGE
    user["urge_at"] = now
    user["pending_since"] = 0.0
    user["pending_result"] = "replied"
    user["last_replied_at"] = now


def after_ignored(user, now):
    """过了窗口没回：有点扫兴，下次得攒更久；interest 轻踩一脚（地板 0.12）。"""
    user["no_reply_streak"] = max(0, _int(user.get("no_reply_streak", 0), 0)) + 1
    user["urge"] = 0.0
    user["urge_at"] = now
    user["pending_since"] = 0.0
    user["pending_result"] = "ignored"
    user["last_ignored_at"] = now
    interest = _float(user.get("interest") or 0.35, 0.35)
    user["interest"] = round(clamp(interest - 0.03, 0.12, 1.0), 4)


def forgive_late(user, now):
    """过了窗口才回的那句也算「TA 回我了」：把人叫回来，不进回复率分母。"""
    user["no_reply_streak"] = 0
    user["pending_since"] = 0.0
    user["pending_result"] = "replied"
    user["last_replied_at"] = now


def after_skip(user, now):
    """想过，但决定不说：部分保留念头（NO 要可信），不抬门槛（不记对方头上）。"""
    urge = _float(user.get("urge") or 0.0, 0.0)
    user["urge"] = round(max(0.0, urge * SKIP_KEEP_RATIO), 4)
    user["urge_at"] = now
    user["last_skip_at"] = now


def mood_multiplier(energy=None, social_energy=None, *,
                    energy_threshold=15.0, social_threshold=20.0,
                    body=None):
    """我自己此刻有多想说句话（0.05~1.65）。

    累了不想说话的时候，人不会到处找人聊天——让念头攒得慢，
    而不是攒满了再被随机数否掉。
    """
    factor = 1.0
    if energy is not None:
        e = clamp(_float(energy), 0.0, 100.0)
        if e < energy_threshold:
            factor *= 0.30
        elif e < 35:
            factor *= 0.65
        elif e > 75:
            factor *= 1.10
    if social_energy is not None:
        s = clamp(_float(social_energy), 0.0, 100.0)
        if s < social_threshold:
            factor *= 0.28
        elif s < 40:
            factor *= 0.70
        elif s > 75:
            factor *= 1.05
    if body:
        # 真值判断防字符串 "false"：Core 契约里 asleep 可能是 "false"
        if truthy(body.get("asleep")):
            factor *= 0.06
    return clamp(factor, 0.05, 1.65)


# ---------------------------------------------------------------- 冲动层
KIND_SUDDEN = "sudden_share"    # 忽然想说
KIND_MISS = "miss_you"          # 有点想 TA
KIND_BORED = "boredom"          # 闲着闷
KIND_ATTENTION = "want_attention"  # 想被注意到

KIND_LABELS = {
    KIND_SUDDEN: "忽然想说",
    KIND_MISS: "有点想 TA",
    KIND_BORED: "闲着闷",
    KIND_ATTENTION: "想被注意到",
}

# 每类冲动的由头候选：写「她心里的那句话」，不是成品文案。
# 刻意避开被用户点名「很傻」的原文（有点想你了/在干嘛呢/闲着没事跟你说句话）。
IMPULSE_TEXTS = {
    KIND_SUDDEN: (
        "刚想到一件小事，忽然很想说给你听",
        "手上这件事刚告一段落，第一个想到的是你",
        "刚看到一样东西，觉得你会喜欢，先记着",
    ),
    KIND_MISS: (
        "有阵子没好好说话了，忽然有点想你",
        "今天安静下来的时候，想起你上次说的那句话",
        "翻到之前聊过的内容，有点想接着往下说",
    ),
    KIND_BORED: (
        "这会儿手上空下来了，有点闷，想找人说两句",
        "等一件事的空档，忽然觉得屋里太安静",
        "今天节奏慢下来，反而有点不知道该干什么",
    ),
    KIND_ATTENTION: (
        "想让你注意到我一下，哪怕就一句",
        "你最近好像很忙，我有点想问又怕打扰",
        "有点想被你惦记一下",
    ),
}

IMPULSE_DAILY_MAX = 2          # 每天上限（用不掉才是常态）
IMPULSE_COOLDOWN_MINUTES = 180  # 两次之间至少隔这么久（按她算，不按人）


class ImpulseLayer:
    """没新鲜事也可以因为「想」而开口，但限量。bot 级共享配额。"""

    def __init__(self, daily_max=IMPULSE_DAILY_MAX,
                 cooldown_minutes=IMPULSE_COOLDOWN_MINUTES, now=None):
        self.daily_max = int(daily_max)
        self.cooldown_seconds = float(cooldown_minutes) * 60.0
        self._now = now or time.time
        self._day_key = ""
        self._used = 0
        self._last_at = 0.0

    @staticmethod
    def day_key(now, tz_offset_minutes=None):
        """日界按**她的**时区算；不传偏移退回宿主本地时间。"""
        ts = now
        if tz_offset_minutes is not None:
            ts = now + float(tz_offset_minutes) * 60.0
        import datetime as _dt

        return _dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d")

    def _roll_day(self, now):
        key = self.day_key(now)
        if key != self._day_key:
            self._day_key = key
            self._used = 0

    def quota_left(self, now=None):
        now = self._now() if now is None else now
        self._roll_day(now)
        return max(0, self.daily_max - self._used)

    def cooldown_left(self, now=None):
        now = self._now() if now is None else now
        if self._last_at <= 0:
            return 0.0
        return max(0.0, self._last_at + self.cooldown_seconds - now)

    def can_pick(self, now=None):
        return self.quota_left(now) > 0 and self.cooldown_left(now) <= 0

    def pick(self, now=None, rng=None):
        """挑一个冲动由头；配额用尽或冷却中返回 None。

        失败不退还配额：一天 2 次是上限，不是「必须用掉 2 次」。
        """
        now = self._now() if now is None else now
        if not self.can_pick(now):
            return None
        kinds = list(IMPULSE_TEXTS)
        kind = (rng or random).choice(kinds)
        texts = IMPULSE_TEXTS[kind]
        text = (rng or random).choice(texts)
        self._used += 1
        self._last_at = now
        return {"kind": kind, "label": KIND_LABELS[kind], "text": text}

    def note_used(self, now=None):
        """外部已经发过一条冲动消息时记账（与 pick 二选一）。"""
        now = self._now() if now is None else now
        self._roll_day(now)
        self._used = min(self.daily_max, self._used + 1)
        self._last_at = now