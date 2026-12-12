# -*- coding: utf-8 -*-
"""Mind Engine · 不确定性管理（2026-12-07，蓝图 B1「03 认知与智能」十二子能力）。

不确定性不是「没有信心」一个数，而是分类型、可传播、可处置的状态：

- **类型**（classify）：``epistemic``（缺知识/证据——可以查、可以问）
  vs ``aleatoric``（世界本身随机——查也查不出确定性）；
- **区间**（band）：confidence → [lo, hi] 区间口径（「六成把握」=
  0.4~0.8 之间，不是假装精确）；
- **传播**（propagate）：判断链（derived_from）上的不确定性合并——
  推导链越长越不确定，不许越推越自信；
- **处置**（action）：按类型/水平给动作——seek_evidence（去查）、
  ask_user（去问）、abstain（说记不清）、monitor（盯着）。

与元认知同口径：推测类不确定性永远压过自信表达。
"""

from __future__ import annotations

TYPE_EPISTEMIC = "epistemic"     # 缺证据/知识 → 可查可问
TYPE_ALEATORIC = "aleatoric"     # 世界随机 → 查不出确定

BAND_WIDTH = 0.2       # confidence 越低，区间越宽（不确定表达越诚实）
ABSTAIN_CONF = 0.3     # confidence 低于此 → 对外口径是「说不好」
SOFT_CONF = 0.6        # 低于此 → 表达必须带「可能/大概」类限定词


def classify(source="") -> str:
    """不确定性类型判定：来源含随机/运气 → aleatoric，否则 epistemic。"""
    s = str(source or "").lower()
    if any(w in s for w in ("random", "luck", "chance", "运气", "随机", "碰")):
        return TYPE_ALEATORIC
    return TYPE_EPISTEMIC


def band(confidence) -> tuple:
    """confidence → 诚实区间 [lo, hi]（低信心给宽区间）。"""
    try:
        c = max(0.0, min(1.0, float(confidence)))
    except (TypeError, ValueError):
        c = 0.0
    width = BAND_WIDTH * (1.0 + (1.0 - c))   # c=1 → ±0.2；c=0 → ±0.4
    return (round(max(0.0, c - width / 2), 3), round(min(1.0, c + width / 2), 3))


def propagate(chain_uncertainties) -> float:
    """判断链不确定性合并：每环加性累积（链越长越不确定），封顶 1。"""
    total = 0.0
    for u in (chain_uncertainties or ()):
        try:
            total += max(0.0, min(1.0, float(u)))
        except (TypeError, ValueError):
            total += 0.5   # 非数值按「很不确定」算
    return round(min(1.0, total), 4)


def action(judgment_or_conf=None, *, unc_type=TYPE_EPISTEMIC) -> str:
    """处置建议：查 / 问 / 说不好 / 盯着。"""
    if isinstance(judgment_or_conf, dict):
        j = judgment_or_conf
        conf = float(j.get("confidence") or 0.0)
        status = str(j.get("status") or "")
        if status in ("UNKNOWN", "SPECULATIVE") or conf < ABSTAIN_CONF:
            return "abstain"
        if conf < SOFT_CONF:
            return "seek_evidence"
        return "monitor"
    try:
        conf = float(judgment_or_conf)
    except (TypeError, ValueError):
        conf = 0.0
    if conf < ABSTAIN_CONF:
        return "abstain" if unc_type == TYPE_EPISTEMIC else "monitor"
    if conf < SOFT_CONF:
        return "seek_evidence"
    return "monitor"


def hedge_words(confidence) -> str:
    """表达限定词：低信心必须带「可能/大概」，不许拍胸脯。"""
    try:
        c = float(confidence)
    except (TypeError, ValueError):
        c = 0.0
    if c < ABSTAIN_CONF:
        return "说不好"
    if c < SOFT_CONF:
        return "可能"
    return ""


__all__ = ["classify", "band", "propagate", "action", "hedge_words",
           "TYPE_EPISTEMIC", "TYPE_ALEATORIC", "ABSTAIN_CONF", "SOFT_CONF"]