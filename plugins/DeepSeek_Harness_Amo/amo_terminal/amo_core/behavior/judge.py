# -*- coding: utf-8 -*-
"""行为裁决器（BehaviorJudge）2026-12-04。

    AmoState + Opportunity[] → 一个 Action（或不做）

这是整个架构里**唯一**拥有「最终决定行为」权力的地方。
HeartFlow 的相关性/意愿/社交/时机/连续性不删，全部变成这里的打分项。

    score = 层基础分
          + relevance         这件事和我有关吗
          + emotional_drive   我现在想不想
          + relationship_drive 对他/这段关系的意义
          + continuity        和刚才的事接不接得上
          + opportunity       提供方自己的意愿
          + spontaneity       心流/九维带来的 spontaneity
          - interruption      他正在跟我说话（硬压非对话行为）
          - repetition        冷却/复读
          - conflict          有更高层的机会
          - fatigue           精力
          - context_mismatch  场景不对（上班/睡着/静音）
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from ..state import transition
from ..state.domains import conversation as conversation_domain
from . import interrupt, priority
from .memory import BehaviorMemory
from .opportunity import Opportunity

#: 各打分项权重（和用户给的公式一一对应）
WEIGHTS = {
    "relevance": 0.10,
    "emotional_drive": 0.10,
    "relationship_drive": 0.08,
    "continuity": 0.12,
    "opportunity": 0.10,
    "spontaneity": 0.08,
    "interruption": 0.35,
    "repetition": 0.25,
    "conflict": 0.25,
    "fatigue": 0.10,
    "context_mismatch": 0.20,
}

#: 这些项是减分项
NEGATIVE_TERMS = ("interruption", "repetition", "conflict", "fatigue", "context_mismatch")

#: 低于这个分就不做（什么都不做也是合法结果）
DEFAULT_THRESHOLD = 0.5


def _f(value, default=0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _clamp(value, low=0.0, high=1.0) -> float:
    return max(low, min(high, _f(value, low)))


@dataclass
class Scored:
    opp: Opportunity
    score: float
    tier: int
    components: dict = field(default_factory=dict)
    reason: str = ""

    def to_dict(self) -> dict:
        payload = self.opp.to_dict()
        payload.update({
            "score": round(self.score, 3),
            "components": {k: round(_f(v), 3) for k, v in (self.components or {}).items()},
            "why": self.reason,
        })
        return payload


@dataclass
class Decision:
    winner: Scored | None
    ranked: list = field(default_factory=list)
    rejected: list = field(default_factory=list)
    threshold: float = DEFAULT_THRESHOLD
    now: float = 0.0

    @property
    def ok(self) -> bool:
        return self.winner is not None

    @property
    def kind(self) -> str:
        return self.winner.opp.kind if self.winner else ""

    def to_dict(self) -> dict:
        return {
            "winner": self.winner.to_dict() if self.winner else None,
            "ranked": [item.to_dict() for item in (self.ranked or [])[:8]],
            "rejected": list(self.rejected or [])[:8],
            "threshold": round(float(self.threshold), 3),
            "at": round(float(self.now or 0.0), 3),
        }

    def explain(self) -> str:
        if not self.winner:
            why = (self.rejected or [{}])[0].get("why") if self.rejected else "没有机会"
            return "裁决：都不做（%s）" % (why or "没有机会")
        win = self.winner
        parts = ["裁决：%s(%.2f·第%d层)" % (win.opp.kind, win.score, win.tier)]
        losers = [item for item in (self.ranked or []) if item is not win][:3]
        if losers:
            parts.append("压掉 " + "、".join(
                "%s(%.2f)" % (item.opp.kind, item.score) for item in losers))
        return "；".join(parts)


def _emotion(state, name, default=0.5) -> float:
    inner = (state.emotion or {}).get("inner") or {}
    return _clamp(inner.get(name, default))


def _components(state, opp: Opportunity, *, now, busy, memory: BehaviorMemory,
                quiet: bool, asleep: bool, behavior: dict | None,
                higher_tier: bool, signals: dict | None = None) -> dict:
    signals = signals or {}
    kind = opp.kind
    tier = opp.tier
    payload = opp.payload or {}
    relevant = _clamp(payload.get("relevance", 0.5))
    if tier == priority.TIER_REPLY:
        relevant = 1.0

    # emotional_drive：不同行为读不同维度
    if kind in ("care", "comfort", "soothe"):
        emotional = _clamp(0.65 * (1.0 - _emotion(state, "security"))
                           + 0.35 * (1.0 - _emotion(state, "pleasure")))
    elif kind.startswith("proactive") or kind in ("continue", "chat"):
        # 心流降级之后只剩数字：social_need 就是「她现在有多想跟人说话」
        if "social_need" in signals:
            emotional = _clamp(signals.get("social_need"))
        else:
            emotional = _clamp(_emotion(state, "affiliation") * 0.8
                               + _emotion(state, "attachment") * 0.2)
    elif kind.startswith("ritual"):
        emotional = _clamp(_emotion(state, "attachment") * 0.7
                           + _emotion(state, "affiliation") * 0.3)
    elif kind in ("photo", "social", "wander"):
        emotional = _clamp(_emotion(state, "exploration") * 0.7
                           + _emotion(state, "pleasure") * 0.3)
    else:
        emotional = _clamp(payload.get("emotional", 0.4))

    # relationship_drive：恋人/亲密
    relation = str((state.relation or {}).get("relation") or "")
    is_lover = relation == "相恋"
    relationship = 0.7 if is_lover else 0.35
    if kind in ("care", "ritual", "proactive"):
        relationship = _clamp(relationship + 0.2)
    relationship = _clamp(payload.get("relationship", relationship))

    # continuity：接得上刚才的话
    status = busy.get("status") or transition.IDLE
    continuity = 0.0
    if status in transition.LIVE:
        continuity = 1.0 if tier <= priority.TIER_CONTINUE else 0.35
    elif status == transition.CLOSING:
        continuity = 0.8 if tier <= priority.TIER_CARE else 0.2
    if tier <= priority.TIER_CONTINUE and "continuity" in signals:
        continuity = max(continuity, _clamp(signals.get("continuity")))

    # spontaneity：她自己的主动性（心流/九维 → signals.willingness）
    spontaneity = _clamp(payload.get(
        "willingness", signals.get("willingness", _emotion(state, "agency", 0.58))))

    # interruption：只有非对话类行为才被压
    interruption = 0.0
    if tier >= priority.TIER_PROACTIVE:
        interruption = _clamp(interrupt.pressure(state, opp.umo, now=now)[0])

    # repetition
    repeated, _left = memory.blocked(kind, now)
    repetition = 1.0 if repeated else (0.5 if memory.repeated(kind, now) else 0.0)

    # conflict：有更高层的机会同时在池子里
    conflict = 1.0 if higher_tier else 0.0

    # fatigue
    energy = _clamp(payload.get("energy", signals.get("energy", 0.6)))
    fatigue = _clamp((0.45 - energy) / 0.45) if energy < 0.45 else 0.0

    # context_mismatch
    mismatch = 0.0
    if asleep:
        mismatch = 1.0
    elif quiet and tier >= priority.TIER_PROACTIVE:
        mismatch = 0.8
    elif isinstance(behavior, dict):
        if kind.startswith("proactive") and behavior.get("proactive") is False:
            mismatch = 1.0
        elif kind == "photo" and behavior.get("photo") is False:
            mismatch = 1.0
        elif kind == "social" and behavior.get("social") is False:
            mismatch = 1.0
    # 时机不好（静音/睡觉/上班/精力见底）也算场景不对，但只软压非对话行为
    timing = signals.get("timing")
    if timing is not None and tier >= priority.TIER_PROACTIVE:
        mismatch = max(mismatch, _clamp((1.0 - _clamp(timing)) * 0.8))

    return {
        "relevance": relevant,
        "emotional_drive": emotional,
        "relationship_drive": relationship,
        "continuity": continuity,
        "opportunity": _clamp(opp.score),
        "spontaneity": spontaneity,
        "interruption": interruption,
        "repetition": repetition,
        "conflict": conflict,
        "fatigue": fatigue,
        "context_mismatch": mismatch,
    }


def judge(state, opportunities, *, now=None, memory: BehaviorMemory | None = None,
          threshold: float = DEFAULT_THRESHOLD, window: float = 600.0,
          quiet: bool = False, asleep: bool = False,
          behavior: dict | None = None) -> Decision:
    now = float(now if now is not None else time.time())
    memory = memory or BehaviorMemory(state.behavior)
    items = [item for item in (opportunities or ()) if isinstance(item, Opportunity)]
    signals = (state.behavior or {}).get("signals") or {}
    if isinstance(signals, dict) and signals:
        asleep = bool(asleep or signals.get("asleep"))
        quiet = bool(quiet or signals.get("quiet"))
    busy = conversation_domain.busy(state.conversation, now, window=window)
    status = busy.get("status") or transition.IDLE

    max_tier = min((item.tier for item in items), default=99)
    scored: list[Scored] = []
    rejected: list[dict] = []

    for opp in items:
        if opp.expired(now):
            rejected.append({"kind": opp.kind, "why": "过期"})
            continue
        # --- 硬边界 ---------------------------------------------------
        if asleep and priority.tier_of(opp.kind) < priority.TIER_REPLY:
            rejected.append({"kind": opp.kind, "why": "她睡着了"})
            continue
        if status == transition.CLOSING and opp.kind.startswith("ritual"):
            rejected.append({"kind": opp.kind, "why": "他已经在道别，别重复"})
            continue
        if busy.get("live") and opp.tier >= priority.TIER_PROACTIVE:
            rejected.append({
                "kind": opp.kind,
                "why": "他正在说话（%s）" % transition.label(status),
            })
            continue
        if quiet and opp.tier >= priority.TIER_PROACTIVE and opp.kind not in ("reply", "care"):
            rejected.append({"kind": opp.kind, "why": "静音时段"})
            continue
        blocked, left = memory.blocked(opp.kind, now)
        if blocked:
            rejected.append({"kind": opp.kind, "why": "冷却中（还差 %d 分钟）" % max(1, int(left // 60))})
            continue
        if (isinstance(behavior, dict) and opp.kind.startswith("proactive")
                and behavior.get("proactive") is False):
            rejected.append({"kind": opp.kind, "why": "这一格不适合主动找人"})
            continue
        if isinstance(behavior, dict) and opp.kind == "photo" and behavior.get("photo") is False:
            rejected.append({"kind": opp.kind, "why": "这一格不适合拍照"})
            continue

        comps = _components(state, opp, now=now, busy=busy, memory=memory,
                            quiet=quiet, asleep=asleep, behavior=behavior,
                            higher_tier=opp.tier > max_tier, signals=signals)
        score = priority.TIER_BASE.get(opp.tier, 0.4)
        for name, value in comps.items():
            weight = WEIGHTS.get(name, 0.0)
            if name in NEGATIVE_TERMS:
                score -= weight * _f(value)
            else:
                score += weight * _f(value)
        score = _clamp(score)
        item = Scored(opp=opp, score=round(score, 4), tier=opp.tier,
                      components=comps, reason=opp.reason or priority.label_of(opp.kind))
        scored.append(item)

    # 层优先，其次分高
    scored.sort(key=lambda item: (item.tier, -item.score))
    winner = None
    for item in scored:
        if item.score >= float(threshold):
            winner = item
            break
        rejected.append({"kind": item.opp.kind, "score": round(item.score, 3), "why": "分数不够"})
    return Decision(winner=winner, ranked=scored, rejected=rejected,
                    threshold=float(threshold), now=now)


__all__ = ["judge", "Decision", "Scored", "WEIGHTS", "DEFAULT_THRESHOLD"]
