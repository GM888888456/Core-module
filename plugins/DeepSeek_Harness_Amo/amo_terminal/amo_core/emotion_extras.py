# -*- coding: utf-8 -*-
"""情绪动力学增强包（抄自 astrbot_plugin_emotions，适配 Amo 架构）。

来源与取舍
----------
astrbot_plugin_emotions/state.py 是一套「全局基调 + 对用户态度」的连续情绪模型。
Amo 已有 MentalState（八离散情绪 + 九维连续量 + 迟滞迁移 + 惰性衰减），
所以这里**不搬它的状态仓库**，只搬它有四样我们没有的机制，全部做成纯函数
或小型可序列化对象，由调用方决定挂在哪：

1. **负向偏差**（NEG_PUSH / NEG_SLOW）：坏事的推力放大 1.6 倍、低于基线时
   衰减慢 1.5 倍——「记仇比记好久」。MentalState 的 _half_life_toward 是
   对称的（向上向下同一个半衰期），这里补上不对称版本 ``decay_toward``。
2. **尖峰**（SPIKE）：重大事件一次推很大、绕过惯性上限。对应我们的
   ``shaped_push``：负向放大 + spike 时放宽 STEP 上限。MentalState.apply
   的 weight 已夹在 0~2.5，本函数的 delta 上限是另一道保险。
3. **余温**（residuals）：一次大变化之后，接下来几轮还在想，按「轮数」
   消化而不是按时间窗口。inner_state_compiler 的 CHANGE_WINDOW 是 15 分钟
   时间窗，余温是「3~4 轮对话里反复想起」，两者互补不重复。
4. **意愿 → 说话长短**（willingness/behavior）：把情绪折算成「这次想不想
   说话」，直接给出 quiet/short/normal/open 四档措辞指导。motivation_client
   管「想做什么事」，这里管「这次回话回多长」，不冲突。
5. **态度矩阵**（attitude）：心情 × 关系远近交叉出「像人」的关键分支——
   心情低 + 关系近 → 闷着但想找人陪；心情低 + 关系远 → 低气压不爱搭理。
   inner_state_compiler 的四个 clause 各自独立，没有这层交叉。
6. **后悔**（RegretTracker）：耐心磨到底之后，过一会儿自己心里过意不去、
   补一点心情。小状态机，可序列化。

刻度约定（以我们为基准）
------------------------
* ``mood`` 用 -1~1（源插件刻度）。我们的九维 pleasure 是 0~1，用
  ``mood_from_pleasure()`` 换算，别让调用方自己猜。
* ``warmth/bond/patience/energy`` 用 0~1（bond/warmth 允许 -1~1 的只有
  warmth，照源插件 LIMITS）。
* 所有对象都提供 ``to_dict()/from_dict()``，方便塞进 amo_db kv 或自存文件，
  不绑定任何存储实现。

接线点（wiring 最小化，本模块不 import 任何现有模块）
----------------------------------------------------
* ``render_state_lines()`` 的输出可追加到 human_state.mental_text /
  [INNER_STATE] 块之后（回复编队改 reply.py/context.py 时顺手接）。
* ``RegretTracker.maintain()`` 可与 MentalState.tick() 同频调用。
* ``Residuals.note()`` 在 MentalState.apply() 之后、|delta| 够大时记一笔。
"""
from __future__ import annotations

import random
import time

# ---------------------------------------------------------------------------
# 常量（照抄源插件，量级已验证）
# ---------------------------------------------------------------------------

GLOBAL_BASE = {"mood": 0.10, "energy": 0.70, "patience": 0.70, "cling": 0.30}
USER_BASE = {"warmth": 0.0, "patience": 0.70, "bond": 0.0}

#: 关系分层阈值（源插件：bond 到这两档才能说日常私事/心事）。
BOND_FRIEND = 0.30
BOND_SPECIAL = 0.55

#: 各维半衰期（小时）。负向衰减再乘 NEG_SLOW。
HALF_LIFE = {"mood": 6.0, "energy": 12.0, "patience": 1.0, "cling": 4.0,
             "warmth": 168.0, "bond": 1440.0}

