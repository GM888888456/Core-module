# -*- coding: utf-8 -*-
"""认知系统 · ④ 推理（2026-12-07，蓝图 B1「01 认知」）。

四种推理操作，全部是**纯函数、确定性、不调模型**（蓝图自主循环
原则：规则可决的不调模型；模型推理是后续注入的可选层）：

- ``analyze``   分析：把理解结果拆成可检验的 claims
- ``compare``   比较：两段内容的共享/差异（字符二元组口径）
- ``predict``   预测：从历史频率推最可能的走向（带覆盖率=可信度）
- ``draft``     判断：把分析结果落成判断草稿——**草稿一律过
   metacognition.make_judgment 元认知规则**，没有证据就落 UNKNOWN，
   推理本身永远不能把推测变成事实。

reasoning_traces（蓝图补表）的本地形态在 engine.process 里：
question/decomposition/sources/claims/synthesis/gaps 六段。
"""

from __future__ import annotations

import re

from . import metacognition as M

_SPLIT_RE = re.compile(r"[，。！？、；：\n｜,!?;:]")


def _clauses(text: str):
    return [c.strip() for c in _SPLIT_RE.split(str(text or "")) if c and c.strip()]


def _bigrams(text: str):
    t = re.sub(r"\s+", "", str(text or ""))
    if len(t) > 1:
        return {t[i:i + 2] for i in range(len(t) - 1)}
    return {t} if t else set()


def analyze(understood) -> list:
    """分析：理解结果 → claims（每条带 kind 与原文，可回溯）。"""
    u = understood if isinstance(understood, dict) else {}
    claims = []
    for p in u.get("persons") or ():
        claims.append({"kind": "person", "text": p.get("name", ""),
                       "known": bool(p.get("known"))})
    if u.get("intent"):
        claims.append({"kind": "intent", "text": u["intent"]})
    for e in u.get("events") or ():
        claims.append({"kind": "event", "text": e.get("clause", ""),
                       "actor": e.get("actor", ""), "action": e.get("action", "")})
    for c in u.get("causes") or ():
        claims.append({"kind": "cause", "cause": c.get("cause", ""),
                       "effect": c.get("effect", "")})
    return claims


def compare(a, b) -> dict:
    """比较两段内容：共享/差异二元组（确定性，无模型）。"""
    ga, gb = _bigrams(a), _bigrams(b)
    shared = sorted(ga & gb)
    return {
        "shared": shared,
        "only_a": sorted(ga - gb),
        "only_b": sorted(gb - ga),
        "overlap": round(len(ga & gb) / max(1, min(len(ga), len(gb))), 3),
    }


def predict(history, candidate="") -> dict:
    """预测：candidate 在历史里出现过的模式 → 覆盖率当可信度。

    history 为空 → 返回 confidence=0 的「无从预测」（不是编一个方向）。
    """
    hist = [str(h) for h in (history or ()) if str(h).strip()]
    if not hist:
        return {"prediction": "", "coverage": 0.0, "confidence": 0.0,
                "basis": "no_history"}
    cand = _bigrams(candidate)
    best, best_hits = "", 0
    for h in hist:
        hg = _bigrams(h)
        hits = len(cand & hg) if cand else 0
        if hits > best_hits:
            best, best_hits = h, hits
    coverage = round(best_hits / max(1, len(cand)), 3) if cand and best else 0.0
    return {
        "prediction": best if best_hits else "",
        "coverage": coverage,
        "confidence": min(0.6, coverage),   # 频率预测封顶 0.6：频率≠因果
        "basis": "frequency",
        "samples": len(hist),
    }


def draft(topic, text, *, source_refs=(), evidence_kind="", confidence=0.5,
          stance=None, at=None, jid="", history=()) -> dict:
    """判断草稿：推理的产出**必须**过元认知规则才能成为判断。

    有证据 → 按证据类型定级；没证据 → UNKNOWN（说「记不清」）。
    ``history`` 非空时附一个频率预测线索（只作 basis，不作事实）。
    """
    basis_parts = []
    pred = predict(history) if history else None
    if pred and pred.get("prediction"):
        basis_parts.append("frequency_hint:%s(%.2f)" % (pred["prediction"], pred["confidence"]))
    j = M.make_judgment(text, topic, source_refs=source_refs,
                        evidence_kind=evidence_kind, confidence=confidence,
                        stance=stance, at=at, jid=jid)
    j["basis"] = ";".join(basis_parts)
    return j


# ---------------------------------------------------------------------------
# Mind Engine 扩展（2026-12-07）：演绎 / 归纳 / 因果 三种推理形态
# ---------------------------------------------------------------------------

#: 默认演绎规则库（前件 → 后件，纯数据可替换）。
DEFAULT_RULES = (
    ("是狗", "是动物"),
    ("是动物", "会呼吸"),
    ("下雨", "地湿"),
    ("地湿", "可能滑"),
)


def deduce(premises, rules=DEFAULT_RULES) -> dict:
    """演绎：前件集合 + 规则库 → 前向链式推出的结论。

    确定性：同一组前提任何进程推出同一结论集合。结论只依赖规则，
    规则是数据（宿主可注入自己的规则库）。
    """
    prem = {str(p).strip() for p in (premises or ()) if str(p).strip()}
    derived, changed = set(), True
    while changed:
        changed = False
        for ante, concl in rules or ():
            a, c = str(ante).strip(), str(concl).strip()
            if a in prem and c not in prem and c not in derived:
                derived.add(c)
                changed = True
    return {"premises": sorted(prem), "derived": sorted(derived),
            "valid": True, "method": "forward_chaining"}


def induce(observations) -> dict:
    """归纳：多条观察 → 一般化假设（永远假设口径，不坐实）。

    与 abstraction.generalize 同源的口径但面向推理层：产物是
    ``hypothesis`` + ``confidence`` 封顶（归纳出的规律再多次也
    不自动变定律，对齐休谟口径与蓝图「推测不自动升事实」）。
    """
    from . import abstraction as AB
    hyps = AB.generalize(observations)
    if not hyps:
        return {"hypothesis": "", "support": 0, "confidence": 0.0,
                "method": "induction", "note": "no_pattern"}
    top = hyps[0]
    return {"hypothesis": top["pattern"], "support": top["support"],
            "confidence": top["confidence"], "method": "induction",
            "all_patterns": [h["pattern"] for h in hyps[:5]]}


def causal(cause, effect, *, evidence=None) -> dict:
    """因果推断：相关 ≠ 因果，因果断言必须过证据闸。

    ``evidence`` 为 None/无 source_refs/推测类 → 只落「相关」结论
    （``causal_claim=False``），不许把相关写成因果；有硬证据
    （firsthand/user_confirmed/record）才给 ``causal_claim=True``。
    """
    ev = evidence if isinstance(evidence, dict) else {}
    refs = [str(r).strip() for r in (ev.get("source_refs") or ()) if str(r or "").strip()]
    kind = str(ev.get("kind") or ev.get("evidence_kind") or "").strip()
    hard = bool(refs) and kind in ("firsthand", "user_confirmed", "record")
    return {
        "cause": str(cause or ""), "effect": str(effect or ""),
        "correlation": True,               # 观察到共现/先后 → 相关成立
        "causal_claim": hard,              # 因果断言只认硬证据
        "evidence_kind": kind, "source_refs": refs,
        "note": "" if hard else "相关≠因果：因果断言需 firsthand/user_confirmed/record 证据",
    }


__all__ = ["analyze", "compare", "predict", "draft",
           "deduce", "induce", "causal", "DEFAULT_RULES"]