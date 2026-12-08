# -*- coding: utf-8 -*-
"""行为裁决策略化（方案 5.1 ③）。

Terminal 的行为裁决（behavior/judge.py）把权重写死在模块级 WEIGHTS 字典里。
这里把「是否被点名 / 信息量 / 关系 / 当前状态 / 时机」全部收进显式
``BehaviorPolicy``：权重、门槛、硬闸都是数据，可配置、可版本化。

- ``arbitrate()``：纯函数，输入信号 + 策略 → 裁决（动作/得分/理由）；
- ``POLICY_VERSION``：每个策略对象自带版本号，审计/回放可对账；
- ``evaluate_offline()``：离线评测——拿历史标注数据跑策略，输出命中率、
  误报/漏报、各信号贡献，换策略版本前后对比用。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence

POLICY_VERSION = "nexora-behavior-v1"

#: Terminal behavior/judge.py WEIGHTS 的原值——作为默认策略的起点，
#: 迁出后不再写死在裁决代码里，全部经由 policy 传入。
DEFAULT_WEIGHTS: Dict[str, float] = {
    "named": 0.30,             # 是否被点名（群聊硬信号）
    "info_volume": 0.10,       # 信息量（消息实质内容多少）
    "relationship": 0.08,      # 关系档位
    "current_state": 0.10,     # 当前状态（心情/精力/活动）
    "timing": 0.12,            # 时机（对话连续性/间隔）
    "relevance": 0.10,
    "emotional_drive": 0.10,
    "continuity": 0.12,
    "opportunity": 0.10,
    "interruption": -0.35,     # 减分项（他在跟我说话→压非对话行为）
    "repetition": -0.25,
    "conflict": -0.25,
    "fatigue": -0.10,
    "context_mismatch": -0.20,
}


@dataclass
class BehaviorSignals:
    """一轮消息的裁决输入。全部是观测值，不含决策。"""

    named: bool = False                  # 是否被点名（@/称呼命中）
    info_length: int = 0                 # 消息实质长度（去标点空白）
    relation: str = "普通"               # 关系档位
    activity: str = ""                   # sleep/work/...（当前状态）
    health: str = ""
    depressed: bool = False
    timing_ok: bool = True               # 时机闸（安静时段/连续追问等）
    interruption: bool = False           # 他正在跟我说话
    repetition: bool = False             # 冷却/复读命中
    conflict: bool = False               # 有更高层机会
    fatigue: float = 0.0
    context_mismatch: bool = False       # 场景不对（上班/睡着/静音）
    extra: Dict[str, float] = field(default_factory=dict)  # 自定义打分项

    @property
    def has_info(self) -> bool:
        return self.info_length > 0


@dataclass
class BehaviorPolicy:
    """可配置策略：权重/门槛/硬闸全部是数据。version 用于版本对账。"""

    version: str = POLICY_VERSION
    weights: Dict[str, float] = field(default_factory=lambda: dict(DEFAULT_WEIGHTS))
    min_score: float = 0.45              # 总分过线才开口
    named_boost: float = 0.20            # 点名额外加成（在 weights.named 之外）
    min_info_length: int = 1             # 信息量门槛：低于此不主动接话
    hard_gates: Sequence[str] = ("timing",)  # 命中即否决的闸（可配置增减）
    state_blockers: Sequence[str] = ("sleep",)  # 活动档直接不回
    relation_blockers: Sequence[str] = ()      # 关系档直接不回（如仇恨）

    @classmethod
    def with_weights(cls, weights: Mapping[str, float], version: str = "") -> "BehaviorPolicy":
        return cls(weights=dict(weights), version=version or POLICY_VERSION)


@dataclass
class ArbitrationResult:
    action: str                          # "reply" / "silent" / "defer"
    score: float
    reasons: List[str] = field(default_factory=list)
    policy_version: str = POLICY_VERSION

    @property
    def should_reply(self) -> bool:
        return self.action == "reply"

    def to_dict(self) -> Dict[str, Any]:
        return {"action": self.action, "score": round(self.score, 4),
                "reasons": list(self.reasons), "policy_version": self.policy_version}


def _signal_value(name: str, signals: BehaviorSignals) -> float:
    """信号名 → 0~1 观测值（权重表里的键在这里兑现）。"""
    if name == "named":
        return 1.0 if signals.named else 0.0
    if name == "info_volume":
        # 对数饱和：10 字 ≈ 0.5，30 字 ≈ 0.7，再多不涨（防刷屏消息刷分）
        import math
        n = max(0, int(signals.info_length))
        return min(1.0, math.log1p(n) / math.log1p(30.0)) if n else 0.0
    if name == "relationship":
        table = {"相恋": 1.0, "亲密": 0.8, "好友": 0.6, "普通": 0.4, "抵触": 0.2, "仇恨": 0.0}
        return table.get(signals.relation, 0.4)
    if name == "current_state":
        if signals.depressed:
            return 0.3
        if signals.health in ("感冒", "低烧", "疲惫"):
            return 0.4
        return 0.7 if signals.activity not in ("sleep",) else 0.0
    if name == "timing":
        return 1.0 if signals.timing_ok else 0.0
    if name == "interruption":
        return 1.0 if signals.interruption else 0.0
    if name == "repetition":
        return 1.0 if signals.repetition else 0.0
    if name == "conflict":
        return 1.0 if signals.conflict else 0.0
    if name == "fatigue":
        return max(0.0, min(1.0, float(signals.fatigue)))
    if name == "context_mismatch":
        return 1.0 if signals.context_mismatch else 0.0
    return 0.0


def arbitrate(signals: BehaviorSignals, policy: Optional[BehaviorPolicy] = None) -> ArbitrationResult:
    """行为裁决纯函数：信号 × 策略 → 动作。权重全部来自 policy.weights。"""
    policy = policy or BehaviorPolicy()
    score = 0.0
    reasons: List[str] = []

    # 硬闸：命中即否决（先于打分，便于审计说清「为什么没回」）
    for gate in policy.hard_gates:
        if gate == "timing" and not signals.timing_ok:
            return ArbitrationResult("silent", 0.0, ["timing_gate:blocked"], policy.version)
    if signals.activity in tuple(policy.state_blockers):
        return ArbitrationResult("silent", 0.0, ["state_blocker:%s" % signals.activity], policy.version)
    if signals.relation in tuple(policy.relation_blockers):
        return ArbitrationResult("silent", 0.0, ["relation_blocker:%s" % signals.relation], policy.version)

    for name, weight in policy.weights.items():
        if name in ("named",) and signals.named:
            score += weight + policy.named_boost
            reasons.append("named:+%.2f" % (weight + policy.named_boost))
            continue
        value = _signal_value(name, signals)
        if value <= 0.0 and weight > 0:
            continue
        contribution = weight * value
        score += contribution
        if abs(contribution) >= 0.05:
            reasons.append("%s:%+.2f" % (name, contribution))

    # 信息量门槛：没实质内容的短消息不主动接话（点名除外）
    if signals.info_length < policy.min_info_length and not signals.named:
        reasons.append("info_gate:blocked")
        return ArbitrationResult("silent", score, reasons, policy.version)

    action = "reply" if score >= policy.min_score else ("defer" if score >= policy.min_score * 0.6 else "silent")
    reasons.append("score=%.3f>=%.2f?%s" % (score, policy.min_score, action == "reply"))
    return ArbitrationResult(action, score, reasons, policy.version)


# ---------------------------------------------------------------------------
# 离线评测（策略版本对比用）
# ---------------------------------------------------------------------------
def evaluate_offline(
    dataset: Sequence[Mapping[str, Any]],
    policy: Optional[BehaviorPolicy] = None,
) -> Dict[str, Any]:
    """离线评测：dataset 是 [{"signals": {...}, "expected": "reply"|"silent"}, ...]。

    输出命中率、误报（该沉默却回了）、漏报（该回却沉默了）、各信号平均贡献。
    换策略版本前后跑同一份数据集即可对比（方案 5.1 ③「策略版本＋离线评测」）。
    """
    policy = policy or BehaviorPolicy()
    hits = 0
    false_replies = 0
    missed = 0
    signal_contrib: Dict[str, List[float]] = {}
    for row in dataset:
        raw = dict(row.get("signals") or {})
        extra = dict(raw.pop("extra", {}) or {})
        signals = BehaviorSignals(extra=extra, **{
            k: v for k, v in raw.items() if k in BehaviorSignals.__dataclass_fields__
        })
        result = arbitrate(signals, policy)
        expected = str(row.get("expected") or "silent")
        if result.action == expected:
            hits += 1
        elif result.action == "reply" and expected != "reply":
            false_replies += 1
        elif result.action != "reply" and expected == "reply":
            missed += 1
        for reason in result.reasons:
            if ":" not in reason:
                continue
            name, _, raw_val = reason.partition(":")
            try:
                val = float(raw_val)
            except ValueError:
                continue
            signal_contrib.setdefault(name, []).append(val)
    n = max(1, len(dataset))
    return {
        "policy_version": policy.version,
        "samples": len(dataset),
        "accuracy": round(hits / n, 4),
        "false_replies": false_replies,
        "missed_replies": missed,
        "signal_contributions": {
            k: round(sum(v) / len(v), 4) for k, v in sorted(signal_contrib.items())
        },
    }