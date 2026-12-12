# -*- coding: utf-8 -*-
"""内在状态 · 事件评价层（Appraisal）2026-12-04

一条链路：现实事件 → 评价向量 → 九维内在状态 → 行为倾向 → 说话。

为什么要有这一层
----------------
以前是「事件 → 七情六欲十几个数字 → 心相」，同一件事被两套坐标各算一遍，
而且「被忽视」和「被冷落」在数值上只差几个点，模型根本读不出差别。
现在事件只回答一个问题：**这件事在心理上意味着什么**，再由
``inner_state_transition`` 映射到九维。好处：

* 事件表只写心理含义，不用一边写一边调 0~1 的刻度；
* 新事件填一行评价，九维自然跟着动；
* 面板上永远是同一套坐标（愉悦/激活/安全/确定/自主/掌控/亲密/依恋/探索）。

七个评价维度（都不直接进提示词）
--------------------------------
valence         这件事对她来说是好的还是坏的（-1 ~ 1）
threat          威胁：被凶、被冷落、生病、被赶
uncertainty     不确定：不知道发生了什么、他语气怪、情况不明
goal_block      目标受阻：想做的事做不成、饿着、累着、被卡住
relationship    关系信号：亲密 / 疏远（-1 ~ 1）
control         被安排：他替她做决定、行程被改、被指挥
value_violation 价值被冒犯：被骂、被贬低、被当成工具

注意：这里的数值是「一次典型事件」的量级，weight（关系权重）由调用方乘。
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# 九维内在状态（和 mental_state 共用同一份定义）
# ---------------------------------------------------------------------------
INNER_DIMS = (
    "pleasure", "arousal", "security", "certainty", "autonomy",
    "agency", "affiliation", "attachment", "exploration",
)

INNER_CN = {
    "pleasure": "愉悦",
    "arousal": "激活",
    "security": "安全",
    "certainty": "确定",
    "autonomy": "自主",
    "agency": "掌控",
    "affiliation": "亲密",
    "attachment": "依恋",
    "exploration": "探索",
}

#: 安静时的落点（和 mental_state.INNER_INIT 一致）
INNER_REST = {
    "pleasure": 0.55,
    "arousal": 0.32,
    "security": 0.60,
    "certainty": 0.60,
    "autonomy": 0.58,
    "agency": 0.58,
    "affiliation": 0.58,
    "attachment": 0.55,
    "exploration": 0.50,
}

#: 七个评价维度（全 0 = 中性事件）
APPRAISAL_DIMS = (
    "valence", "threat", "uncertainty", "goal_block",
    "relationship", "control", "value_violation",
)


def _vector(valence=0.0, threat=0.0, uncertainty=0.0, goal_block=0.0,
            relationship=0.0, control=0.0, value_violation=0.0):
    return {
        "valence": float(valence),
        "threat": float(threat),
        "uncertainty": float(uncertainty),
        "goal_block": float(goal_block),
        "relationship": float(relationship),
        "control": float(control),
        "value_violation": float(value_violation),
    }


# ---------------------------------------------------------------------------
# 事件 → 评价
# ---------------------------------------------------------------------------
#: 事件表。key 用中文事件名，和 human_state.AFFECT_KEYWORDS / IMPACTS 同名。
APPRAISALS = {
    # 关系 / 亲近
    "被夸":       _vector(valence=0.62, relationship=0.55, control=-0.05),
    "被关心":     _vector(valence=0.50, threat=-0.15, uncertainty=-0.12, relationship=0.60),
    "被想念":     _vector(valence=0.55, uncertainty=-0.15, relationship=0.70),
    "撒娇":       _vector(valence=0.35, relationship=0.45),
    "陪聊":       _vector(valence=0.25, uncertainty=-0.10, relationship=0.35),
    # 冲突 / 受伤
    "被凶":       _vector(valence=-0.62, threat=0.55, goal_block=0.25,
                          relationship=-0.25, control=0.20, value_violation=0.20),
    "被忽视":     _vector(valence=-0.45, threat=0.25, uncertainty=0.35,
                          goal_block=0.15, relationship=-0.30, control=0.05),
    "被冷落":     _vector(valence=-0.58, threat=0.35, uncertainty=0.30,
                          goal_block=0.20, relationship=-0.45, control=0.10),
    "争执":       _vector(valence=-0.60, threat=0.40, goal_block=0.40,
                          relationship=-0.25, control=0.25, value_violation=0.35),
    "道歉":       _vector(valence=0.35, threat=-0.35, goal_block=-0.30, relationship=0.30),
    # 生理 / 日常
    "吃到好吃的": _vector(valence=0.45, goal_block=-0.35),
    "饿了":       _vector(valence=-0.20, threat=0.10, goal_block=0.35),
    "累了":       _vector(valence=-0.20, threat=0.05, goal_block=0.30),
    "休息好":     _vector(valence=0.30, threat=-0.20, goal_block=-0.30),
    # 认知
    "新鲜事":     _vector(valence=0.30, uncertainty=0.25, control=-0.05),
    "被理解":     _vector(valence=0.55, uncertainty=-0.30, relationship=0.60),
    "被误会":     _vector(valence=-0.35, uncertainty=0.30, relationship=-0.25, control=0.10),
    # 身体（heartflow 的外部事件折进来的几条）
    "生病":       _vector(valence=-0.40, threat=0.35, goal_block=0.45, control=0.10),
    "被照顾":     _vector(valence=0.40, threat=-0.25, relationship=0.45),
    "生理期":     _vector(valence=-0.25, threat=0.20, goal_block=0.30),
    "受伤":       _vector(valence=-0.35, threat=0.40, goal_block=0.30),
    "恢复":       _vector(valence=0.25, threat=-0.25, goal_block=-0.30),
    "收到心意":   _vector(valence=0.45, relationship=0.40, control=-0.10),
    "缺钱":       _vector(valence=-0.25, threat=0.30, goal_block=0.35),
    "出门玩":     _vector(valence=0.35, uncertainty=0.15, control=-0.10),
    "行程被改":   _vector(valence=-0.15, control=0.35, goal_block=0.10),
    "打扮好":     _vector(valence=0.30, control=-0.05),
}

#: 事件 → 驱动力增量（仍由 mental_state 写，量级和旧 IMPACTS 一致）
DRIVES = {
    "被夸":       {"proximity": 0.06, "expression": 0.03},
    "被关心":     {"proximity": 0.10, "security": 0.05},
    "被想念":     {"proximity": 0.12, "security": 0.04},
    "撒娇":       {"proximity": 0.10, "expression": 0.08},
    "陪聊":       {"proximity": 0.08, "expression": 0.03},
    "被凶":       {"avoidance": 0.12, "security": 0.05},
    "被忽视":     {"avoidance": 0.06, "security": 0.08},
    "被冷落":     {"avoidance": 0.08, "security": 0.10},
    "争执":       {"avoidance": 0.06, "expression": 0.06},
    "道歉":       {"proximity": 0.05},
    "吃到好吃的": {"acquisition": 0.05},
    "饿了":       {"acquisition": 0.08},
    "新鲜事":     {"curiosity": 0.15},
    "被理解":     {"expression": 0.12, "proximity": 0.05},
    "被误会":     {"expression": 0.10, "avoidance": 0.04},
    "生病":       {"proximity": 0.08},
    "被照顾":     {"proximity": 0.10},
    "生理期":     {"proximity": 0.08},
    "受伤":       {"avoidance": 0.06},
    "收到心意":   {"acquisition": 0.06, "expression": 0.04},
    "缺钱":       {"acquisition": 0.08, "security": 0.05},
    "出门玩":     {"curiosity": 0.10},
}

#: 事件 → 生理增量（和 mental_state.set_physiology 同一刻度的 0~1 增量）
PHYSIOLOGY = {
    "吃到好吃的": {"hunger": -0.30},
    "饿了":       {"hunger": 0.18},
    "累了":       {"energy": -0.18, "fatigue": 0.20},
    "休息好":     {"energy": 0.20, "fatigue": -0.22},
    "生病":       {"energy": -0.10, "fatigue": 0.15},
    "恢复":       {"energy": 0.12, "fatigue": -0.12},
    "生理期":     {"energy": -0.08, "fatigue": 0.10},
}

#: 事件 → 【状态变化】里的半句人话（只在她刚经历过时给模型看）
EVENT_NOTES = {
    "被夸": "被夸了一句，她心里是暖的",
    "被关心": "被惦记着，她整个人松了一点",
    "被想念": "他话里带着想念，她心里软了一下",
    "撒娇": "他跟她撒娇，她有点想靠近",
    "陪聊": "好好聊了几句，她心里是安稳的",
    "被凶": "刚才那句话有点冲，她心里紧了一下",
    "被忽视": "被晾着的那一下，她有点失落，也不确定他怎么想",
    "被冷落": "他一直没接她的话，她心里有点凉",
    "争执": "刚才顶起来了，她还没顺过这口气",
    "道歉": "他先低了头，她心里那点火下去了些",
    "吃到好吃的": "吃到合口的，她心情好了一点",
    "饿了": "肚子空着，她注意力有点散",
    "累了": "她有点撑不住了，只想少说两句",
    "休息好": "歇过来了，她精神回来了些",
    "新鲜事": "碰到点新鲜的，她有点想去看",
    "被理解": "他听懂了她的意思，她心里踏实",
    "被误会": "他理解偏了，她有点急，也懒得再解释",
    "生病": "身上不舒服，她整个人弱下来",
    "被照顾": "被照顾了一下，她心里是暖的",
    "生理期": "身上发沉，她情绪也更容易被牵动",
    "受伤": "疼了一下，她人有点怵",
    "恢复": "好起来了，她也松了",
    "收到心意": "收到他的心意，她心里有点甜",
    "缺钱": "手头紧，她心里有点发慌",
    "出门玩": "出门了，她一下子活泛起来",
    "行程被改": "行程被改了，她有点不想被这样安排",
    "打扮好": "收拾利索了，她心情也顺",
}


def _clamp(value, low=0.0, high=1.0):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return low
    return max(low, min(high, value))


def known(event) -> bool:
    return str(event) in APPRAISALS


def appraise(event, weight=1.0) -> dict:
    """事件 → 七个评价维度（未乘 weight 时是「一次典型事件」的量级）。"""
    base = APPRAISALS.get(str(event))
    if not base:
        return {}
    try:
        factor = _clamp(weight, 0.0, 2.5) if weight else 1.0
    except Exception:
        factor = 1.0
    return {name: base[name] * factor for name in APPRAISAL_DIMS}


def drives_for(event) -> dict:
    return dict(DRIVES.get(str(event)) or {})


def physiology_for(event) -> dict:
    return dict(PHYSIOLOGY.get(str(event)) or {})


def note(event) -> str:
    return str(EVENT_NOTES.get(str(event)) or "")


# ---------------------------------------------------------------------------
# heartflow 事件 → 评价
# ---------------------------------------------------------------------------
#: 心流（七情六欲引擎）那套英文事件名，现在只作为「外部世界发生了什么的
#: 事实来源」，进来先翻译成中文事件，再走同一张评价表——不再单独算一套情绪。
HEARTFLOW_EVENTS = {
    "chat_praise": "被夸",
    "chat_insult": "被凶",
    "chat_ignored": "被忽视",
    "chat_affection": "被想念",
    "chat_tease": "撒娇",
    "chat_reply": "陪聊",
    "chat_food": "吃到好吃的",
    "chat_greed": "新鲜事",
    "chat_ego": "被夸",
    "money_gift": "收到心意",
    "money_tip": "收到心意",
    "money_tight": "缺钱",
    "photo_sent": "打扮好",
    "voice_sent": "打扮好",
    "meal": "吃到好吃的",
    "medical_sick": "生病",
    "medical_treated": "恢复",
    "period_start": "生理期",
    "period_end": "恢复",
    "trip_start": "出门玩",
    "trip_end": "恢复",
    "wish_move": "行程被改",
    "mirror": "打扮好",
    "physiology_stress": "被凶",
    "physiology_fatigue": "累了",
    "physiology_shift": "生理期",
    "physiology_recovery": "恢复",
    "time_tick": "",
}


def heartflow_event(name, severity=None):
    """heartflow 的事件名 → (中文事件, 评价向量)。

    ``severity``（0~10）沿用心流那边的放大口径：0.3 + sev/10*1.2，
    这样「痛经 8 级」和「轻微不适」进来的量不一样。
    """
    event = HEARTFLOW_EVENTS.get(str(name), "")
    if not event:
        return "", {}
    factor = 1.0
    if severity is not None:
        try:
            factor = max(0.3, min(1.5, 0.3 + float(severity) / 10.0 * 1.2))
        except (TypeError, ValueError):
            factor = 1.0
    return event, appraise(event, factor)


__all__ = [
    "INNER_DIMS", "INNER_CN", "INNER_REST", "APPRAISAL_DIMS",
    "APPRAISALS", "DRIVES", "PHYSIOLOGY", "EVENT_NOTES", "HEARTFLOW_EVENTS",
    "known", "appraise", "drives_for", "physiology_for", "note", "heartflow_event",
]
