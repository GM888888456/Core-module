# -*- coding: utf-8 -*-
"""Mind Engine · 决策（2026-12-07，蓝图 B1「03 认知与智能」十二子能力）。

决策 = 带解释的选择，且**不确定性优先**：

- 选项评分 = 证据可信度 − 不确定性罚 − 成本罚（权重纯数据，可改表不改逻辑）；
- ``margin``（前两名分差）< ``DEFER_MARGIN`` → ``defer=True``：
  「证据不够分胜负时，先别急着选」——决策层自带刹车；
- 每个选择带 ``reasons``（为什么选它/为什么缓），可回溯；
- 空选项 → 诚实返回 no_options，不编一个默认选择。

评分公式与权重是纯函数；不调模型。
"""

from __future__ import annotations

DEFER_MARGIN = 0.15     # 前两名分差小于此 → 缓一缓（证据不足）
UNC_WEIGHT = 0.8        # 不确定性罚权重
COST_WEIGHT = 0.5       # 成本罚权重
DEFAULT_CONF = 0.3      # 选项没给证据可信度时的基线（低：没证据不高估）

WEIGHTS = {
    "evidence": 1.0,
    "uncertainty": UNC_WEIGHT,
    "cost": COST_WEIGHT,
}


def score_option(option, weights=None) -> dict:
    """单选项评分：evidence − uncertainty 罚 − cost 罚。"""
    o = option if isinstance(option, dict) else {}
    w = dict(WEIGHTS)
    if isinstance(weights, dict):
        w.update(weights)
    conf = float(o.get("evidence_confidence", DEFAULT_CONF))
    unc = float(o.get("uncertainty", 1.0 - conf))
    cost = float(o.get("cost", 0.0))
    conf = max(0.0, min(1.0, conf))
    unc = max(0.0, min(1.0, unc))
    cost = max(0.0, cost)
    total = (w["evidence"] * conf - w["uncertainty"] * unc * 0.5
             - w["cost"] * cost * 0.5)
    return {"id": str(o.get("id") or o.get("label") or ""),
            "label": str(o.get("label") or o.get("id") or ""),
            "evidence_confidence": conf, "uncertainty": unc, "cost": cost,
            "score": round(total, 4)}


def decide(options, *, weights=None, defer_margin=DEFER_MARGIN) -> dict:
    """在选项里选一个；分差不够 → defer（缓一缓也是决策）。"""
    opts = [score_option(o, weights) for o in (options or ()) if o]
    if not opts:
        return {"choice": None, "score": None, "margin": None, "defer": False,
                "reasons": ["no_options"], "ranked": []}
    ranked = sorted(opts, key=lambda s: (-s["score"], s["label"]))
    best, second = ranked[0], (ranked[1] if len(ranked) > 1 else None)
    margin = round(best["score"] - second["score"], 4) if second else None
    defer = second is not None and margin < float(defer_margin)
    reasons = []
    if defer:
        reasons.append("margin_too_small:%s_vs_%s(%.3f)"
                       % (best["label"], second["label"], margin))
        reasons.append("evidence_gap:seek_more_evidence")
    else:
        reasons.append("highest_score:%.3f" % best["score"])
        if second is None:
            reasons.append("only_option")
        if best["evidence_confidence"] < 0.5:
            reasons.append("low_evidence:choice_is_provisional")
    return {"choice": best["label"] if not defer else None,
            "score": best["score"], "margin": margin, "defer": defer,
            "reasons": reasons, "ranked": ranked}


__all__ = ["decide", "score_option", "DEFER_MARGIN", "WEIGHTS", "DEFAULT_CONF"]