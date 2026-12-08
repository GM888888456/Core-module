# -*- coding: utf-8 -*-
"""Memory Lifecycle 服务（方案 5.1 ⑤）：分级/衰减/强化/承诺保护/退休候选。

把 Terminal 的 memory_tiers + memory_lifecycle 收成一个可注入服务：

- 分档：imprint / important / normal（词表 + 人工档护栏，classify 入口）；
- 衰减：**只影响检索权重**（retrieval_weight），原始证据永不因此删除
  ——本服务没有 delete/archive API，删除是维护管线（data 平台 jobs）的事；
- 强化：命中/复盘 → heat 上升，按半衰期冷却（reinforce）；
- 承诺保护：open-loop（未兑现承诺/待办）在 TTL 内免衰减（promise_guard）；
- 退休候选：retirement_candidates 只**报**候选，动不动手由调用方定。
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Mapping, Optional

from . import memory_lifecycle as _lc
from . import memory_tiers as _tiers


@dataclass
class RetrievalScore:
    """检索侧打分结果：只用于排序降权，不触碰原文。"""

    memory_id: Any
    base_score: float
    decay_factor: float
    tier: str
    final_score: float
    retired_candidate: bool
    promise_protected: bool

    def to_dict(self) -> Dict[str, Any]:
        return {
            "memory_id": self.memory_id,
            "base_score": round(self.base_score, 4),
            "decay_factor": round(self.decay_factor, 4),
            "tier": self.tier,
            "final_score": round(self.final_score, 4),
            "retired_candidate": self.retired_candidate,
            "promise_protected": self.promise_protected,
        }


class MemoryLifecycle:
    """注入式 Memory Lifecycle。不持有存储、不提供删除接口。

    - ``classify_entry(entry)``：写入漏斗定档（只升不降）；
    - ``retrieval_weight(entry, base_score)``：召回排序权重
      （importance × 新鲜度乘子 × 档位加成；承诺未兑现不衰减）；
    - ``reinforce(entry)``：强化热度（返回更新后的 dict，由调用方写回）；
    - ``retirement_candidates(entries)``：退休候选报告（只报不删）。
    """

    def __init__(self, *, now: Optional[float] = None):
        self._now = now or time.time

    # -- 分档 ---------------------------------------------------------------
    def classify_entry(self, entry: Mapping[str, Any]) -> str:
        """给条目定档并就地写 metadata.memory_tier（Terminal apply_tier_to_entry）。"""
        if not isinstance(entry, dict):
            return _tiers.TIER_NORMAL
        return _tiers.apply_tier_to_entry(entry)

    def tier_of(self, entry: Mapping[str, Any]) -> str:
        return _tiers.tier_of(entry)

    # -- 检索权重（衰减只影响这里） ------------------------------------------
    def retrieval_weight(
        self,
        entry: Mapping[str, Any],
        base_score: Optional[float] = None,
    ) -> RetrievalScore:
        """召回排序权重。承诺保护：open-loop 未到期 → decay_factor 恒 1.0。"""
        now = self._now()
        try:
            score = _lc.evaluate_lifecycle(entry, now=now)
        except Exception:
            score = None
        tier = self.tier_of(entry)
        protected = self.promise_guard(entry, now=now)
        base = float(base_score if base_score is not None else _entry_importance(entry))
        if score is not None and not protected:
            final = _lc.apply_lifecycle_score(base, score)
            decay = score.decay_factor
        else:
            final = base
            decay = 1.0
        # 档位加成：imprint 排序永远靠前（与 _recall 的 tier 降序渲染同源）
        tier_boost = {"imprint": 1.5, "important": 1.2, "normal": 1.0}.get(tier, 1.0)
        # 退休候选两条路：① 生命周期判不可召回（如 open-loop 超 TTL）；
        # ② 维护管线口径（低 salience 且不受保护）。都只报候选，不删原文。
        retired = bool(score is not None and not score.eligible) or \
            _lc_is_retirement_candidate(entry, now=now)
        return RetrievalScore(
            memory_id=entry.get("id") if isinstance(entry, Mapping) else None,
            base_score=base,
            decay_factor=decay,
            tier=tier,
            final_score=final * tier_boost,
            retired_candidate=retired,
            promise_protected=bool(protected),
        )

    def rank(self, entries: Iterable[Mapping[str, Any]]) -> List[RetrievalScore]:
        """一批条目的排序结果（降序）。"""
        scored = [self.retrieval_weight(e) for e in entries or []]
        return sorted(scored, key=lambda s: -s.final_score)

    # -- 强化 -----------------------------------------------------------------
    def reinforce(self, entry: Dict[str, Any], *, heat: float = 0.3) -> Dict[str, Any]:
        """命中/复盘强化：热度上升 + last_hit_at 刷新（返回新 dict，调用方写回）。"""
        out = dict(entry)
        try:
            cur = float(out.get("reinforcement_heat") or 0.0)
        except (TypeError, ValueError):
            cur = 0.0
        out["reinforcement_heat"] = min(1.0, cur + float(heat))
        out["last_hit_at"] = self._now()
        hits = out.get("hits")
        try:
            out["hits"] = int(hits or 0) + 1
        except (TypeError, ValueError):
            out["hits"] = 1
        return out

    # -- 承诺保护 ---------------------------------------------------------------
    def promise_guard(self, entry: Mapping[str, Any], *, now: Optional[float] = None) -> bool:
        """True = 这条是未兑现的承诺/待办，衰减暂停（到期才放行淡出）。"""
        try:
            if _lc.is_open_loop_resolved(entry):
                return False
            if not _lc.is_open_loop_candidate(entry):
                return False
            return not _lc.open_loop_expired(entry, now=now or self._now())
        except Exception:
            return False

    # -- 退休候选（只报不删） ------------------------------------------------------
    def retirement_candidates(self, entries: Iterable[Mapping[str, Any]]) -> List[Dict[str, Any]]:
        try:
            return _lc.retirement_candidates(entries, now=self._now())
        except TypeError:
            return _lc.retirement_candidates(list(entries))

    def audit(self, entries: Iterable[Mapping[str, Any]]) -> Dict[str, Any]:
        """生命周期巡检摘要：各档数量、承诺保护数、退休候选数（不删除任何东西）。"""
        rows = list(entries or [])
        tier_count: Dict[str, int] = {}
        protected = 0
        for e in rows:
            t = self.tier_of(e)
            tier_count[t] = tier_count.get(t, 0) + 1
            if self.promise_guard(e):
                protected += 1
        candidates = self.retirement_candidates(rows)
        return {
            "total": len(rows),
            "tiers": tier_count,
            "promise_protected": protected,
            "retirement_candidates": len(candidates),
            "note": "衰减只影响检索权重；原始证据保留，删除由维护管线决定",
        }


def _entry_importance(entry: Mapping[str, Any]) -> float:
    try:
        return float(entry.get("importance") or 0.5)
    except (TypeError, ValueError):
        return 0.5


def _lc_is_retirement_candidate(entry: Mapping[str, Any], *, now: float) -> bool:
    try:
        cands = _lc.retirement_candidates([entry], now=now)
        return bool(cands)
    except Exception:
        return False