LIMITS = {
    "mood": (-1.0, 1.0),
    "energy": (0.0, 1.0),
    "patience": (0.0, 1.0),
    "cling": (0.0, 1.0),
    "warmth": (-1.0, 1.0),
    "bond": (0.0, 1.0),
}

#: 单次事件各维上限（spike 时乘 SPIKE_PUSH 放宽）。
STEP = {"mood": 0.15, "energy": 0.10, "patience": 0.20, "cling": 0.15,
        "warmth": 0.08, "bond": 0.05}

NEG_PUSH = 1.6      # 负向推力放大：坏事推得动
NEG_SLOW = 1.5      # 负向衰减变慢：低于基线忘得慢
SPIKE_PUSH = 2.7    # 尖峰倍率：重大事件绕过惯性上限

#: 余温默认参数（源插件：|delta|≥0.10 才记，按轮消化，6 小时过期，最多 6 条）。
RESIDUAL_MIN_DELTA = 0.10
RESIDUAL_TTL = 6 * 3600
RESIDUAL_MAX = 6

#: 余温叙述文案（源插件 main.py RESIDUAL_TEXT，按维度 × 方向）。
RESIDUAL_TEXT = {
    "mood": {True: "心情好了一点", False: "心情被拉低了一点"},
    "patience": {True: "耐心回来了", False: "耐心被磨掉了一点"},
    "warmth": {True: "对这个人更亲近了一点", False: "对这个人有点疏远"},
    "cling": {True: "有点想他", False: "没那么黏了"},
    "energy": {True: "精神好了点", False: "有点累了"},
}

#: 意愿四档的说话指导（源插件 BEHAVIOR，直接进提示词）。
BEHAVIOR = {
    "quiet": "这次可以只回一两个字，或者说完一句就停，别主动扩写",
    "short": "话比平时短，但语气不用冷，别催对方走",
    "normal": "正常回应，语气自然，可以软一点",
    "open": "可以多说一点，语气轻快些，也可以主动问一句",
}

PHRASES = {
    "high": ["今天心情不错", "心情挺好，有点想说话", "今天看什么都顺眼"],
    "mid": ["心情一般", "没什么特别的", "还行吧"],
    "low": ["有点闷", "提不起劲", "心里堵着点什么", "不太想说话"],
    "verylow": ["很低落", "什么都提不起劲", "闷得慌"],
}


def mood_from_pleasure(pleasure, arousal=0.0):
    """我们的九维 pleasure(0~1) → 源插件 mood(-1~1)。arousal 只做轻微调制。"""
    try:
        p = float(pleasure)
    except (TypeError, ValueError):
        p = 0.5
    p = max(0.0, min(1.0, p))
    return max(-1.0, min(1.0, (p - 0.5) * 2.0))


# ---------------------------------------------------------------------------
# 纯函数：推力塑形 / 不对称衰减 / 意愿 / 态度矩阵
# ---------------------------------------------------------------------------

def clamp_dim(dim, value):
    low, high = LIMITS.get(dim, (0.0, 1.0))
    try:
        value = float(value)
    except (TypeError, ValueError):
        return low
    if value != value or value in (float("inf"), float("-inf")):
        return low
    return max(low, min(high, value))


def shaped_push(dim, delta, spike=False):
    """一次事件对某维的实际推力：负向放大、尖峰放宽上限、再夹到 LIMITS 内。

    返回 (实际 delta, 是否被上限夹过)。delta 已经是「想推多少」，不是增量结果。
    """
    try:
        delta = float(delta)
    except (TypeError, ValueError):
        return 0.0, False
    if delta < 0:
        delta *= NEG_PUSH
    cap = STEP.get(dim, 0.15) * (SPIKE_PUSH if spike else 1.0)
    capped = max(-cap, min(cap, delta))
    low, high = LIMITS.get(dim, (0.0, 1.0))
    capped = max(low, min(high, capped))
    return capped, abs(capped) < abs(delta) - 1e-9


