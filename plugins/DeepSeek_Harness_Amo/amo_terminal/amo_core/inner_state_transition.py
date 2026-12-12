# -*- coding: utf-8 -*-
"""内在状态 · 评价 → 九维的映射层 2026-12-04

``inner_state_events`` 说「这件事在心理上意味着什么」，这里说「那九根轴各动多少」。
单独一层的好处是：以后想调「被凶到底多伤」，只改这一张权重表，事件表不用动。

九维不是九个孤立的滑块：
----------------------
* 愉悦 pleasure    —— 评价里的好坏（valence）
* 激活 arousal     —— 威胁 + 强烈的负性 + 一点不确定（绷起来）
* 安全 security    —— 威胁 ↓，被在意 ↑
* 确定 certainty   —— 不确定 ↓（「我不知道发生了什么」）
* 自主 autonomy    —— 被安排 ↓（「你别管我」）
* 掌控 agency      —— 好事/被在意 ↑，受阻/威胁 ↓（「我搞不搞得定」）
* 亲密 affiliation —— 关系信号：正的关系 ↑，负的关系 ↓
* 依恋 attachment  —— 关系信号的慢分量（关系对象对她的心理牵引）
* 探索 exploration —— 新鲜 + 安全才 ↑，受威胁就 ↓

辅助量（不进雷达，只给状态机/关系用）：stress 压力、tension 张力、trust 信任。
生理量（energy/hunger/fatigue/sleepiness）仍然单独走 ``set_physiology``。

所有函数都是纯函数，方便测试；不读时钟、不读配置。
"""

from __future__ import annotations

try:
    from .inner_state_events import APPRAISAL_DIMS, INNER_DIMS
except Exception:  # 独立加载（测试/脚本）时走绝对导入
    from inner_state_events import APPRAISAL_DIMS, INNER_DIMS  # type: ignore


def _clamp(value, low=-1.0, high=1.0):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return 0.0
    return max(low, min(high, value))


def _num(mapping, key, default=0.0):
    try:
        return float((mapping or {}).get(key, default) or 0.0)
    except (TypeError, ValueError):
        return default


#: 评价 → 九维的权重（一次典型事件 = 1.0 时）
INNER_GAIN = {
    "pleasure_valence": 0.26,
    "pleasure_relationship": 0.06,
    "pleasure_goalblock": -0.08,
    "arousal_threat": 0.20,
    "arousal_negative": 0.10,
    "arousal_positive": 0.05,
    "arousal_uncertainty": 0.05,
    "security_threat": -0.18,
    "security_relationship": 0.10,
    "security_goalblock": -0.05,
    "certainty_uncertainty": -0.30,
    "autonomy_control": -0.25,
    "agency_positive": 0.10,
    "agency_relationship": 0.12,
    "agency_goalblock": -0.16,
    "agency_threat": -0.10,
    "agency_control": -0.08,
    "affiliation_relationship": 0.22,
    "affiliation_negative": 0.25,
    "attachment_relationship": 0.14,
    "exploration_novelty": 0.35,
    "exploration_positive": 0.10,
    "exploration_threat": -0.20,
    "exploration_goalblock": -0.08,
}

#: 评价 → 辅助量的权重
AUX_GAIN = {
    "stress_threat": 0.24,
    "stress_goalblock": 0.12,
    "stress_negative": 0.10,
    "stress_violation": 0.06,
    "stress_positive_rel": -0.08,
    "tension_threat": 0.16,
    "tension_goalblock": 0.12,
    "tension_negative": 0.10,
    "tension_violation": 0.06,
    "trust_relationship": 0.07,
    "trust_threat": -0.09,
    "trust_violation": -0.07,
}


