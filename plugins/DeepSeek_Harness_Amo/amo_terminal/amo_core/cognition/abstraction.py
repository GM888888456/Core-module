# -*- coding: utf-8 -*-
"""Mind Engine · 抽象（2026-12-07，蓝图 B1「03 认知与智能」十二子能力）。

抽象 = 从多次具体观察里提出**一般化假设**（她开始有「模式感」），
但硬规矩与元认知一致：

- 抽象产物是**假设**（hypothesis），不是事实：``support`` 只是实例数，
  confidence 封顶 ``MAX_CONF``（0.5）——再多次观察也不自动坐实；
- support < ``MIN_SUPPORT``（2）的「模式」只算单例线索，标 ``single_case``；
- 人物画像（profile）同理：多次观察 → 画像假设，永远 SPECULATIVE 口径。

纯函数、确定性、不调模型。
"""

from __future__ import annotations

import re

MIN_SUPPORT = 2      # 至少 2 次观察才算「模式」（单例只是线索）
MAX_CONF = 0.5       # 抽象假设可信度封顶（抽象≠坐实）
MAX_INSTANCES = 20   # 每个模式最多携带的实例数（防膨胀）

_SPLIT_RE = re.compile(r"[，。！？、；：\n｜,!?;:]")


def _norm(text) -> str:
    return re.sub(r"\s+", "", str(text or "")).lower()


def _features(text) -> list:
    """一条观察的粗特征：分词后的实片段（二元组口径的简化版）。"""
    t = _norm(text)
    parts = [p for p in _SPLIT_RE.split(t) if p]
    feats = []
    for p in parts:
        feats.append(p)
        if len(p) > 2:
            feats.extend(p[i:i + 2] for i in range(len(p) - 1))
    return feats


def generalize(observations) -> list:
    """多条具体观察 → 一般化假设列表。

    每条观察是一个 dict 或字符串；按共享特征分组，
    support=含该特征的观察数。返回按 support 降序的假设：
    ``{"pattern", "support", "confidence", "single_case", "instances"}``。
    """
    obs = []
    for o in (observations or ()):
        if isinstance(o, dict):
            obs.append((str(o.get("text") or o.get("clause") or ""), o))
        else:
            obs.append((str(o or ""), {}))
    obs = [(t, meta) for t, meta in obs if t.strip()]
    if not obs:
        return []
    # 特征 → 出现它的观察下标
    feat_map = {}
    for idx, (text, _) in enumerate(obs):
        for f in set(_features(text)):
            feat_map.setdefault(f, []).append(idx)
    hypotheses = []
    seen = set()
    for feat, idxs in feat_map.items():
        if len(idxs) < MIN_SUPPORT or feat in seen:
            continue
        seen.add(feat)
        support = len(idxs)
        conf = round(min(MAX_CONF, 0.2 + 0.1 * support), 3)
        hypotheses.append({
            "pattern": feat,
            "support": support,
            "confidence": conf,
            "single_case": False,
            "instances": [obs[i][0][:80] for i in idxs[:MAX_INSTANCES]],
        })
    hypotheses.sort(key=lambda h: (-h["support"], h["pattern"]))
    return hypotheses


def profile(person, observations) -> dict:
    """人物画像假设：多次观察 → 画像（永远假设口径，不坐实）。"""
    hyps = generalize(observations)
    n = len([o for o in (observations or ()) if o])
    top = [h["pattern"] for h in hyps[:5]]
    return {
        "person": str(person or ""),
        "observations": n,
        "traits": top,
        "confidence": round(min(MAX_CONF, 0.1 + 0.05 * n), 3),
        "status": "hypothesis",   # 画像永远是假设，不是结论
        "note": "画像=多次观察的归纳假设，需用户确认或更多证据才能当结论",
    }


__all__ = ["generalize", "profile", "MIN_SUPPORT", "MAX_CONF"]