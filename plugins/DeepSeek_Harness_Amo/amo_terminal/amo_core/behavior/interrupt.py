# -*- coding: utf-8 -*-
"""打断规则（Interrupt）2026-12-04。

用户口径：她正准备睡觉 / 正在游荡，他一句话过来 → 打断，而不是两个系统
同时跑。打断是「当前行为收到 INTERRUPTED」，不是「两个状态机抢方向盘」。
"""

from __future__ import annotations

from ..state import transition
from ..state.domains import conversation as conversation_domain

#: 各对话阶段对「非对话类行为」的压制强度
PRESSURE = {
    transition.INCOMING: 0.35,
    transition.ACTIVE: 0.30,
    transition.FLOWING: 0.45,
    transition.CLOSING: 0.55,
}


def pressure(state, umo="", *, now=None, window: float = 600.0) -> tuple:
    """他正在说话 → 返回 (0~1 的压制, 理由)。没在聊 → (0, "")。"""
    conv = state.conversation
    target = str(umo or conv.get("last_umo") or "")
    info = conversation_domain.live(conv, target, now, window=window) if target else {
        "status": transition.IDLE, "age": 1e9,
    }
    status = info.get("status") or transition.IDLE
    if status in (transition.IDLE, transition.ENDED):
        # 别的房间在聊也算「他正在跟我说话」
        other = conversation_domain.busy(conv, now, window=window)
        if not other.get("live"):
            return 0.0, ""
        status = other.get("status") or transition.IDLE
        if status in (transition.IDLE, transition.ENDED):
            return 0.0, ""
    value = float(PRESSURE.get(status, 0.0))
    if value <= 0:
        return 0.0, ""
    return value, "他正在说话（%s）" % transition.label(status)


def interrupted_action(state, *, now=None) -> str:
    """当前行为要不要被打断：返回被打断的动作名（空串 = 不用）。"""
    current = str((state.behavior or {}).get("current") or "")
    if not current:
        return ""
    value, _why = pressure(state, now=now, window=180.0)
    # 只有「正在做的事」是生活/随机类才被打断；正在回复不算
    from . import priority
    if priority.tier_of(current) < priority.TIER_PROACTIVE and value < 0.45:
        return ""
    return current if value >= 0.45 else ""


__all__ = ["pressure", "interrupted_action", "PRESSURE"]