def transition(appraisal, weight=1.0) -> dict:
    """评价向量 → ``{inner, aux, physiology, drives}`` 的增量。

    ``weight`` 是关系权重（恋人/仇人做得更重，陌生人几乎不动），和旧
    ``IMPACTS`` 的 weight 语义一致。
    """
    data = dict(appraisal or {})
    try:
        factor = max(0.0, min(2.5, float(weight if weight else 1.0)))
    except (TypeError, ValueError):
        factor = 1.0
    a = {name: _clamp(data.get(name, 0.0)) * factor for name in APPRAISAL_DIMS}

    v = a["valence"]
    threat = a["threat"]
    uncertainty = a["uncertainty"]
    goal_block = a["goal_block"]
    rel = a["relationship"]
    control = a["control"]
    violation = a["value_violation"]
    positive = max(0.0, v)
    negative = max(0.0, -v)
    rel_pos = max(0.0, rel)
    rel_neg = min(0.0, rel)
    novelty = max(0.0, uncertainty) * max(0.0, 1.0 - max(0.0, -v) * 2.0)
    if threat >= 0.25:
        novelty = 0.0

    g = INNER_GAIN
    inner = {
        "pleasure": g["pleasure_valence"] * v
                    + g["pleasure_relationship"] * rel_pos
                    + g["pleasure_goalblock"] * goal_block,
        "arousal": g["arousal_threat"] * threat
                   + g["arousal_negative"] * negative
                   + g["arousal_positive"] * positive
                   + g["arousal_uncertainty"] * uncertainty,
        "security": g["security_threat"] * threat
                    + g["security_relationship"] * rel_pos
                    + g["security_goalblock"] * goal_block,
        "certainty": g["certainty_uncertainty"] * uncertainty,
        "autonomy": g["autonomy_control"] * control,
        "agency": g["agency_positive"] * positive
                  + g["agency_relationship"] * rel_pos
                  + g["agency_goalblock"] * goal_block
                  + g["agency_threat"] * threat
                  + g["agency_control"] * control,
        "affiliation": g["affiliation_relationship"] * rel_pos
                       + g["affiliation_negative"] * rel_neg,
        "attachment": g["attachment_relationship"] * rel_pos,
        "exploration": g["exploration_novelty"] * novelty
                       + g["exploration_positive"] * positive * max(0.0, 1.0 - 3.0 * threat)
                       + g["exploration_threat"] * threat
                       + g["exploration_goalblock"] * goal_block,
    }
    aux = {
        "stress": AUX_GAIN["stress_threat"] * threat
                  + AUX_GAIN["stress_goalblock"] * goal_block
                  + AUX_GAIN["stress_negative"] * negative
                  + AUX_GAIN["stress_violation"] * violation
                  + AUX_GAIN["stress_positive_rel"] * positive * rel_pos,
        "tension": AUX_GAIN["tension_threat"] * threat
                   + AUX_GAIN["tension_goalblock"] * goal_block
                   + AUX_GAIN["tension_negative"] * negative
                   + AUX_GAIN["tension_violation"] * violation,
        "trust": AUX_GAIN["trust_relationship"] * rel_pos
                 + AUX_GAIN["trust_threat"] * threat
                 + AUX_GAIN["trust_violation"] * violation,
    }
    return {"inner": inner, "aux": aux}


# ---------------------------------------------------------------------------
# 七情六欲增量 → 评价（兼容层，只做坐标换算，不再自己算情绪）
# ---------------------------------------------------------------------------
def appraise_legacy(steps) -> dict:
    """把七情六欲的增量（0~100 刻度）翻译成评价向量。

    2026-12-04 之后这条映射只存在于这里：``feel_bump`` 把增量交给它，
    经过评价层进九维；旧的七情六欲引擎只作为对外读数（镜像），不再是状态源。
    """
    def n(key):
        return _num(steps, key)

    joy, anger, sadness = n("joy"), n("anger"), n("sadness")
    fear, love, disgust = n("fear"), n("love"), n("disgust")
    surprise = n("surprise")
    body = n("desire_body")
    ear = n("desire_ear")
    mind = n("desire_mind")

    scale = 12.0
    return {
        "valence": _clamp((joy + surprise * 0.30 + love * 0.20
                           - sadness * 0.80 - anger * 0.70 - fear * 0.60) / scale),
        "threat": _clamp((fear * 0.90 + anger * 0.35) / scale, 0.0, 1.0),
        "uncertainty": _clamp((surprise * 0.60 + fear * 0.40) / scale, 0.0, 1.0),
        "goal_block": _clamp((sadness * 0.50 + anger * 0.40) / scale, 0.0, 1.0),
        "relationship": _clamp((love * 0.80 + body * 0.25 + ear * 0.30
                                + mind * 0.35 - disgust * 0.30) / scale),
        "control": 0.0,
        "value_violation": _clamp((disgust * 0.80) / scale, 0.0, 1.0),
    }


def legacy_physiology(steps) -> dict:
    """七情六欲里的 energy/hunger（0~100 增量）→ 生理层增量（0~1）。"""
    out = {}
    for name in ("energy", "hunger"):
        delta = _num(steps, name)
        if delta:
            out[name] = delta / 100.0
    return out


#: 六欲 → 驱动力（和旧 _mental_bump 的对应关系一致）
LEGACY_DRIVES = {
    "desire_eye": ("curiosity", 0.50),
    "desire_tongue": ("acquisition", 0.50),
    "desire_body": ("proximity", 0.60),
    "desire_mind": ("expression", 0.60),
    "desire_ear": ("security", 0.50),
}


def legacy_drives(steps) -> dict:
    out = {}
    for dim, (drive, gain) in LEGACY_DRIVES.items():
        delta = _num(steps, dim)
        if delta:
            out[drive] = out.get(drive, 0.0) + delta / 55.0 * gain
    return out


__all__ = [
    "INNER_GAIN", "AUX_GAIN", "transition",
    "appraise_legacy", "legacy_physiology", "legacy_drives", "LEGACY_DRIVES",
]
