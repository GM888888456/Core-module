# -*- coding: utf-8 -*-
"""行为提供方（Behavior Providers）2026-12-04。

「以后再加告状、护夫、拍照、主动私聊、群聊插话、游荡、吃饭、睡觉、突发事件，
都只是新增一个 BehaviorProvider，而不是再造第六、第七个状态机。」

每个 provider 只做一件事：把「现在有这么一个机会」描述成 ``Opportunity``。
要不要做、什么时候做、跟谁抢，由 OpportunityBus + BehaviorJudge 决定。
"""

from __future__ import annotations

from .opportunity import Opportunity

#: 场景引擎的 kind → 裁决器认的 kind（chat 是主动开话头，不是「接着他说」）
_SCENE_KIND = {"chat": "proactive:scene", "photo": "photo", "social": "social"}


def reply(*, umo="", uid="", reason="他在跟我说话") -> Opportunity:
    """第 1 层：他当前明确在跟她说话。"""
    return Opportunity("reply", score=1.0, source="reply", reason=reason,
                       umo=umo, uid=uid,
                       payload={"relevance": 1.0, "relationship": 0.9})


def continuation(*, umo="", uid="", reason="接着刚才那句") -> Opportunity:
    """第 2 层：同一段对话的延续。"""
    return Opportunity("continue", score=0.9, source="conversation", reason=reason,
                       umo=umo, uid=uid, payload={"relevance": 0.9})


def care(*, umo="", uid="", score=0.85, reason="他情绪不好/关系事件") -> Opportunity:
    """第 3 层：安慰、护夫、重要关系事件。"""
    return Opportunity("care", score=score, source="care", reason=reason,
                       umo=umo, uid=uid, payload={"relevance": 0.85})


def proactive(*, umo="", uid="", willingness=None, energy=None, reason="她自己的主动性") -> Opportunity:
    """第 5 层：主动找他说话（真实发送前还要过模型生成与发送闸）。"""
    payload = {}
    if willingness is not None:
        payload["willingness"] = float(willingness)
    if energy is not None:
        payload["energy"] = float(energy)
    return Opportunity("proactive", score=willingness if willingness is not None else 0.6,
                       source="proactive", reason=reason, umo=umo, uid=uid,
                       payload=payload)


def ritual(kind, *, umo="", uid="", score=0.85, reason="时间窗口") -> Opportunity:
    """第 6 层：早/午/晚安这种仪式。kind 传 morning / lunch / goodnight。"""
    return Opportunity("ritual:" + str(kind or ""), score=score, source="ritual",
                       reason=reason, umo=umo, uid=uid,
                       payload={"relevance": 0.5})


def scene(kind, *, stage=None, score=0.7, reason="场景机会") -> Opportunity:
    """第 8 层（拍照/说说）与第 5 层（开话头）：日程这一格允许的分镜机会。"""
    kind = str(kind or "")
    judge_kind = _SCENE_KIND.get(kind, kind)
    payload = {"relevance": 0.45}
    if isinstance(stage, dict):
        payload["place"] = str(stage.get("place") or "")
        payload["activity"] = str(stage.get("activity") or "")
    return Opportunity(judge_kind, score=score, source="opportunity",
                       reason=str(reason or "场景机会"), payload=payload)


def wander(*, umo="", uid="", score=0.55, reason="想出去玩") -> Opportunity:
    """第 8 层：自主游荡（现在还是回消息里的提议，先留好入口）。"""
    return Opportunity("wander", score=score, source="wander", reason=reason,
                       umo=umo, uid=uid, payload={"relevance": 0.4})


__all__ = ["reply", "continuation", "care", "proactive", "ritual", "scene", "wander"]