def decay_toward(value, base, elapsed, half_life, negative_slow=NEG_SLOW):
    """不对称半衰期：低于基线（负向偏差区）时半衰期乘 negative_slow，忘得慢。

    MentalState._half_life_toward 是对称的；这里补上「记仇比记好久」。
    """
    try:
        value = float(value)
        base = float(base)
        elapsed = float(elapsed)
        half = float(half_life)
    except (TypeError, ValueError):
        return value
    if elapsed <= 0 or half <= 0:
        return value
    eff = half * (negative_slow if value < base else 1.0)
    factor = 0.5 ** (elapsed / (eff * 3600.0))
    return base + (value - base) * factor


def energy_base(hour):
    """按钟点的精力基线（源插件 _energy_base）：深夜低、上午高、午后回落。"""
    hour = int(hour) % 24
    if 0 <= hour < 6:
        return 0.30
    if 7 <= hour < 11:
        return 0.80
    if 14 <= hour < 17:
        return 0.60
    return 0.70


def willingness(mood, patience=0.7, warmth=0.0, energy=0.7):
    """情绪 → 「这次想不想说话」0~1。源插件权重：0.55 心情 + 0.25 耐心 + 0.20 好感。"""
    try:
        mood = (float(mood) + 1) / 2
        warmth = (float(warmth) + 1) / 2
        patience = float(patience)
        energy = float(energy)
    except (TypeError, ValueError):
        return 0.5
    value = 0.55 * mood + 0.25 * patience + 0.20 * warmth
    if energy < 0.30:
        value *= 0.8
    return max(0.0, min(1.0, value))


def behavior_key(willing):
    try:
        willing = float(willing)
    except (TypeError, ValueError):
        return "normal"
    if willing < 0.35:
        return "quiet"
    if willing < 0.52:
        return "short"
    if willing < 0.70:
        return "normal"
    return "open"


def attitude(mood, energy=0.7, patience=0.7, warmth=0.0, bond=0.0, name=""):
    """心情 × 关系远近 → 态度分支（tag/hint/extra）。

    「像人」的关键在交叉：同样是心情低，对亲近的人「闷着，想找人陪」，
    对不熟的人「低气压，不爱搭理」。MentalState 只给状态结论，这层交叉
    关系语义由这里补。mood 用 -1~1（或先过 mood_from_pleasure）。
    """
    try:
        mood = float(mood)
        energy = float(energy)
        patience = float(patience)
        warmth = float(warmth)
        bond = float(bond)
    except (TypeError, ValueError):
        mood, energy, patience, warmth, bond = 0.0, 0.7, 0.7, 0.0, 0.0
    close = warmth >= 0.12 or bond >= BOND_FRIEND
    far = warmth <= -0.05
    special = bond >= BOND_SPECIAL

    extra = []
    if mood <= -0.25:
        if close:
            tag, hint = "闷着，想找人陪", "心情低，但对这个人有依赖：会想说话、会找他，只是嘴上不承认"
        elif far:
            tag, hint = "低气压，不爱搭理", "心情低，对这个人也没好感：回得很短，能不接就不接"
        else:
            tag, hint = "闷，不太想说话", "心情低，对这个人只是认识：话少、回得敷衍，但不会翻脸"
    elif mood >= 0.35:
        if close:
            tag, hint = "心情好，话多", "心情好，又对这个人亲近：愿意多说、会主动找话、语气轻快"
        else:
            tag, hint = "心情不错", "心情好，但对这个人保持距离：礼貌、话不多、不主动"
    else:
        if close:
            tag, hint = "平常，偏亲近", "心情一般，对这个人熟悉：正常聊天，语气随意"
        else:
            tag, hint = "平常", "心情一般，对这个人没什么特别：正常回应，不多说"

    if energy < 0.30:
        extra.append("困")
        hint += "；很困，句子会更短更慢"
    if patience < 0.25:
        extra.append("没耐心")
        hint += "；耐心快没了，别被连着问同一件事"

    willing = willingness(mood, patience, warmth, energy)
    return {
        "tag": tag,
        "extra": extra,
        "hint": hint,
        "mood": round(mood, 3),
        "energy": round(energy, 3),
        "patience": round(patience, 3),
        "warmth": round(warmth, 3),
        "bond": round(bond, 3),
        "close": close,
        "special": special,
        "can_share_daily": bond >= BOND_FRIEND,
        "can_share_heart": bond >= BOND_SPECIAL,
        "name": name,
        "willing": round(willing, 3),
        "behavior": BEHAVIOR[behavior_key(willing)],
    }


