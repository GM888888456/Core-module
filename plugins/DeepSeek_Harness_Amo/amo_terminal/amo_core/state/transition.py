# -*- coding: utf-8 -*-
"""对话阶段的状态迁移表 2026-12-04。

阶段本身是事实（他刚说话 / 她刚回 / 他在道别），不是判断。
「要不要现在发晚安」由 BehaviorJudge 决定。
"""

from __future__ import annotations

IDLE = "idle"
INCOMING = "incoming"
ACTIVE = "active"
FLOWING = "flowing"
CLOSING = "closing"
ENDED = "ended"

STATUSES = (IDLE, INCOMING, ACTIVE, FLOWING, CLOSING, ENDED)

#: 正在进行的对话（会压掉主动/仪式/游荡）
LIVE = frozenset((INCOMING, ACTIVE, FLOWING))

#: 允许的迁移；不在这里的迁移说明调用方算错了，日志里能一眼看出来
TRANSITIONS = {
    IDLE:     {INCOMING, ENDED},
    INCOMING: {INCOMING, ACTIVE, FLOWING, CLOSING, ENDED},
    ACTIVE:   {INCOMING, ACTIVE, FLOWING, CLOSING, ENDED},
    FLOWING:  {INCOMING, ACTIVE, FLOWING, CLOSING, ENDED},
    CLOSING:  {INCOMING, ACTIVE, FLOWING, CLOSING, ENDED},
    ENDED:    {INCOMING, ENDED},
}

LABELS = {
    IDLE: "没在聊",
    INCOMING: "他刚开口",
    ACTIVE: "聊着",
    FLOWING: "正聊得起劲",
    CLOSING: "在道别",
    ENDED: "聊完了",
}


def allowed(prev: str, nxt: str) -> bool:
    return nxt in TRANSITIONS.get(prev or IDLE, {INCOMING, ENDED})


def label(status: str) -> str:
    return LABELS.get(str(status or IDLE), "没在聊")


__all__ = ["IDLE", "INCOMING", "ACTIVE", "FLOWING", "CLOSING", "ENDED",
           "STATUSES", "LIVE", "TRANSITIONS", "allowed", "label"]
