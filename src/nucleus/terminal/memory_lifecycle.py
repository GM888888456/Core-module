# -*- coding: utf-8 -*-
# [迁移 2026-12-08 方案5.1⑤] 自 Terminal amo_core/memory_lifecycle.py 原样迁入（纯函数、无 astrbot 依赖）。
"""记忆生命周期：遗忘曲线（半衰期衰减）、强化热度、open-loop 保护、退休候选。

抄功能逻辑（非整插件），来源：
- astrbot_plugin_memory_companion/core/memory_lifecycle.py：
  HALF_LIFE_DAYS 分档半衰期、compute_decayed_reinforcement 指数半衰期、
  decay_factor 下限 0.05（「只降排名，不静默删除」）、open-loop（承诺/待办/
  情感债）TTL、apply_lifecycle_score 的新鲜度乘子公式；
- astrbot_plugin_angel_memory/pmemory/memory.py 的 decay()/retirement_policy()：
  「时间衰减只降强度不删」，到期只报 retirement_candidates 候选，删不删由上层定。

适配我们的架构：条目就是 data-platform / 记忆终端返回的 dict（content、
importance、created_at、last_hit_at、hits、durability、tags、metadata、status），
本模块**不碰任何存储**——算完分由调用方决定怎么用（召回排序降权、维护任务报
候选）。纯标准库、无 astrbot 依赖、无第三方依赖，可独立单测。
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping, Optional

# ---------------------------------------------------------------------------
# 半衰期分档（天）：刻骨的永不衰减，日常的 120 天掉一半。
# 原样照搬 memory_companion 的分档；我们的 kv/data-platform 条目没有档时
# 一律按 normal 算。
# ---------------------------------------------------------------------------
HALF_LIFE_DAYS = {
    "ephemeral": 1.0,
    "short": 14.0,
    "normal": 120.0,
    "durable": 730.0,
    "pinned": math.inf,
}

# open-loop（还没兑现的承诺/待办/情感债）默认 TTL：到期才允许淡出。
OPEN_LOOP_DEFAULT_TTL_DAYS = 30.0
OPEN_LOOP_MEMORY_TYPES = frozenset({"open_loop", "promise", "todo_memory", "emotional_debt"})
OPEN_LOOP_TAGS = frozenset({"open_loop", "promise", "todo", "unfinished", "emotional_debt"})
OPEN_LOOP_CLOSED_STATUSES = frozenset({"resolved", "closed", "completed", "cancelled"})

# 这些状态的条目不再可召回（与 memory_companion NON_RETRIEVABLE_STATUSES 一致，
# 并补上我们 mem 库在用的 superseded）。
NON_RETRIEVABLE_STATUSES = frozenset(
    {"superseded", "expired", "archived", "deleted", "quarantined", "inactive"}
)

# 强化热度的默认半衰期与归零阈值（照搬 memory_companion）。
REINFORCEMENT_HEAT_DEFAULT_HALF_LIFE_DAYS = 30.0
REINFORCEMENT_HEAT_ZERO_EPSILON = 0.001

# 衰减下限：再久也不归零，只把排名压下去；归档/过期是维护管线的事。
DECAY_FLOOR = 0.05


def _to_ts(value: Any, now: Optional[float] = None) -> Optional[float]:
    """把 epoch 秒 / ISO 字符串 / datetime 统一成 epoch 秒；认不出返回 None。"""
    if value in (None, "", 0, "0"):
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            ts = float(value)
        except (TypeError, ValueError):
            return None
        return ts if ts > 0 else None
    if isinstance(value, datetime):
        try:
            return value.timestamp()
        except (OverflowError, OSError, ValueError):
            return None
    text = str(value).strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    try:
        return dt.timestamp()
    except (OverflowError, OSError, ValueError):
        return None


def _now_ts(now: Optional[float] = None) -> float:
    return float(now) if now is not None else time.time()


def _field(entry: Any, name: str, default: Any = None) -> Any:
    """dict 键或对象属性都认；metadata 里的同名字段兜底。"""
    if isinstance(entry, Mapping):
        value = entry.get(name, default)
        if value not in (None, ""):
            return value
        metadata = entry.get("metadata")
        if isinstance(metadata, Mapping):
            return metadata.get(name, default)
        return default
    value = getattr(entry, name, default)
    if value not in (None, ""):
        return value
    metadata = getattr(entry, "metadata", None)
    if isinstance(metadata, Mapping):
        return metadata.get(name, default)
    return default


def _clamp(value: Any, default: float = 0.0, low: float = 0.0, high: float = 1.0) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(num):
        return default
    return max(low, min(high, num))


def compute_decayed_reinforcement(
    score: Any,
    *,
    elapsed_days: float,
    half_life_days: float = REINFORCEMENT_HEAT_DEFAULT_HALF_LIFE_DAYS,
    zero_epsilon: float = REINFORCEMENT_HEAT_ZERO_EPSILON,
) -> float:
    """强化分按半衰期指数衰减：每过一个 half_life_days 乘 0.5。

    逐行照搬 memory_companion 的纯函数（多次运行与粗粒度周期收敛到同一半衰期）；
    非法输入一律回 0 或原值，不抛错。
    """
    try:
        raw_base = float(score)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(raw_base) or raw_base <= 0.0:
        return 0.0
    base = min(1.0, raw_base)
    try:
        elapsed = float(elapsed_days)
    except (TypeError, ValueError):
        elapsed = float("nan")
    try:
        half_life = float(half_life_days)
        epsilon = max(0.0, float(zero_epsilon))
    except (TypeError, ValueError):
        return round(base, 6)
    if not math.isfinite(elapsed) or elapsed <= 0.0:
        return 0.0 if base < epsilon else round(base, 6)
    if not math.isfinite(half_life) or half_life <= 0.0:
        return 0.0 if base < epsilon else round(base, 6)
    decayed = base * (0.5 ** (elapsed / half_life))
    if not math.isfinite(decayed) or decayed < epsilon:
        return 0.0
    return round(min(1.0, max(0.0, decayed)), 6)


def durability_of(entry: Any) -> str:
    """条目durability 档：显式字段 / metadata.decay_mode / 标签，认不出按 normal。"""
    value = str(_field(entry, "durability", "") or "").strip().lower()
    if value in HALF_LIFE_DAYS:
        return value
    metadata = _field(entry, "metadata", None)
    if isinstance(metadata, Mapping):
        mode = str(metadata.get("decay_mode") or "").strip().lower()
        if mode == "no_decay":
            return "pinned"
        if mode in {"scar_slow_decay", "creative_milestone", "slow_decay"}:
            return "durable"
    tags = {str(t).strip().lower() for t in (_field(entry, "tags", None) or []) if str(t).strip()}
    if tags & {"pinned", "manual_keep", "never_forget"}:
        return "pinned"
    return "normal"


def half_life_for(durability: str) -> float:
    return HALF_LIFE_DAYS.get(str(durability or "").strip().lower(), HALF_LIFE_DAYS["normal"])


def decay_factor_for(durability: Any, age_days: float, *, floor: float = DECAY_FLOOR) -> float:
    """按半衰期算衰减因子：exp(-ln2 * age / half_life)，夹在 [floor, 1.0]。

    pinned（半衰期 ∞）恒为 1.0；floor 保证「只降排名不静默删除」。
    """
    half_life = half_life_for(durability)
    if math.isinf(half_life):
        return 1.0
    try:
        age = float(age_days)
    except (TypeError, ValueError):
        return 1.0
    if not math.isfinite(age) or age <= 0.0:
        return 1.0
    factor = math.exp(-math.log(2.0) * age / half_life)
    if not math.isfinite(factor):
        return 1.0
    return max(floor, min(1.0, factor))


# ---------------------------------------------------------------------------
# open-loop：没兑现的承诺/待办不该被遗忘曲线磨掉，到期才放行。
# ---------------------------------------------------------------------------

def is_open_loop_candidate(entry: Any) -> bool:
    memory_type = str(_field(entry, "memory_type", "") or _field(entry, "kind", "") or "").strip().lower()
    if memory_type in OPEN_LOOP_MEMORY_TYPES:
        return True
    metadata = _field(entry, "metadata", None)
    if isinstance(metadata, Mapping):
        loops = metadata.get("open_loops")
        if isinstance(loops, list) and any(loops):
            return True
    tags = {str(t).strip().lower() for t in (_field(entry, "tags", None) or []) if str(t).strip()}
    if tags & OPEN_LOOP_TAGS:
        return True
    for key in ("open_loop_weight", "promise_weight", "emotional_debt_weight"):
        try:
            if float(_field(entry, key, 0.0) or 0.0) >= 0.30:
                return True
        except (TypeError, ValueError):
            continue
    return False


def is_open_loop_resolved(entry: Any) -> bool:
    metadata = _field(entry, "metadata", None)
    if isinstance(metadata, Mapping) and str(metadata.get("resolved_at") or "").strip():
        return True
    status = str(
        _field(entry, "open_loop_status", "") or _field(entry, "status", "") or ""
    ).strip().lower()
    return status in OPEN_LOOP_CLOSED_STATUSES


def open_loop_expired(entry: Any, *, now: Optional[float] = None,
                      ttl_days: float = OPEN_LOOP_DEFAULT_TTL_DAYS) -> bool:
    current = _now_ts(now)
    occurred = _to_ts(
        _field(entry, "occurred_at", None)
        or _field(entry, "created_at", None)
        or _field(entry, "updated_at", None),
        current,
    )
    if occurred is None:
        return False
    return (current - occurred) / 86400.0 > float(ttl_days)


# ---------------------------------------------------------------------------
# 归档/清理豁免
# ---------------------------------------------------------------------------

def is_protected_from_retention(*, durability: Any = "", tags: Iterable[Any] | None = None,
                                metadata: Any = None) -> bool:
    """这条记忆能不能被清理掉（归档/过期）。pinned/durable/保护标签/keep_forever 豁免。"""
    if str(durability or "").strip().lower() in {"pinned", "durable"}:
        return True
    tag_set = {str(tag).strip().casefold() for tag in (tags or []) if str(tag).strip()}
    if tag_set & {"manual", "protected", "keep", "no_decay"}:
        return True
    if isinstance(metadata, Mapping):
        tier = str(metadata.get("memory_tier") or "").strip().lower()
        if tier in {"imprint", "important"}:
            return True
        if metadata.get("keep_forever"):
            return True
    return False


# ---------------------------------------------------------------------------
# 生命周期评分
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class LifecycleScore:
    eligible: bool
    reason: str
    decay_factor: float
    salience: float
    reinforcement: float
    salience_is_copy: bool = False


def evaluate_lifecycle(entry: Any, *, now: Optional[float] = None) -> LifecycleScore:
    """给一条记忆算生命周期分：可召回性 + 衰减因子 + salience/强化。

    适配点：我们的条目没有 SessionContext，owner/persona 校验略去；其余判定
    （状态、有效期、open-loop 到期、durability 半衰期、salience 副本标记）
    与 memory_companion 的 evaluate_memory_lifecycle 一致。
    """
    current = _now_ts(now)
    status = str(_field(entry, "validity_status", "") or _field(entry, "status", "") or "active").strip().lower() or "active"
    if status in NON_RETRIEVABLE_STATUSES or status != "active":
        return LifecycleScore(False, "validity=%s" % status, 0.0, 0.0, 0.0)

    valid_from = _to_ts(_field(entry, "valid_from", ""))
    valid_to = _to_ts(_field(entry, "valid_to", ""))
    if valid_from is not None and current < valid_from:
        return LifecycleScore(False, "validity=not_started", 0.0, 0.0, 0.0)
    if valid_to is not None and current >= valid_to:
        return LifecycleScore(False, "validity=expired", 0.0, 0.0, 0.0)
    if is_open_loop_candidate(entry) and not is_open_loop_resolved(entry) \
            and open_loop_expired(entry, now=current):
        return LifecycleScore(False, "validity=open_loop_expired", 0.0, 0.0, 0.0)

    durability = durability_of(entry)
    half_life = half_life_for(durability)
    occurred = _to_ts(
        _field(entry, "occurred_at", None)
        or _field(entry, "last_hit_at", None)
        or _field(entry, "created_at", None),
        current,
    )
    age_days = max(0.0, (current - occurred) / 86400.0) if occurred else 0.0
    decay_factor = 1.0 if math.isinf(half_life) else math.exp(-math.log(2.0) * age_days / half_life)
    # 软衰减只降排名，绝不静默删除；归档/过期归维护管线。
    decay_factor = max(DECAY_FLOOR, min(1.0, decay_factor))

    importance = _clamp(_field(entry, "importance", 0.0), default=0.0)
    raw_salience = _field(entry, "salience", None)
    if raw_salience in (None, ""):
        # 旧行没记过 salience：沿用 importance，但标成副本，避免同一信号加两次。
        salience = importance
        salience_is_copy = True
    else:
        salience = _clamp(raw_salience, default=importance)
        salience_is_copy = False
    reinforcement = _clamp(_field(entry, "reinforcement_score", 0.0), default=0.0)
    return LifecycleScore(
        True,
        "validity=active;durability=%s" % durability,
        decay_factor,
        salience,
        reinforcement,
        salience_is_copy,
    )


def apply_lifecycle_score(base_score: float, lifecycle: LifecycleScore) -> float:
    """把生命周期分叠进召回排序分（公式照搬 memory_companion）。

    时间真的会磨掉一些：半衰期到了约打七折，两三个半衰期后只剩三成左右，
    自然排不进上下文；salience 与 importance 同值时只算一次。
    """
    if not lifecycle.eligible:
        return 0.0
    freshness_multiplier = 0.22 + (0.78 * lifecycle.decay_factor)
    salience_bonus = 0.0 if lifecycle.salience_is_copy else lifecycle.salience * 0.12 * (
        0.35 + 0.65 * lifecycle.decay_factor
    )
    reinforcement_bonus = min(0.12, lifecycle.reinforcement * 0.12)
    try:
        base = float(base_score)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, (base * freshness_multiplier) + salience_bonus + reinforcement_bonus)


def decay_multiplier_for(entry: Any, *, now: Optional[float] = None) -> float:
    """便捷乘子：召回排序里直接 importance *= decay_multiplier_for(entry)。

    与 apply_lifecycle_score 的新鲜度乘子同源（0.22 + 0.78 * decay_factor），
    但只做「降权」这一件事，不带 salience/强化加分，适合没有完整评分链的调用方。
    """
    score = evaluate_lifecycle(entry, now=now)
    if not score.eligible:
        return DECAY_FLOOR
    return 0.22 + (0.78 * score.decay_factor)


def apply_decay_to_importance(importance: Any, created_at: Any, *, durability: Any = "",
                              now: Optional[float] = None,
                              metadata: Any = None) -> float:
    """wiring 专用：把「老记忆的重要性」按遗忘曲线软化，只降不升。

    给 memory_ops._normalize_memories 这类只有 {importance, created_at} 的
    轻量行用；认不出时间就原样返回（fail-open）。
    """
    try:
        base = float(importance)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(base) or base <= 0.0:
        return 0.0
    ts = _to_ts(created_at, _now_ts(now))
    if ts is None:
        return base
    current = _now_ts(now)
    age_days = max(0.0, (current - ts) / 86400.0)
    factor = decay_factor_for(durability or "normal", age_days)
    return round(base * (0.22 + (0.78 * factor)), 6)


def retirement_candidates(entries: Iterable[Any], *, now: Optional[float] = None,
                          threshold: float = 0.15) -> list:
    """维护任务用：衰减后 salience 低于阈值的条目列为「退休候选」。

    只报候选、不动手删（angel_memory decay() 的「只降强度不删」口径）；
    受保护（pinned/durable/保护标签）与 open-loop 未到期的一律不进候选。
    """
    current = _now_ts(now)
    out = []
    for entry in entries or []:
        try:
            durability = durability_of(entry)
            if is_protected_from_retention(
                durability=durability,
                tags=_field(entry, "tags", None),
                metadata=_field(entry, "metadata", None),
            ):
                continue
            if is_open_loop_candidate(entry) and not is_open_loop_resolved(entry):
                continue
            occurred = _to_ts(
                _field(entry, "occurred_at", None)
                or _field(entry, "created_at", None),
                current,
            )
            if occurred is None:
                continue
            age_days = max(0.0, (current - occurred) / 86400.0)
            factor = decay_factor_for(durability, age_days)
            salience = _clamp(_field(entry, "importance", 0.0), default=0.0) * factor
            if salience < threshold:
                out.append(entry)
        except Exception:  # noqa: BLE001  维护管线不因一条坏数据中断
            continue
    return out


__all__ = [
    "HALF_LIFE_DAYS",
    "DECAY_FLOOR",
    "OPEN_LOOP_DEFAULT_TTL_DAYS",
    "REINFORCEMENT_HEAT_DEFAULT_HALF_LIFE_DAYS",
    "NON_RETRIEVABLE_STATUSES",
    "LifecycleScore",
    "compute_decayed_reinforcement",
    "decay_factor_for",
    "decay_multiplier_for",
    "apply_decay_to_importance",
    "apply_lifecycle_score",
    "durability_of",
    "half_life_for",
    "evaluate_lifecycle",
    "is_open_loop_candidate",
    "is_open_loop_resolved",
    "open_loop_expired",
    "is_protected_from_retention",
    "retirement_candidates",
]