def pick_phrase(mood, rng=None):
    """按心情档位随机挑一句状态短语（源插件 pick_phrase）。"""
    try:
        mood = float(mood)
    except (TypeError, ValueError):
        mood = 0.0
    if mood >= 0.5:
        band = "high"
    elif mood > -0.2:
        band = "mid"
    elif mood > -0.5:
        band = "low"
    else:
        band = "verylow"
    pool = PHRASES[band]
    return (rng or random).choice(pool)


def overall_label(mood):
    try:
        mood = float(mood)
    except (TypeError, ValueError):
        mood = 0.0
    if mood >= 0.5:
        return "心情很好"
    if mood >= 0.2:
        return "还不错"
    if mood > -0.2:
        return "平常"
    if mood > -0.5:
        return "有点闷"
    return "很低落"


# ---------------------------------------------------------------------------
# 余温：大事件之后几轮还在想（按轮消化，不按时间窗）
# ---------------------------------------------------------------------------

class Residuals:
    """余温账本：|delta| 够大的变化记一笔，接下来 3~4 轮每次注入时消化一条。

    与 inner_state_compiler 的 CHANGE_WINDOW（15 分钟时间窗）互补：
    时间窗管「刚发生」，余温管「还在想」。dict 可序列化，随 kv/文件走。
    """

    def __init__(self, data=None, min_delta=RESIDUAL_MIN_DELTA,
                 ttl=RESIDUAL_TTL, max_items=RESIDUAL_MAX):
        self.min_delta = float(min_delta)
        self.ttl = float(ttl)
        self.max_items = int(max_items)
        self.data = data if isinstance(data, dict) else {}
        items = self.data.get("items")
        self.items = list(items) if isinstance(items, list) else []

    # -- 序列化 ----------------------------------------------------------
    def to_dict(self):
        return {"items": self.items, "min_delta": self.min_delta,
                "ttl": self.ttl, "max_items": self.max_items}

    @classmethod
    def from_dict(cls, data):
        return cls(data)

    # -- 记账 -------------------------------------------------------------
    def note(self, dim, delta, reason="", qq="", now=None):
        """一次变化够大就记一笔余温。返回是否记下。"""
        now = float(now if now is not None else time.time())
        try:
            delta = float(delta)
        except (TypeError, ValueError):
            return False
        if abs(delta) < self.min_delta:
            return False
        self.items.append({
            "t": now,
            "dim": str(dim or ""),
            "delta": round(delta, 3),
            "left": 4 if abs(delta) >= 0.2 else 3,
            "reason": str(reason or "")[:80],
            "qq": str(qq or ""),
        })
        self.items = self.items[-self.max_items:]
        return True

    def consume(self, now=None):
        """每次注入前调用：返回还没消化的，并把每条的剩余轮数减一。"""
        now = float(now if now is not None else time.time())
        out, keep = [], []
        for item in self.items:
            try:
                left = int(item.get("left") or 0)
                born = float(item.get("t") or 0)
            except (TypeError, ValueError):
                continue
            if left > 0 and now - born < self.ttl:
                out.append(item)
                item["left"] = left - 1
                if item["left"] > 0:
                    keep.append(item)
        self.items = keep
        return out

    def render(self, items=None, max_items=2):
        """余温 → 一两句人话（同维度去重，源插件口径）。"""
        items = self.items if items is None else items
        lines, seen = [], set()
        for item in items:
            dim = str(item.get("dim") or "")
            if dim in seen:
                continue
            seen.add(dim)
            up = float(item.get("delta") or 0) > 0
            text = RESIDUAL_TEXT.get(dim, {True: "心里有点变化",
                                           False: "心里有点波动"})[up]
            lines.append(text)
            if len(lines) >= max_items:
                break
        if not lines:
            return ""
        return "你还在想刚才的事：" + "、".join(lines) + "，还没完全过去"


