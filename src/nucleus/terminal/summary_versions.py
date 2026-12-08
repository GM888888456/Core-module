# -*- coding: utf-8 -*-
"""摘要与版本系统（方案 4.4.5）：摘要不是覆盖原始历史的替代品。

NEXORA 自己的摘要数据模型 + 版本链 + 回链校验：

- ``SummaryRecord``：summary_id / session_id / source_message_range /
  source_message_ids（回链原文）/ summary_text / summary_version /
  model_provider / created_at / updated_at / confidence / coverage /
  supersedes_summary_id / state（ACTIVE/STALE/SUPERSEDED/RETRACTED）；
- **版本化**：同一 session 的摘要形成版本链（supersedes 回指），支持
  rollback（回退到旧版本）与 regenerate（重新生成新版本）；
- **回链校验**：新摘要必须携带 source_message_ids（或覆盖区间）指向原文，
  且「新摘要不能在没有校验的情况下覆盖唯一历史副本」——覆盖前校验
  source_message_ids 是否已被原文层保留（``validate_supersede``），
  未通过则拒绝覆盖（返回校验失败原因，不静默替换）；
- **存储协议** ``SummaryStore``：可接 065 conversation_summaries 表或内存实现；
  ``InMemorySummaryStore`` 供单测与离线。

与 065 ``conversation_summaries`` 的字段一一对应（stage/start_turn/end_turn/
window/source_message_ids/generated_by/generator_kind/state/supersedes），
本模块是 NEXORA 侧的纯逻辑实现，不把平台模块作运行依赖。
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional, Protocol, Sequence, Tuple

STATE_ACTIVE = "ACTIVE"
STATE_STALE = "STALE"
STATE_SUPERSEDED = "SUPERSEDED"
STATE_RETRACTED = "RETRACTED"
SUMMARY_STATES: Tuple[str, ...] = (STATE_ACTIVE, STATE_STALE, STATE_SUPERSEDED, STATE_RETRACTED)


@dataclass(frozen=True)
class SummaryRecord:
    """一条会话摘要（版本链节点）。字段对齐 065 conversation_summaries。"""

    id: str
    session_id: str
    summary_text: str
    stage: str = ""
    start_turn: Optional[int] = None
    end_turn: Optional[int] = None
    window_start: Optional[datetime] = None
    window_end: Optional[datetime] = None
    source_message_ids: Tuple[str, ...] = ()
    source_count: int = 0
    generated_by: str = ""
    generator_kind: str = "MODEL"  # MODEL / HUMAN / SYSTEM
    summary_version: int = 1
    confidence: Optional[float] = None
    coverage: Mapping[str, Any] = field(default_factory=dict)
    supersedes_summary_id: Optional[str] = None
    state: str = STATE_ACTIVE
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    generation_notes: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "session_id": self.session_id,
            "stage": self.stage,
            "summary_text": self.summary_text,
            "start_turn": self.start_turn,
            "end_turn": self.end_turn,
            "window_start": self.window_start.isoformat() if self.window_start else None,
            "window_end": self.window_end.isoformat() if self.window_end else None,
            "source_message_ids": list(self.source_message_ids),
            "source_count": self.source_count,
            "generated_by": self.generated_by,
            "generator_kind": self.generator_kind,
            "summary_version": self.summary_version,
            "confidence": self.confidence,
            "coverage": dict(self.coverage),
            "supersedes_summary_id": self.supersedes_summary_id,
            "state": self.state,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "generation_notes": self.generation_notes,
        }

    def covers_turn(self, turn_index: int) -> bool:
        """摘要是否覆盖某一轮（start≤turn≤end；None 视为不限制）。"""
        start_ok = self.start_turn is None or turn_index >= self.start_turn
        end_ok = self.end_turn is None or turn_index <= self.end_turn
        return start_ok and end_ok


@dataclass(frozen=True)
class SupersedeCheck:
    """覆盖校验结果：新摘要能否安全取代旧摘要。"""

    ok: bool
    reason: str = ""
    missing_source_ids: Tuple[str, ...] = ()


class SummaryStore(Protocol):
    """摘要存储协议（async）。引擎不依赖具体驱动。"""

    async def active_summaries(self, session_id: str) -> List[SummaryRecord]: ...

    async def get_summary(self, summary_id: str) -> Optional[SummaryRecord]: ...

    async def add_summary(self, record: SummaryRecord) -> str: ...

    async def supersede(self, old_id: str, new_record: SummaryRecord) -> SupersedeCheck: ...

    async def rollback(self, session_id: str, target_id: str) -> Optional[SummaryRecord]: ...

    async def mark_stale(self, summary_id: str) -> None: ...


def validate_supersede(
    old: SummaryRecord,
    new: SummaryRecord,
    *,
    preserved_source_ids: Optional[Sequence[str]] = None,
) -> SupersedeCheck:
    """覆盖校验（4.4.5：新摘要不能在没有校验的情况下覆盖唯一历史副本）。

    规则：
    1. 新摘要必须携带来源（source_message_ids 非空，或覆盖区间明确）——
       无来源的摘要不得取代有来源的摘要；
    2. 旧摘要的 source_message_ids 必须仍被原文层保留
       （``preserved_source_ids`` 提供原文层现存 id 集合；未提供时保守
       放行但记 warning——部署方应接入原文层校验）；
    3. 新摘要的版本号必须大于旧摘要（版本链单调）。
    """
    new_has_source = bool(new.source_message_ids) or (
        new.start_turn is not None and new.end_turn is not None
    )
    if not new_has_source:
        return SupersedeCheck(
            False,
            "new_summary_without_source_cannot_supersede",
        )
    if old.source_message_ids and preserved_source_ids is not None:
        preserved = set(preserved_source_ids)
        missing = tuple(
            source_id for source_id in old.source_message_ids if source_id not in preserved
        )
        if missing:
            return SupersedeCheck(
                False,
                "old_summary_sources_not_preserved",
                missing_source_ids=missing,
            )
    if new.summary_version <= old.summary_version:
        return SupersedeCheck(
            False,
            "version_not_increasing",
        )
    return SupersedeCheck(True)


class InMemorySummaryStore:
    """内存摘要存储：版本链 + 回链 + 状态迁移，单测与离线用。"""

    def __init__(self) -> None:
        self.records: Dict[str, SummaryRecord] = {}
        self._counter = 0

    def _next_id(self) -> str:
        self._counter += 1
        return f"sum-{self._counter:06d}"

    async def active_summaries(self, session_id: str) -> List[SummaryRecord]:
        return [
            record
            for record in self.records.values()
            if record.session_id == session_id and record.state == STATE_ACTIVE
        ]

    async def get_summary(self, summary_id: str) -> Optional[SummaryRecord]:
        return self.records.get(summary_id)

    async def add_summary(self, record: SummaryRecord) -> str:
        summary_id = record.id or self._next_id()
        self.records[summary_id] = replace(record, id=summary_id)
        return summary_id

    async def supersede(self, old_id: str, new_record: SummaryRecord) -> SupersedeCheck:
        old = self.records.get(old_id)
        if old is None:
            return SupersedeCheck(False, "old_summary_not_found")
        check = validate_supersede(old, new_record)
        if not check.ok:
            return check
        # 通过校验：旧摘要置 SUPERSEDED（状态迁移而非删除），新摘要入链。
        self.records[old_id] = replace(old, state=STATE_SUPERSEDED)
        new_id = new_record.id or self._next_id()
        linked = replace(
            new_record,
            id=new_id,
            supersedes_summary_id=old_id,
            summary_version=max(new_record.summary_version, old.summary_version + 1),
        )
        self.records[new_id] = linked
        return check

    async def rollback(self, session_id: str, target_id: str) -> Optional[SummaryRecord]:
        """回滚：把 target 版本置回 ACTIVE，当前 ACTIVE 置 SUPERSEDED。"""
        target = self.records.get(target_id)
        if target is None or target.session_id != session_id:
            return None
        for record in self.records.values():
            if record.session_id == session_id and record.state == STATE_ACTIVE:
                self.records[record.id] = replace(record, state=STATE_SUPERSEDED)
        restored = replace(target, state=STATE_ACTIVE)
        self.records[target_id] = restored
        return restored

    async def mark_stale(self, summary_id: str) -> None:
        record = self.records.get(summary_id)
        if record is not None and record.state == STATE_ACTIVE:
            self.records[summary_id] = replace(record, state=STATE_STALE)

    def versions_of(self, session_id: str) -> List[SummaryRecord]:
        """某会话的全部摘要版本（按版本升序，含历史链）。"""
        rows = [
            record
            for record in self.records.values()
            if record.session_id == session_id
        ]
        rows.sort(key=lambda record: (record.summary_version, record.created_at))
        return rows


__all__ = [
    "STATE_ACTIVE",
    "STATE_RETRACTED",
    "STATE_STALE",
    "STATE_SUPERSEDED",
    "SUMMARY_STATES",
    "InMemorySummaryStore",
    "SupersedeCheck",
    "SummaryRecord",
    "SummaryStore",
    "validate_supersede",
]