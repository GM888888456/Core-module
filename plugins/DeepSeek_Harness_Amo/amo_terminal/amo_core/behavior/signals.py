# -*- coding: utf-8 -*-
"""行为信号（Behavior Signals）2026-12-04。

HeartFlow 不再说「我要不要主动说话」，只说几个 0~1 的数：

    initiative   主动劲头（九维 agency/exploration + 心流的 voice_urge）
    social_need  社交需求（亲密/依恋/安全感缺口）
    willingness  这一刻真的愿意开口吗（再乘上时机）
    continuity   和刚才那件事接不接得上
    timing       这一刻方不方便（睡觉/静音/上班/精力）
    energy       精力

这些数字写进 ``AmoState.behavior["signals"]``，由 BehaviorJudge 统一读。
纯函数：不读时钟、不读配置、不碰数据库。
"""

from __future__ import annotations

import time


def _f(value, default=0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _clamp(value, low=0.0, high=1.0) -> float:
    return max(low, min(high, _f(value, low)))


#: 对话阶段 → 连续性底分
_CONTINUITY = {
    "flowing": 1.0,
    "incoming": 0.90,
    "active": 0.85,
    "closing": 0.55,
    "ended": 0.20,
    "idle": 0.15,
}

#: 场景类别 → 时机系数
_TIMING = {
    "sleep": 0.0,
    "work": 0.35,
    "commute": 0.50,
    "study": 0.35,
    "exercise": 0.45,
}


def compute(*, inner=None, voice_urge=0.5, physiology=None, conversation=None,
            category="", behavior=None, quiet=False, asleep=False, now=0.0) -> dict:
    inner = inner or {}
    phys = physiology or {}
    behavior = behavior or {}

    energy = _clamp(_f(phys.get("energy"), 60.0) / 100.0)
    affiliation = _clamp(_f(inner.get("affiliation"), 0.58))
    attachment = _clamp(_f(inner.get("attachment"), 0.55))
    agency = _clamp(_f(inner.get("agency"), 0.58))
    exploration = _clamp(_f(inner.get("exploration"), 0.50))
    security = _clamp(_f(inner.get("security"), 0.60))
    urge = _clamp(voice_urge)

    initiative = _clamp(0.50 * agency + 0.30 * exploration + 0.20 * urge)
    social_need = _clamp(0.60 * affiliation + 0.25 * attachment + 0.15 * (1.0 - security))

    conv = conversation or {}
    status = str(conv.get("status") or "idle")
    try:
        age = float(conv.get("age"))
    except (TypeError, ValueError):
        age = 1e9
    continuity = _CONTINUITY.get(status, 0.15)
    if status in ("idle", "ended") and age < 3600:
        continuity = max(continuity, 0.30)      # 一小时内说过话，还接得上
    elif age < 600:
        continuity = max(continuity, 0.40)

    timing = _TIMING.get(str(category or ""), 0.85)
    if asleep:
        timing = 0.0
    elif quiet:
        timing = min(timing, 0.15)
    if behavior.get("proactive") is False:
        timing = min(timing, 0.25)
    if energy < 0.30:
        timing *= 0.70

    available = bool(behavior.get("available", True)) and not asleep and not quiet
    willingness = _clamp(0.45 * urge + 0.35 * initiative + 0.20 * social_need)
    willingness = _clamp(willingness * (timing if timing > 0 else 0.0))
    if not available:
        willingness = _clamp(willingness * 0.5)   # 不是禁止，是更贵

    return {
        "initiative": round(initiative, 3),
        "social_need": round(social_need, 3),
        "willingness": round(willingness, 3),
        "continuity": round(continuity, 3),
        "timing": round(timing, 3),
        "energy": round(energy, 3),
        "available": bool(available),
        "quiet": bool(quiet),
        "asleep": bool(asleep),
        "category": str(category or ""),
        "conversation": status,
        "at": float(now or time.time()),
    }


def summary(sig) -> str:
    """一行日志：主动 0.72 / 社交 0.61 / 时机 0.42"""
    if not isinstance(sig, dict) or not sig:
        return ""
    return "主动 %.2f · 社交 %.2f · 时机 %.2f · 连续 %.2f" % (
        _f(sig.get("willingness")), _f(sig.get("social_need")),
        _f(sig.get("timing")), _f(sig.get("continuity")))


__all__ = ["compute", "summary"]
