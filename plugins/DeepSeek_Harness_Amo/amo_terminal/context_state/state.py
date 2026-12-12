# -*- coding: utf-8 -*-
"""
context_state.state
~~~~~~~~~~~~~~~~~~~
短生命周期 Working Memory 与当前状态定义。
包含三态物理隔离（已发生/当前/未来）、状态有效期(TTL)衰减、
来源可信度（user_explicit/bot_commitment/inferred/unknown）、
责任关系四档模型（明确/提议/玩笑/未知）、未完成任务与去重归档机制。
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from typing import Dict, List, Optional, Any

BEIJING_TZ = timezone(timedelta(hours=8))


def get_now() -> datetime:
    return datetime.now(BEIJING_TZ)


@dataclass
class ContextMeta:
    """元数据：严格区分来源、时间戳、可信度与生效状态"""
    source: str = "unknown"          # "user_explicit", "bot_commitment", "inferred", "unknown"
    confidence: float = 0.5          # 0.0 ~ 1.0 (user_explicit / bot_commitment 为 1.0)
    created_at: datetime = field(default_factory=get_now)
    updated_at: datetime = field(default_factory=get_now)
    status: str = "active"           # "active", "completed", "superseded", "expired"

    def update_confidence(self, new_source: str, new_conf: float):
        # 约束 3: inferred 永远不能自动升级为 user_explicit 或 bot_commitment
        if self.source == "inferred" and new_source in ("user_explicit", "bot_commitment"):
            # 只有用户自身明确表达或机器人显式承诺的新输入才能覆盖
            self.source = new_source
            self.confidence = min(1.0, max(0.0, new_conf))
        elif new_source == "inferred" and self.source in ("user_explicit", "bot_commitment"):
            # 禁止将确凿的事实降级或覆盖成推断
            return
        else:
            self.source = new_source
            self.confidence = min(1.0, max(0.0, new_conf))
        self.updated_at = get_now()


@dataclass
class PastEvent:
    """已发生事件：如饮食、已完成工作、起床。绝对禁止向当前推导饥饿或向未来推导吃饭义务"""
    event_type: str                  # 如 "meal", "sleep", "wake", "commute", "work", "task_done"
    event_time: datetime
    description: str
    meta: ContextMeta = field(default_factory=ContextMeta)
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "type": self.event_type,
            "time": self.event_time.isoformat(),
            "description": self.description,
            "source": self.meta.source,
            "confidence": self.meta.confidence,
            "status": self.meta.status,
            "details": self.details,
        }


@dataclass
class FuturePlan:
    """未来计划与约定：如约定晚上看电影、约好明天上线。支持修改、被新计划取代(superseded)"""
    plan_id: str
    plan_type: str                   # 如 "appointment", "schedule", "reminder"
    target_time: Optional[datetime]
    description: str
    initiator: str = "user"          # "user", "bot", "mutual"
    meta: ContextMeta = field(default_factory=ContextMeta)
    details: Dict[str, Any] = field(default_factory=dict)

    def mark_superseded(self, reason: str = ""):
        self.meta.status = "superseded"
        self.meta.updated_at = get_now()
        if reason:
            self.details["superseded_reason"] = reason


@dataclass
class CommitmentEntry:
    """责任关系模型（四档划分）：明确约定、临时提议、玩笑、未知"""
    commitment_id: str
    kind: str                        # "explicit_agreement", "tentative_proposal", "playful_joke", "unknown"
    initiator: str                   # "user", "bot", "other"
    beneficiary: str                 # "user", "bot", "all"
    obligation_action: str           # 如 "treat_meal"(请客), "help_code", "call"
    description: str
    meta: ContextMeta = field(default_factory=ContextMeta)
    details: Dict[str, Any] = field(default_factory=dict)

    def is_active(self) -> bool:
        return self.meta.status == "active"


@dataclass
class PendingTask:
    """重要未完成事项与待办：即使话题切换，也必须在上下文降权保留"""
    task_id: str
    topic: str
    description: str
    initiator: str = "user"
    meta: ContextMeta = field(default_factory=ContextMeta)
    details: Dict[str, Any] = field(default_factory=dict)


@dataclass
class UserState:
    """用户当前瞬时状态（带 TTL 自然衰减）"""
    activity: str = "unknown"        # "working", "resting", "sleeping", "eating", "commuting", "free", "unknown"
    availability: str = "available"  # "busy", "available", "dnd", "away", "unknown"
    activity_desc: str = ""
    since: Optional[datetime] = None
    expected_until: Optional[datetime] = None
    ttl_seconds: int = 8 * 3600      # 默认持续 8 小时衰减
    meta: ContextMeta = field(default_factory=lambda: ContextMeta(source="unknown", confidence=0.0))

    def is_expired(self, now: Optional[datetime] = None) -> bool:
        if not self.since:
            return False
        now = now or get_now()
        elapsed = (now - self.since).total_seconds()
        return elapsed > self.ttl_seconds

    def decay_if_needed(self, now: Optional[datetime] = None) -> None:
        """超时状态衰减：避免昨天上班今天还认为在上班"""
        if self.is_expired(now):
            self.activity = "unknown"
            self.availability = "available"
            self.activity_desc = "状态已过期，降权为闲暇/未知"
            self.since = None
            self.expected_until = None
            self.meta.status = "expired"


@dataclass
class ConversationState:
    """话题追踪器：支持话题平滑降权而不直接删除"""
    current_topic: str = "daily_life"
    background_topics: List[Dict[str, Any]] = field(default_factory=list) # 降权的历史话题及其重要上下文
    last_user_message_at: Optional[datetime] = None
    last_bot_reply_at: Optional[datetime] = None
    # 连续补充消息聚合缓存（用户在短时间内连续发 2~3 条消息）
    pending_multi_parts: List[Dict[str, Any]] = field(default_factory=list)
    multi_part_deadline: float = 0.0

    def switch_topic(self, new_topic: str, now: Optional[datetime] = None):
        if not new_topic or new_topic == self.current_topic:
            return
        now = now or get_now()
        # 将旧话题压入 background_topics 并降权
        self.background_topics.append({
            "topic": self.current_topic,
            "switched_at": now.isoformat(),
            "weight": 0.4
        })
        if len(self.background_topics) > 5:
            self.background_topics.pop(0)
        self.current_topic = new_topic


@dataclass
class GroupTopology:
    """群聊拓扑结构保真：发言人、接收对象、@、引用"""
    speaker: str = ""
    speaker_id: str = ""
    target_user: str = ""
    target_user_id: str = ""
    has_reply: bool = False
    reply_snippet: str = ""
    is_to_amo: bool = False
    is_two_users_chatting: bool = False # 两个人互聊，完全与 Amo 无关


class CurrentState:
    """每个会话/用户的短期工作记忆容器（含去重、归档与保留机制）"""

    def __init__(self, user_id: str):
        self.user_id = user_id
        self.user = UserState()
        self.conversation = ConversationState()
        self.group_topology = GroupTopology()

        # 三态独立存储
        self.past_events: List[PastEvent] = []
        self.future_plans: List[FuturePlan] = []
        self.commitments: List[CommitmentEntry] = []
        self.pending_tasks: List[PendingTask] = []

        # 归档与保留容量上限
        self.max_past_events: int = 15
        self.max_future_plans: int = 10
        self.max_commitments: int = 10
        self.max_pending_tasks: int = 10

    # ----- 1. PastEvents (已发生事件) -----
    def add_past_event(self, event_type: str, desc: str, event_time: Optional[datetime] = None,
                       source: str = "user_explicit", confidence: float = 1.0,
                       details: Optional[Dict[str, Any]] = None) -> PastEvent:
        now = event_time or get_now()
        # 去重检查：同类型在短时间内（5分钟内）且描述相似的合并更新
        for ev in reversed(self.past_events):
            if ev.event_type == event_type and abs((ev.event_time - now).total_seconds()) < 300:
                ev.description = desc
                ev.meta.update_confidence(source, confidence)
                if details:
                    ev.details.update(details)
                return ev

        meta = ContextMeta(source=source, confidence=confidence, created_at=now, status="active")
        event = PastEvent(
            event_type=event_type,
            event_time=now,
            description=desc,
            meta=meta,
            details=details or {}
        )
        self.past_events.append(event)
        if len(self.past_events) > self.max_past_events:
            self.past_events = self.past_events[-self.max_past_events:]
        return event

    def get_latest_past_event(self, event_type: str) -> Optional[PastEvent]:
        for ev in reversed(self.past_events):
            if ev.event_type == event_type and ev.meta.status == "active":
                return ev
        return None

    # ----- 2. FuturePlans (未来计划) -----
    def add_or_update_plan(self, plan_type: str, desc: str, target_time: Optional[datetime] = None,
                           plan_id: Optional[str] = None, initiator: str = "user",
                           source: str = "user_explicit", confidence: float = 1.0,
                           supersedes_old: bool = True) -> FuturePlan:
        now = get_now()
        # 如果需要取代旧的同类型计划（约束 7/17：用户明确修改计划后，旧计划物理失效）
        if supersedes_old:
            for old in self.future_plans:
                if old.meta.status == "active" and (old.plan_type == plan_type or {old.plan_type, plan_type}.issubset({"schedule", "appointment"})):
                    old.mark_superseded(reason=f"被新计划取代: {desc}")

        pid = plan_id or f"plan_{int(now.timestamp())}_{len(self.future_plans)}"
        meta = ContextMeta(source=source, confidence=confidence, created_at=now, status="active")
        plan = FuturePlan(
            plan_id=pid,
            plan_type=plan_type,
            target_time=target_time,
            description=desc,
            initiator=initiator,
            meta=meta,
            details={}
        )
        self.future_plans.append(plan)
        # 过期清理与容量裁剪
        self._prune_future_plans(now)
        return plan

    def _prune_future_plans(self, now: datetime):
        # 超过目标时间 6 小时自动归档为 expired
        for p in self.future_plans:
            if p.target_time and (now - p.target_time).total_seconds() > 24 * 3600 and p.meta.status == "active":
                p.meta.status = "expired"
        if len(self.future_plans) > self.max_future_plans:
            # 优先淘汰 superseded 和 expired
            active = [p for p in self.future_plans if p.meta.status == "active"]
            non_active = [p for p in self.future_plans if p.meta.status != "active"]
            self.future_plans = (non_active[-3:] + active)[-self.max_future_plans:]

    # ----- 3. Commitments (责任模型) -----
    def add_commitment(self, kind: str, initiator: str, obligation_action: str, desc: str,
                       beneficiary: str = "all", source: str = "user_explicit",
                       confidence: float = 1.0) -> CommitmentEntry:
        now = get_now()
        # 去重更新
        for c in self.commitments:
            if c.obligation_action == obligation_action and c.initiator == initiator and c.meta.status == "active":
                c.kind = kind
                c.description = desc
                c.meta.update_confidence(source, confidence)
                return c

        cid = f"commit_{int(now.timestamp())}_{len(self.commitments)}"
        meta = ContextMeta(source=source, confidence=confidence, created_at=now, status="active")
        entry = CommitmentEntry(
            commitment_id=cid,
            kind=kind,
            initiator=initiator,
            beneficiary=beneficiary,
            obligation_action=obligation_action,
            description=desc,
            meta=meta
        )
        self.commitments.append(entry)
        if len(self.commitments) > self.max_commitments:
            self.commitments = self.commitments[-self.max_commitments:]
        return entry

    def has_bot_commitment(self, obligation_action: str) -> bool:
        """检查是否有明确的 Bot 承诺"""
        for c in self.commitments:
            if c.initiator == "bot" and c.obligation_action == obligation_action and c.is_active():
                if c.kind == "explicit_agreement":
                    return True
        return False

    # ----- 4. PendingTasks (未完成事项) -----
    def add_task(self, topic: str, desc: str, task_id: Optional[str] = None) -> PendingTask:
        now = get_now()
        tid = task_id or f"task_{int(now.timestamp())}_{len(self.pending_tasks)}"
        meta = ContextMeta(source="user_explicit", confidence=1.0, created_at=now, status="active")
        task = PendingTask(task_id=tid, topic=topic, description=desc, meta=meta)
        self.pending_tasks.append(task)
        if len(self.pending_tasks) > self.max_pending_tasks:
            self.pending_tasks = self.pending_tasks[-self.max_pending_tasks:]
        return task

    def complete_task(self, keyword_or_id: str) -> bool:
        """将待办标记为完成并移出活跃状态（约束 8：说已经完成某事，移出待办）"""
        now = get_now()
        for t in self.pending_tasks:
            # 双向子串或关键词包含匹配
            is_match = (
                t.task_id == keyword_or_id
                or keyword_or_id in t.description
                or t.description in keyword_or_id
                or any(w in keyword_or_id for w in t.description.split() if len(w) >= 2)
            )
            if is_match and t.meta.status == "active":
                t.meta.status = "completed"
                t.meta.updated_at = now
                # 记录为已发生事件
                self.add_past_event(
                    event_type="task_done",
                    desc=f"完成待办: {t.description}",
                    event_time=now,
                    source="user_explicit",
                    confidence=1.0
                )
                return True
        return False

    # ----- 自然衰减与健康检查 -----
    def tick_decay(self, now: Optional[datetime] = None) -> None:
        now = now or get_now()
        self.user.decay_if_needed(now)
        self._prune_future_plans(now)

RecentEvent = PastEvent  # 向下兼容别名
