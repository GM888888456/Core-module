# -*- coding: utf-8 -*-
"""Identity & Relationship 领域（方案 5.3）：统一 ID + 关系推断治理。

从 Relationship 插件（relationship_store.py）原生迁入的领域层：纯计算 +
内存登记，持久化（SQLite/PG）由路由层负责，但**唯一性约束与治理规则以本模块
为准**，存储层照抄语义。

硬约束（方案 ②）：

1. people / relationships / interactions / events 四类记录，互动与事件以
   ``source_event_id`` 唯一幂等（重放返回首条，不重复记账）。
2. 统一 ``person_id`` / ``entity_id``（ids.py）：跨模块唯一；其他模块
   （Finance/Medical/Market/Company）只 ``reference_person_id`` 引用，
   本领域是唯一铸造处。
3. 关系推断保留 ``source`` / ``confidence`` / ``verification`` / 有效时间
   （valid_from / valid_until）；**推断永不自动 CONFIRMED**——只有显式
   ``confirm_relationship()``（用户/管理员）才能升级验证级。
4. ``trust`` / ``familiarity`` / ``intimacy`` 三个独立字段（0–100），
   不再混成一个「好感度」。
5. 每次关系变更追加 ``RelationshipChanged`` 领域事件（before/after 快照），
   供事件桥（event_bridge）与审计消费。
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any

from amo_data.domains import ids

DOMAIN = "identity.relationship"
READ_SCOPE = "data:read:relationship"
WRITE_SCOPE = "data:write:relationship"

#: 验证级词汇表（与 amo_data.enums.VerificationStatus 同值）。
CONFIRMED_BY_USER = "CONFIRMED_BY_USER"
CONFIRMED_BY_ADMIN = "CONFIRMED_BY_ADMIN"
OBSERVED = "OBSERVED"
PROPOSED = "PROPOSED"
UNCONFIRMED = "UNCONFIRMED"
INFERRED = "INFERRED"
DISPUTED = "DISPUTED"

#: 推断侧验证级：出现在这些级别上的关系**不得**被当成已确认事实。
INFERRED_LEVELS = frozenset({PROPOSED, UNCONFIRMED, INFERRED, OBSERVED, DISPUTED})
CONFIRMED_LEVELS = frozenset({CONFIRMED_BY_USER, CONFIRMED_BY_ADMIN})

EVENT_RELATIONSHIP_CHANGED = "RelationshipChanged"


class RelationshipError(ValueError):
    """关系域拒绝的一次写入。"""


# ---------------------------------------------------------------------------
# 记录
# ---------------------------------------------------------------------------

@dataclass
class Person:
    person_id: str                      # 统一 person_id（P-，跨模块唯一）
    display_name: str
    aliases: list[str] = field(default_factory=list)
    entity_type: str = "person"         # person / organization / pet / bot
    attributes: dict[str, Any] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def as_dict(self) -> dict[str, Any]:
        return {
            "person_id": self.person_id, "display_name": self.display_name,
            "aliases": list(self.aliases), "entity_type": self.entity_type,
            "attributes": dict(self.attributes),
            "created_at": self.created_at, "updated_at": self.updated_at,
        }


@dataclass
class Relationship:
    relation_id: str                    # R-
    subject_id: str                     # → person_id（只引用）
    object_id: str                      # → person_id（只引用）
    relation_type: str                  # 朋友 / 同事 / 家人 / ...
    status: str = "active"              # active / inactive / pending / disputed / ended
    # 三个独立维度（0–100），禁止合并成单一「好感度」
    trust: float = 0.0
    familiarity: float = 0.0
    intimacy: float = 0.0
    # 推断治理四件套
    source: str = "manual"              # manual / terminal_legacy / inference / observed
    confidence: float = 1.0             # 0..1
    verification: str = UNCONFIRMED     # 推断进来是 INFERRED，永不自动 CONFIRMED
    valid_from: float | None = None     # 有效时间（epoch 秒；None=立即）
    valid_until: float | None = None    # None=未终止
    note: str = ""
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def is_confirmed(self) -> bool:
        return self.verification in CONFIRMED_LEVELS

    def is_inferred(self) -> bool:
        return self.verification in INFERRED_LEVELS

    def valid_at(self, when: float | None = None) -> bool:
        now = time.time() if when is None else float(when)
        if self.valid_from is not None and now < self.valid_from:
            return False
        if self.valid_until is not None and now >= self.valid_until:
            return False
        return True

    def as_dict(self) -> dict[str, Any]:
        return {
            "relation_id": self.relation_id, "subject_id": self.subject_id,
            "object_id": self.object_id, "relation_type": self.relation_type,
            "status": self.status, "trust": self.trust,
            "familiarity": self.familiarity, "intimacy": self.intimacy,
            "source": self.source, "confidence": self.confidence,
            "verification": self.verification,
            "valid_from": self.valid_from, "valid_until": self.valid_until,
            "note": self.note,
        }


@dataclass
class Interaction:
    interaction_id: str                 # I-
    person_id: str                      # → person_id（只引用）
    occurred_at: float
    channel: str = ""
    kind: str = "conversation"
    summary: str = ""
    sentiment: float | None = None      # -1..1
    source_event_id: str | None = None  # 唯一幂等键
    metadata: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "interaction_id": self.interaction_id, "person_id": self.person_id,
            "occurred_at": self.occurred_at, "channel": self.channel,
            "kind": self.kind, "summary": self.summary, "sentiment": self.sentiment,
            "source_event_id": self.source_event_id, "metadata": dict(self.metadata),
        }


@dataclass
class SocialEvent:
    event_id: str                       # EV-
    title: str
    event_type: str = "social"
    starts_at: float | None = None
    ends_at: float | None = None
    location: str = ""
    participant_ids: list[str] = field(default_factory=list)  # 只引用 person_id
    status: str = "planned"
    metadata: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id, "title": self.title,
            "event_type": self.event_type, "starts_at": self.starts_at,
            "ends_at": self.ends_at, "location": self.location,
            "participant_ids": list(self.participant_ids), "status": self.status,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class DomainEvent:
    """领域事件（RelationshipChanged 等）。event_bridge 只读消费。"""

    event_id: str
    event_type: str
    occurred_at: float
    payload: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id, "event_type": self.event_type,
            "occurred_at": self.occurred_at, "payload": self.payload,
        }


# ---------------------------------------------------------------------------
# 领域服务
# ---------------------------------------------------------------------------

def _clamp(value, low: float, high: float, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if number != number:  # NaN
        return default
    return max(low, min(high, number))


class RelationshipDomain:
    """people / relationships / interactions / events 的唯一权威领域服务。

    线程安全；``source_event_id`` 与 ``(subject, object, type)`` 唯一性在此强制，
    持久层落地时须带等价 UNIQUE 约束（现网 relationship.db / migrations 已具备）。
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._people: dict[str, Person] = {}
        self._relationships: dict[str, Relationship] = {}
        self._edges: dict[tuple[str, str, str], str] = {}   # (subj, obj, type) → relation_id
        self._interactions: dict[str, Interaction] = {}
        self._interactions_by_source: dict[str, str] = {}   # source_event_id → interaction_id
        self._events: dict[str, SocialEvent] = {}
        self._domain_events: list[DomainEvent] = []

    # ---- people ----

    def upsert_person(self, display_name: str, person_id: str | None = None,
                      aliases: list[str] | None = None,
                      entity_type: str = "person",
                      attributes: dict[str, Any] | None = None) -> Person:
        name = str(display_name or "").strip()
        if not name:
            raise RelationshipError("display_name is required")
        now = time.time()
        with self._lock:
            if person_id:
                pid = str(person_id).strip()
                if not ids.validate_id(pid):
                    raise RelationshipError("非法 person_id: %r" % person_id)
                ids.register_existing(pid)
            else:
                pid = ids.new_id("P")
            person = self._people.get(pid)
            if person is None:
                person = Person(person_id=pid, display_name=name,
                                aliases=[str(a) for a in (aliases or []) if str(a)],
                                entity_type=str(entity_type or "person"),
                                attributes=dict(attributes or {}),
                                created_at=now, updated_at=now)
            else:
                person.display_name = name
                if aliases:
                    person.aliases = [str(a) for a in aliases if str(a)]
                person.entity_type = str(entity_type or person.entity_type)
                if attributes:
                    person.attributes.update(attributes)
                person.updated_at = now
            self._people[pid] = person
        return person

    def get_person(self, person_id: str) -> Person | None:
        with self._lock:
            return self._people.get(str(person_id or ""))

    def require_person(self, person_id: str) -> Person:
        person = self.get_person(person_id)
        if person is None:
            raise RelationshipError("unknown person_id: %r" % person_id)
        return person

    def find_people(self, query: str = "", limit: int = 50) -> list[Person]:
        text = str(query or "").strip().lower()
        with self._lock:
            rows = list(self._people.values())
        if text:
            rows = [p for p in rows
                    if text in p.display_name.lower()
                    or any(text in str(a).lower() for a in p.aliases)]
        rows.sort(key=lambda p: p.updated_at, reverse=True)
        return rows[: max(1, min(int(limit), 200))]

    # ---- relationships ----

    def set_relationship(self, subject_id: str, object_id: str, relation_type: str,
                         *, trust: float | None = None,
                         familiarity: float | None = None,
                         intimacy: float | None = None,
                         confidence: float = 1.0, source: str = "manual",
                         verification: str = UNCONFIRMED,
                         valid_from: float | None = None,
                         valid_until: float | None = None,
                         note: str = "", status: str = "active") -> Relationship:
        """写入/更新一条关系边（唯一键 subject+object+type）。

        ``trust`` / ``familiarity`` / ``intimacy`` 独立传参：None=沿用旧值。
        变更前后快照写入 ``RelationshipChanged`` 领域事件。
        """
        a, b = str(subject_id or "").strip(), str(object_id or "").strip()
        kind = str(relation_type or "").strip()
        if not a or not b or a == b or not kind:
            raise RelationshipError("distinct subject_id, object_id and relation_type are required")
        self.require_person(a)
        self.require_person(b)
        now = time.time()
        with self._lock:
            key = (a, b, kind)
            old = self._relationships.get(self._edges[key]) if key in self._edges else None
            before = old.as_dict() if old else None
            if old is None:
                relation = Relationship(
                    relation_id=ids.new_id("R"), subject_id=a, object_id=b,
                    relation_type=kind, status=str(status or "active"),
                    trust=_clamp(trust, 0, 100),
                    familiarity=_clamp(familiarity, 0, 100),
                    intimacy=_clamp(intimacy, 0, 100),
                    source=str(source or "manual"),
                    confidence=_clamp(confidence, 0, 1, 1.0),
                    verification=str(verification or UNCONFIRMED),
                    valid_from=valid_from, valid_until=valid_until,
                    note=str(note or "")[:1000], created_at=now, updated_at=now,
                )
            else:
                relation = old
                if trust is not None:
                    relation.trust = _clamp(trust, 0, 100)
                if familiarity is not None:
                    relation.familiarity = _clamp(familiarity, 0, 100)
                if intimacy is not None:
                    relation.intimacy = _clamp(intimacy, 0, 100)
                relation.status = str(status or relation.status)
                relation.source = str(source or relation.source)
                relation.confidence = _clamp(confidence, 0, 1, relation.confidence)
                relation.verification = str(verification or relation.verification)
                if valid_from is not None:
                    relation.valid_from = valid_from
                if valid_until is not None:
                    relation.valid_until = valid_until
                if note:
                    relation.note = str(note)[:1000]
                relation.updated_at = now
            self._relationships[relation.relation_id] = relation
            self._edges[key] = relation.relation_id
        self._emit(EVENT_RELATIONSHIP_CHANGED, {
            "change": "created" if before is None else "updated",
            "before": before, "after": relation.as_dict(),
        })
        return relation

    def infer_relationship(self, subject_id: str, object_id: str, relation_type: str,
                           *, confidence: float, source: str = "inference",
                           trust: float | None = None,
                           familiarity: float | None = None,
                           intimacy: float | None = None,
                           valid_from: float | None = None,
                           valid_until: float | None = None,
                           note: str = "") -> Relationship:
        """推断入口：验证级固定为 ``INFERRED``，**永不自动 CONFIRMED**。

        保留 source / confidence / 有效时间；要升级为确认事实，必须显式
        ``confirm_relationship()``（用户或管理员）。
        """
        return self.set_relationship(
            subject_id, object_id, relation_type,
            trust=trust, familiarity=familiarity, intimacy=intimacy,
            confidence=_clamp(confidence, 0, 1, 0.5),
            source=str(source or "inference"),
            verification=INFERRED,
            valid_from=valid_from, valid_until=valid_until,
            note=str(note or ""), status="pending",
        )

    def confirm_relationship(self, relation_id: str, confirmed_by: str,
                             verification: str = CONFIRMED_BY_USER) -> Relationship:
        """显式确认：只有这里（及管理员通道）能把验证级升到 CONFIRMED_*。"""
        if verification not in CONFIRMED_LEVELS:
            raise RelationshipError("确认目标必须是 CONFIRMED_BY_USER/ADMIN: %r" % verification)
        who = str(confirmed_by or "").strip()
        if not who:
            raise RelationshipError("确认必须记录确认人")
        with self._lock:
            relation = self._relationships.get(str(relation_id or ""))
            if relation is None:
                raise RelationshipError("unknown relation_id: %r" % relation_id)
            before = relation.as_dict()
            relation.verification = verification
            relation.status = "active"
            relation.updated_at = time.time()
            after = relation.as_dict()
        self._emit(EVENT_RELATIONSHIP_CHANGED, {
            "change": "confirmed", "before": before, "after": after,
            "confirmed_by": who,
        })
        return relation

    def list_relationships(self, person_id: str | None = None,
                           include_inactive: bool = False) -> list[Relationship]:
        with self._lock:
            rows = list(self._relationships.values())
        if person_id:
            pid = str(person_id)
            rows = [r for r in rows if r.subject_id == pid or r.object_id == pid]
        if not include_inactive:
            rows = [r for r in rows if r.status == "active"]
        rows.sort(key=lambda r: r.updated_at, reverse=True)
        return rows

    # ---- interactions（source_event_id 唯一幂等） ----

    def record_interaction(self, person_id: str, summary: str = "", channel: str = "",
                           kind: str = "conversation", occurred_at: float | None = None,
                           sentiment: float | None = None,
                           source_event_id: str | None = None,
                           metadata: dict[str, Any] | None = None) -> Interaction:
        """记一次互动。``source_event_id`` 唯一：重放返回首条，不重复记账。"""
        pid = str(person_id or "").strip()
        self.require_person(pid)
        now = time.time()
        with self._lock:
            if source_event_id:
                key = str(source_event_id)
                existing_id = self._interactions_by_source.get(key)
                if existing_id:
                    return self._interactions[existing_id]
            interaction = Interaction(
                interaction_id=ids.new_id("I"), person_id=pid,
                occurred_at=float(occurred_at or now),
                channel=str(channel or ""), kind=str(kind or "conversation"),
                summary=str(summary or "")[:2000],
                sentiment=None if sentiment is None else _clamp(sentiment, -1, 1),
                source_event_id=str(source_event_id) if source_event_id else None,
                metadata=dict(metadata or {}),
            )
            self._interactions[interaction.interaction_id] = interaction
            if interaction.source_event_id:
                self._interactions_by_source[interaction.source_event_id] = interaction.interaction_id
        return interaction

    def list_interactions(self, person_id: str, limit: int = 50) -> list[Interaction]:
        pid = str(person_id or "")
        with self._lock:
            rows = [i for i in self._interactions.values() if i.person_id == pid]
        rows.sort(key=lambda i: i.occurred_at, reverse=True)
        return rows[: max(1, min(int(limit), 500))]

    # ---- social events ----

    def record_social_event(self, title: str, event_type: str = "social",
                            starts_at: float | None = None,
                            ends_at: float | None = None, location: str = "",
                            participant_ids: list[str] | None = None,
                            status: str = "planned",
                            metadata: dict[str, Any] | None = None,
                            event_id: str | None = None) -> SocialEvent:
        name = str(title or "").strip()
        if not name:
            raise RelationshipError("title is required")
        participants = [str(x) for x in (participant_ids or []) if str(x)]
        for pid in participants:
            self.require_person(pid)
        now = time.time()
        with self._lock:
            eid = str(event_id).strip() if event_id else ids.new_id("EV")
            if not ids.validate_id(eid):
                raise RelationshipError("非法 event_id: %r" % event_id)
            event = self._events.get(eid)
            if event is None:
                event = SocialEvent(
                    event_id=eid, title=name,
                    event_type=str(event_type or "social"),
                    starts_at=starts_at, ends_at=ends_at,
                    location=str(location or ""),
                    participant_ids=participants,
                    status=str(status or "planned"),
                    metadata=dict(metadata or {}),
                )
            else:
                event.title = name
                event.event_type = str(event_type or event.event_type)
                event.starts_at = starts_at if starts_at is not None else event.starts_at
                event.ends_at = ends_at if ends_at is not None else event.ends_at
                event.location = str(location or event.location)
                if participants:
                    event.participant_ids = participants
                event.status = str(status or event.status)
                if metadata:
                    event.metadata.update(metadata)
            self._events[eid] = event
        return event

    def list_social_events(self, limit: int = 100) -> list[SocialEvent]:
        with self._lock:
            rows = list(self._events.values())
        rows.sort(key=lambda e: e.starts_at or 0, reverse=True)
        return rows[: max(1, min(int(limit), 500))]

    # ---- 领域事件 ----

    def _emit(self, event_type: str, payload: dict[str, Any]) -> DomainEvent:
        event = DomainEvent(
            event_id=ids.new_id("EV"), event_type=event_type,
            occurred_at=time.time(), payload=payload,
        )
        with self._lock:
            self._domain_events.append(event)
        return event

    def domain_events(self, event_type: str | None = None,
                      limit: int = 100) -> list[DomainEvent]:
        with self._lock:
            rows = list(self._domain_events)
        if event_type:
            rows = [e for e in rows if e.event_type == event_type]
        return rows[-max(1, int(limit)):]

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "people": len(self._people),
                "relationships": len(self._relationships),
                "interactions": len(self._interactions),
                "social_events": len(self._events),
                "domain_events": len(self._domain_events),
            }


__all__ = [
    "DOMAIN", "READ_SCOPE", "WRITE_SCOPE",
    "CONFIRMED_BY_USER", "CONFIRMED_BY_ADMIN", "OBSERVED", "PROPOSED",
    "UNCONFIRMED", "INFERRED", "DISPUTED", "INFERRED_LEVELS", "CONFIRMED_LEVELS",
    "EVENT_RELATIONSHIP_CHANGED", "RelationshipError",
    "Person", "Relationship", "Interaction", "SocialEvent", "DomainEvent",
    "RelationshipDomain",
]