# ---------------------------------------------------------------------------
# 后悔：耐心磨到底之后，过一会儿自己过意不去
# ---------------------------------------------------------------------------

class RegretTracker:
    """延迟后悔：patience 跌破门槛时挂一个「稍后补心情」的定时炸弹。

    源插件口径：patience < 0.20 → 300 秒后 mood +0.07。调用方在
    MentalState.tick() 同频调 maintain()；到点返回 True 并把 mood 增量
    交给 apply_mood（一个可调用，签如 fn(delta)），由调用方写回状态。
    """

    def __init__(self, data=None, patience_floor=0.20, delay=300.0, delta=0.07):
        self.patience_floor = float(patience_floor)
        self.delay = float(delay)
        self.delta = float(delta)
        self.data = data if isinstance(data, dict) else {}
        pending = self.data.get("pending")
        self.pending = pending if isinstance(pending, dict) else None

    def to_dict(self):
        return {"pending": self.pending}

    @classmethod
    def from_dict(cls, data):
        return cls(data)

    def maintain(self, patience, now=None, apply_mood=None):
        """推进一次后悔状态机。到点执行了才返回 True。"""
        now = float(now if now is not None else time.time())
        try:
            patience = float(patience)
        except (TypeError, ValueError):
            patience = 1.0
        if self.pending:
            try:
                at = float(self.pending.get("at") or 0)
                amount = float(self.pending.get("delta") or self.delta)
            except (TypeError, ValueError):
                self.pending = None
                return False
            if now >= at:
                if callable(apply_mood):
                    try:
                        apply_mood(amount)
                    except Exception:
                        pass
                self.pending = None
                return True
            return False
        if patience < self.patience_floor:
            self.pending = {"at": now + self.delay, "delta": self.delta}
        return False


# ---------------------------------------------------------------------------
# 注入块渲染（源插件 inject_emotion 的文案，去掉 AstrBot 专属部分）
# ---------------------------------------------------------------------------

def render_state_lines(att, residuals=None, regretted=False,
                       special_hint=True):
    """态度 + 余温 + 后悔 → 提示词行（list[str]）。

    结尾照源插件口径：只影响语气，不说出口、不解释。调用方把这些行
    并进 [INNER_STATE] 块或临时内容块都行。
    """
    att = att or {}
    lines = ["【此刻的状态】"]
    phrase = att.get("phrase") or pick_phrase(att.get("mood", 0.0))
    lines.append("整体：" + phrase)
    tag = att.get("tag") or "平常"
    hint = att.get("hint") or "心情一般，正常回应"
    who = "这个人" if att.get("name") else "对方"
    lines.append("对%s：%s —— %s" % (who, tag, hint))
    if att.get("extra"):
        lines.append("另外：" + "、".join(att["extra"]))
    if special_hint and att.get("special"):
        lines.append("他是不一样的：你对他比对别人松，但这件事你不会说出口")
        lines.append("有些心事只跟他说，说的时候也是半遮半掩")
        lines.append("对他不用收着，语气可以软一点，也不用急着结束话题")
    elif att.get("can_share_daily"):
        lines.append("跟他说点日常私事是可以的，但不会主动摊开")
    behavior = att.get("behavior") or BEHAVIOR["normal"]
    lines.append("这次说话：" + behavior)
    if residuals:
        text = residuals if isinstance(residuals, str) else residuals.render()
        if text:
            lines.append(text)
    if regretted:
        lines.append("刚才那下有点冲，心里有点过意不去")
    lines.append("不要说出这些，也别解释自己的情绪，用语气、话的长短和态度表现。")
    return lines


__all__ = [
    "GLOBAL_BASE", "USER_BASE", "BOND_FRIEND", "BOND_SPECIAL", "HALF_LIFE",
    "LIMITS", "STEP", "NEG_PUSH", "NEG_SLOW", "SPIKE_PUSH", "RESIDUAL_TEXT",
    "BEHAVIOR", "PHRASES", "mood_from_pleasure", "clamp_dim", "shaped_push",
    "decay_toward", "energy_base", "willingness", "behavior_key", "attitude",
    "pick_phrase", "overall_label", "Residuals", "RegretTracker",
    "render_state_lines",
]