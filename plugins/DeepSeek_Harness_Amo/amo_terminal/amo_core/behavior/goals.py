# -*- coding: utf-8 -*-
"""目标驱动系统（插件侧）2026-12-07（蓝图⑤，系统 05）。

现状缺口：ticker 是 115K 心跳、**定时自问**，不是目标驱动。本模块补
「目标」这一层：

- Goal：四层时间尺度（LONG/MID/SHORT/IMMEDIATE）× 八来源 × 九属性
  （来源/期限/优先级/成本/成功条件/依赖/授权/状态/失败原因+复盘）；
- 状态机与数据平台 ``amo_data.goals`` 同构（FORMED→PLANNED→ACTING→
  ACHIEVED|FAILED|ABANDONED→REVIEWED；允许 取消/延期/修改/放弃）；
- GoalDriver：活跃目标 → Opportunity（进既有 OpportunityBus/BehaviorJudge
  统一裁决，八层优先级保留），motivation intention → goal 升级，
  DROP 的意愿只产生原因（ABANDONED+failure_reason），不产生行动；
- 值不值得判断（worth_forming）：规则先行，模型可后判。

平台持久化走 ``amo_core.autonomy.client``（fail-open）；本模块自身
不依赖网络，纯内存可测。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from . import priority
from .opportunity import Opportunity

# ---------------------------------------------------------------------------
# 枚举（与数据平台 amo_data/goals.py 保持一致）
# ---------------------------------------------------------------------------

HORIZONS = ("LONG", "MID", "SHORT", "IMMEDIATE")

GOAL_SOURCES = (
    "USER_TASK",      # 用户任务
    "PROMISE",        # 承诺（联动 commitments）
    "PROBLEM_FOUND",  # 发现问题
    "INTEREST",       # 兴趣（drives.novelty）
    "DERIVED",        # 衍生（goals.dependencies）
    "RELATION",       # 关系（social_need）
    "REVIEW",         # 复查（反思产物）
    "ACCIDENT",       # 意外（事件驱动）
)

AUTHORIZATIONS = ("NONE", "PENDING", "GRANTED", "DENIED")

GOAL_STATUSES = (
    "FORMED", "PLANNED", "ACTING",
    "ACHIEVED", "FAILED", "ABANDONED", "CANCELLED", "DEFERRED", "REVIEWED",
)

TRANSITIONS: dict[str, tuple] = {
    "FORMED": ("PLANNED", "DEFERRED", "CANCELLED", "ABANDONED"),
    "PLANNED": ("ACTING", "FORMED", "DEFERRED", "CANCELLED", "ABANDONED"),
    "ACTING": ("ACHIEVED", "FAILED", "DEFERRED", "CANCELLED", "ABANDONED"),
    "DEFERRED": ("FORMED", "PLANNED", "CANCELLED", "ABANDONED"),
    "ACHIEVED": ("REVIEWED",),
    "FAILED": ("REVIEWED",),
    "ABANDONED": ("REVIEWED",),
    "CANCELLED": ("REVIEWED",),
    "REVIEWED": (),
}

REQUIRES_REASON = ("FAILED", "ABANDONED", "CANCELLED")

OPEN_STATUSES = ("FORMED", "PLANNED", "ACTING", "DEFERRED")

#: 修改操作允许动的字段（状态迁移走 transition，不走 modify）。
MODIFIABLE_FIELDS = (
    "title", "horizon", "priority", "deadline", "cost_estimate",
    "success_criteria", "dependencies", "authorization",
)


class GoalError(ValueError):
    """状态机/属性校验失败（与平台 GoalValidationError 同语义）。"""


@dataclass
class Goal:
    """一个目标 = 九属性 + 身份字段。

    九属性：source / deadline / priority / cost_estimate / success_criteria /
    dependencies / authorization / status / failure_reason(+review 复盘)。
    """

    title: str
    source: str = "USER_TASK"
    horizon: str = "SHORT"
    status: str = "FORMED"
    priority: int = 3
    deadline: float | None = None
    cost_estimate: str = ""
    success_criteria: str = ""
    dependencies: list = field(default_factory=list)
    authorization: str = "NONE"
    failure_reason: str = ""
    review: str = ""
    deferred_until: float | None = None
    id: str = ""
    owner: str = ""
    created_at: float = 0.0
    updated_at: float = 0.0

    def __post_init__(self):
        now = time.time()
        self.source = str(self.source or "USER_TASK").upper()
        self.horizon = str(self.horizon or "SHORT").upper()
        self.status = str(self.status or "FORMED").upper()
        self.authorization = str(self.authorization or "NONE").upper()
        if self.source not in GOAL_SOURCES:
            raise GoalError(f"unknown goal source: {self.source}")
        if self.horizon not in HORIZONS:
            raise GoalError(f"unknown horizon: {self.horizon}")
        if self.status not in GOAL_STATUSES:
            raise GoalError(f"unknown status: {self.status}")
        if self.authorization not in AUTHORIZATIONS:
            raise GoalError(f"unknown authorization: {self.authorization}")
        try:
            self.priority = max(1, min(5, int(self.priority)))
        except (TypeError, ValueError):
            self.priority = 3
        if not str(self.title or "").strip():
            raise GoalError("goal title is required")
        if not self.id:
            self.id = "goal_%s" % format(now, ".6f").replace(".", "")
        if not self.created_at:
            self.created_at = now
        self.updated_at = self.updated_at or now
        if self.status in REQUIRES_REASON and not str(self.failure_reason or "").strip():
            raise GoalError(f"status {self.status} requires failure_reason")

    # --- 状态机 ------------------------------------------------------------

    def can(self, to_status: str) -> bool:
        return to_status in TRANSITIONS.get(self.status, ())

    def transition(self, to_status: str, *, failure_reason: str = "",
                   review: str = "", deferred_until: float | None = None,
                   now: float | None = None) -> "Goal":
        """就地迁移状态；非法迁移/缺失败原因 → GoalError。"""
        to_status = str(to_status or "").upper()
        if to_status not in GOAL_STATUSES:
            raise GoalError(f"unknown target status: {to_status}")
        if not self.can(to_status):
            raise GoalError(
                f"illegal transition {self.status} → {to_status}")
        if to_status in REQUIRES_REASON and not str(failure_reason or "").strip():
            raise GoalError(f"transition to {to_status} requires failure_reason")
        self.status = to_status
        if failure_reason:
            self.failure_reason = str(failure_reason)
        if review:
            self.review = str(review)
        if to_status == "DEFERRED":
            self.deferred_until = deferred_until
        elif self.status in ("FORMED", "PLANNED"):
            self.deferred_until = None
        self.updated_at = float(now if now is not None else time.time())
        return self

    def modify(self, **changes) -> "Goal":
        """修改操作：只接受 MODIFIABLE_FIELDS。"""
        unknown = [k for k in changes if k not in MODIFIABLE_FIELDS]
        if unknown:
            raise GoalError(f"fields not modifiable: {unknown}")
        for key in MODIFIABLE_FIELDS:
            if key in changes and changes[key] is not None:
                setattr(self, key, changes[key])
        self.updated_at = time.time()
        return self

    # --- 序列化 ------------------------------------------------------------

    @classmethod
    def from_dict(cls, data: dict) -> "Goal":
        data = dict(data or {})
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in data.items() if k in known})

    def to_dict(self) -> dict:
        return {
            "id": self.id, "owner": self.owner, "title": self.title,
            "source": self.source, "horizon": self.horizon,
            "status": self.status, "priority": self.priority,
            "deadline": self.deadline, "cost_estimate": self.cost_estimate,
            "success_criteria": self.success_criteria,
            "dependencies": list(self.dependencies or []),
            "authorization": self.authorization,
            "failure_reason": self.failure_reason, "review": self.review,
            "deferred_until": self.deferred_until,
            "created_at": self.created_at, "updated_at": self.updated_at,
        }

    def is_open(self) -> bool:
        return self.status in OPEN_STATUSES


# ---------------------------------------------------------------------------
# 目标 → 机会（进既有裁决链，不另立通道）
# ---------------------------------------------------------------------------

#: 来源 → 八层优先级映射。用户任务/承诺高于普通主动行为；
#: 其余目标按「主动」层（5）参与统一排序，对话层（1/2）永不被抢。
SOURCE_TIER = {
    "USER_TASK": priority.TIER_CURRENT,   # 4 正在做的事（用户在等的任务）
    "PROMISE": priority.TIER_CARE,        # 3 重要情绪/关系事件（承诺=信任）
    "PROBLEM_FOUND": priority.TIER_PROACTIVE,
    "INTEREST": priority.TIER_PROACTIVE,
    "DERIVED": priority.TIER_PROACTIVE,
    "RELATION": priority.TIER_PROACTIVE,
    "REVIEW": priority.TIER_PROACTIVE,
    "ACCIDENT": priority.TIER_PROACTIVE,
}


def tier_of_goal(goal: Goal) -> int:
    tier = SOURCE_TIER.get(goal.source, priority.TIER_PROACTIVE)
    if goal.horizon == "IMMEDIATE":
        tier = max(3, tier - 1)  # 即时目标上浮一层（不低于关系层）
    return tier


def goal_to_opportunity(goal: Goal, *, now: float | None = None,
                        energy: float | None = None) -> Opportunity | None:
    """把活跃目标变成一条机会；非活跃/过期延期 → None（不产生行动）。

    目标只产生「现在是个做事的时机」，做不做仍由 BehaviorJudge 裁决。
    """
    if not goal.is_open():
        return None
    if goal.status == "DEFERRED" and goal.deferred_until:
        try:
            if float(now or time.time()) < float(goal.deferred_until):
                return None  # 延期未到，不打扰
        except (TypeError, ValueError):
            pass
    score = 0.4 + 0.1 * goal.priority  # 1..5 → 0.5..0.9
    if goal.deadline:
        try:
            left = float(goal.deadline) - float(now or time.time())
            if 0 <= left <= 3600:
                score += 0.08  # 一小时内到期：轻微加成
        except (TypeError, ValueError):
            pass
    if energy is not None:
        try:
            cost = float(goal.cost_estimate or 0)
            if cost and float(energy) < cost:
                score -= 0.15  # 精力不够做贵目标：降权而非禁止
        except (TypeError, ValueError):
            pass
    score = max(0.05, min(1.0, score))
    return Opportunity(
        kind="goal",
        score=score,
        source="goal_driver",
        reason="目标驱动：%s（%s·%s）" % (goal.title, goal.source, goal.horizon),
        tier=tier_of_goal(goal),
        payload={
            "goal_id": goal.id,
            "goal_title": goal.title,
            "goal_source": goal.source,
            "goal_horizon": goal.horizon,
            "success_criteria": goal.success_criteria,
            "cost_estimate": goal.cost_estimate,
            "authorization": goal.authorization,
            "relevance": 0.9 if goal.source in ("USER_TASK", "PROMISE") else 0.6,
        },
        created_at=float(now or time.time()),
        key="goal|%s" % goal.id,
    )


# ---------------------------------------------------------------------------
# GoalDriver：目标池 + 值不值得 + motivation 升级
# ---------------------------------------------------------------------------


class GoalDriver:
    """目标驱动核心：目标池、机会生成、动机升级、值不值得判断。

    ``on_sync`` 回调（可选）用于把本地变更 fail-open 地同步到数据平台
    （``POST /v1/goals`` 等），平台不可达不阻断本地生活模拟。
    """

    def __init__(self, *, clock=None, on_sync: Callable[[str, dict], Any] | None = None):
        self._clock = clock or time.time
        self.goals: dict[str, Goal] = {}
        self.on_sync = on_sync
        self.trace: list[dict] = []  # 决策留痕（裁决可解释）

    # --- 池管理 -------------------------------------------------------------

    def upsert(self, goal: Goal | dict) -> Goal:
        if isinstance(goal, dict):
            goal = Goal.from_dict(goal)
        self.goals[goal.id] = goal
        self._sync("upsert", goal.to_dict())
        return goal

    def get(self, goal_id: str) -> Goal | None:
        return self.goals.get(str(goal_id))

    def open_goals(self) -> list[Goal]:
        out = [g for g in self.goals.values() if g.is_open()]
        out.sort(key=lambda g: (-g.priority, g.deadline or float("inf")))
        return out

    def sync_many(self, items: Iterable[dict]) -> int:
        n = 0
        for item in items or []:
            try:
                goal = Goal.from_dict(item)
            except GoalError:
                continue
            self.goals[goal.id] = goal
            n += 1
        return n

    # --- 生命周期操作（取消/延期/修改/放弃 全允许） -------------------------

    def cancel(self, goal_id: str, reason: str) -> Goal | None:
        return self._transition(goal_id, "CANCELLED", failure_reason=reason)

    def abandon(self, goal_id: str, reason: str) -> Goal | None:
        return self._transition(goal_id, "ABANDONED", failure_reason=reason)

    def defer(self, goal_id: str, until: float | None) -> Goal | None:
        return self._transition(goal_id, "DEFERRED", deferred_until=until)

    def modify(self, goal_id: str, **changes) -> Goal | None:
        goal = self.goals.get(str(goal_id))
        if goal is None:
            return None
        goal.modify(**changes)
        self._sync("modify", goal.to_dict())
        return goal

    def record_outcome(self, goal_id: str, ok: bool, *,
                       review: str = "", failure_reason: str = "") -> Goal | None:
        goal = self.goals.get(str(goal_id))
        if goal is None:
            return None
        if ok:
            goal.transition("ACHIEVED", review=review)
        else:
            if not str(failure_reason or "").strip():
                raise GoalError("failed goal requires failure_reason")
            goal.transition("FAILED", failure_reason=failure_reason, review=review)
        self._sync("outcome", goal.to_dict())
        return goal

    def _transition(self, goal_id: str, to_status: str, **kwargs) -> Goal | None:
        goal = self.goals.get(str(goal_id))
        if goal is None:
            return None
        goal.transition(to_status, **kwargs)
        self._sync("transition", goal.to_dict())
        return goal

    # --- 机会生成 -------------------------------------------------------------

    def opportunities(self, *, now: float | None = None,
                      energy: float | None = None) -> list[Opportunity]:
        """活跃目标 → 机会列表（进 OpportunityBus 统一排序裁决）。"""
        now = float(now if now is not None else self._clock())
        out = []
        for goal in self.open_goals():
            opp = goal_to_opportunity(goal, now=now, energy=energy)
            if opp is not None:
                out.append(opp)
        return out

    # --- motivation → goal 升级（蓝图⑤：motivation.intend 是目标生成器之一） ---

    def promote_motivation(self, intention: dict, *,
                           source: str = "USER_TASK") -> Goal | None:
        """把一条 motivation intention 升级成 goal。

        intention 的 decision=DROP 时**只产生原因**（ABANDONED + reason），
        不产生行动机会——motivation 既有语义回归。
        """
        intention = dict(intention or {})
        label = str(intention.get("label") or intention.get("title") or "").strip()
        if not label:
            return None
        decision = str(intention.get("decision") or "").upper()
        evaluation = intention.get("evaluation") or {}
        reason = str(evaluation.get("plan_change_reason")
                     or intention.get("reason") or "").strip()
        goal = Goal(
            title=label,
            source=source if source in GOAL_SOURCES else "USER_TASK",
            horizon=str(intention.get("horizon") or "SHORT").upper(),
            status="FORMED",
            priority=int(intention.get("priority") or 3),
            cost_estimate=str(intention.get("cost") or ""),
            success_criteria=str(intention.get("success_criteria") or ""),
            dependencies=list(intention.get("dependencies") or []),
            authorization=str(intention.get("authorization") or "NONE").upper(),
        )
        self.goals[goal.id] = goal
        if decision == "DROP":
            goal.transition("ABANDONED",
                            failure_reason=reason or "motivation DROP：只产生原因，不产生行动")
            self._log("motivation_drop", goal.id, goal.failure_reason)
        self._sync("promote", goal.to_dict())
        return goal

    # --- 值不值得（规则先行；模型只做事后复核，不进热路径） -------------------

    def worth_forming(self, need: dict, *, energy: float | None = None,
                      active_limit: int = 6) -> tuple[bool, str]:
        """判断「这个需求值不值得形成目标」。

        规则（不调模型）：
        - 已有同等活跃目标（同 title/source）→ 不值得（去重）；
        - 开放目标已达上限且本目标优先级不更高 → 不值得（注意力预算）；
        - 无期限、无成功条件、低优先级、且精力不足 → 不值得；
        - 其余 → 值得。
        返回 (worth, reason)。
        """
        need = dict(need or {})
        title = str(need.get("title") or need.get("kind") or "").strip()
        source = str(need.get("source") or "PROBLEM_FOUND").upper()
        if source not in GOAL_SOURCES:
            source = "PROBLEM_FOUND"
        priority_need = int(need.get("priority") or 3)
        if not title:
            return False, "无标题需求不形成目标"
        for goal in self.goals.values():
            if goal.is_open() and goal.title == title and goal.source == source:
                return False, "已有同等活跃目标（去重）"
        opens = [g for g in self.goals.values() if g.is_open()]
        if len(opens) >= max(1, active_limit) and priority_need <= min(
                g.priority for g in opens):
            return False, "开放目标已达上限且优先级不更高（注意力预算）"
        has_deadline = bool(need.get("deadline"))
        has_criteria = bool(str(need.get("success_criteria") or "").strip())
        if not has_deadline and not has_criteria and priority_need <= 2:
            if energy is not None:
                try:
                    if float(energy) < 0.3:
                        return False, "低价值需求且精力不足"
                except (TypeError, ValueError):
                    pass
            else:
                return False, "低价值需求（无期限/无成功条件/低优先级）"
        return True, "值得形成目标（%s·%s）" % (source, title)

    # --- 内部 ----------------------------------------------------------------

    def _sync(self, op: str, payload: dict) -> None:
        if self.on_sync is None:
            return
        try:
            self.on_sync(op, payload)
        except Exception:
            pass  # fail-open：平台同步失败不阻断本地

    def _log(self, event: str, goal_id: str, reason: str = "") -> None:
        self.trace.append({"event": event, "goal_id": goal_id,
                           "reason": reason, "at": self._clock()})
        del self.trace[:-64]


__all__ = [
    "Goal", "GoalDriver", "GoalError", "GOAL_SOURCES", "HORIZONS",
    "AUTHORIZATIONS", "GOAL_STATUSES", "TRANSITIONS", "REQUIRES_REASON",
    "OPEN_STATUSES", "MODIFIABLE_FIELDS", "SOURCE_TIER", "tier_of_goal",
    "goal_to_opportunity",
]