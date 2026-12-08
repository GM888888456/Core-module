# -*- coding: utf-8 -*-
"""Session 会话系统（方案 4.2）：会话是独立实体，不等同于 UI 页面或单次模型请求。

能力对照（方案 4.2）：
1. 创建、重命名、归档、恢复和删除会话           → create/rename/archive/restore/delete
2. 多会话并行与独立上下文                        → 每会话独立消息序列 + version 乐观并发
3. 会话列表分页和增量加载                        → list_sessions(offset/limit + updated_since)
4. 崩溃后恢复未完成任务状态                      → recover_incomplete_tasks()（Runtime 启动时调用）
5. 会话导出、导入和备份                          → export_session/import_session + Storage.backup
6. 会话数据版本迁移                              → schema_version 随 Storage 迁移；导出带 format_version
7. 消息排序稳定，时间和序列号双重校验             → append_message 分配 sequence_number；verify_message_order
8. UI 关闭或切换会话不丢后台任务状态              → 任务归 Runtime/Scheduler 所有，会话只引用（见 recover）
"""
from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple

from .errors import ConflictError, NotFoundError, ValidationError
from .message import ContentPart, Message, MessageStatus, TokenUsage
from .observability import StructuredLogger
from .storage import StorageEngine


class SessionStatus(str, Enum):
    ACTIVE = "active"
    ARCHIVED = "archived"
    DELETED = "deleted"


@dataclass
class Session:
    session_id: str = field(default_factory=lambda: "sess-" + uuid.uuid4().hex[:20])
    owner_id: str = ""
    title: str = ""
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    status: str = SessionStatus.ACTIVE.value
    provider_profile_id: str = ""
    context_policy_id: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)
    version: int = 1

    def to_dict(self) -> Dict[str, Any]:
        return {
            "session_id": self.session_id,
            "owner_id": self.owner_id,
            "title": self.title,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "status": self.status,
            "provider_profile_id": self.provider_profile_id,
            "context_policy_id": self.context_policy_id,
            "metadata": self.metadata,
            "version": self.version,
        }

    @classmethod
    def from_row(cls, row: Dict[str, Any]) -> "Session":
        try:
            metadata = json.loads(row.get("metadata_json") or "{}")
        except (TypeError, json.JSONDecodeError):
            metadata = {}
        return cls(
            session_id=row["session_id"],
            owner_id=row.get("owner_id", ""),
            title=row.get("title", ""),
            created_at=float(row.get("created_at", time.time())),
            updated_at=float(row.get("updated_at", time.time())),
            status=row.get("status", SessionStatus.ACTIVE.value),
            provider_profile_id=row.get("provider_profile_id", ""),
            context_policy_id=row.get("context_policy_id", ""),
            metadata=metadata,
            version=int(row.get("version", 1)),
        )


@dataclass
class OrderCheckReport:
    """消息排序双重校验报告（方案 4.2.7）。"""

    session_id: str
    total: int
    sequence_ok: bool
    time_ok: bool
    anomalies: List[Dict[str, Any]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.sequence_ok and self.time_ok and not self.anomalies


class SessionManager:
    """会话管理：持久化在 StorageEngine，事件经 EventBus（可选）外发。"""

    def __init__(
        self,
        storage: StorageEngine,
        *,
        event_bus: Optional[Any] = None,
        logger: Optional[StructuredLogger] = None,
    ) -> None:
        self.storage = storage
        self.events = event_bus
        self.logger = logger

    # -- 内部 ---------------------------------------------------------------------

    def _emit(self, event_type: str, payload: Dict[str, Any], *, source: str = "session") -> None:
        if self.events is not None:
            try:
                self.events.publish(event_type, payload, source=source)
            except Exception as exc:  # 事件外发失败不影响会话主流程
                if self.logger:
                    self.logger.warning("session", "event publish failed", event=event_type, error=str(exc))

    def _row(self, session_id: str) -> Dict[str, Any]:
        row = self.storage.query_one("SELECT * FROM sessions WHERE session_id = ?", (session_id,))
        if row is None:
            raise NotFoundError(f"session not found: {session_id}", module="session",
                                suggestions=["确认 session_id", "用 list_sessions 查看现有会话"])
        return row

    def _bump(self, session_id: str, *, expected_version: Optional[int] = None) -> int:
        row = self._row(session_id)
        current = int(row["version"])
        if expected_version is not None and current != expected_version:
            raise ConflictError(
                f"session version conflict: expected {expected_version}, found {current}",
                module="session",
                details={"session_id": session_id, "expected": expected_version, "current": current},
                suggestions=["重新读取会话后重试（乐观并发）"],
            )
        new_v = current + 1
        self.storage.execute(
            "UPDATE sessions SET version = ?, updated_at = ? WHERE session_id = ?",
            (new_v, time.time(), session_id),
        )
        return new_v

    # -- CRUD（方案 4.2.1） ---------------------------------------------------------

    def create_session(
        self,
        *,
        owner_id: str = "",
        title: str = "",
        provider_profile_id: str = "",
        context_policy_id: str = "",
        metadata: Optional[Dict[str, Any]] = None,
        session_id: Optional[str] = None,
    ) -> Session:
        now = time.time()
        sid = session_id or ("sess-" + uuid.uuid4().hex[:20])
        if self.storage.query_one("SELECT session_id FROM sessions WHERE session_id = ?", (sid,)):
            raise ConflictError(f"session already exists: {sid}", module="session")
        self.storage.execute(
            "INSERT INTO sessions(session_id, owner_id, title, status, provider_profile_id, "
            "context_policy_id, metadata_json, version, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)",
            (sid, owner_id, title, SessionStatus.ACTIVE.value, provider_profile_id,
             context_policy_id, json.dumps(metadata or {}, ensure_ascii=False), now, now),
        )
        session = Session(session_id=sid, owner_id=owner_id, title=title, created_at=now, updated_at=now,
                          provider_profile_id=provider_profile_id, context_policy_id=context_policy_id,
                          metadata=metadata or {})
        self._emit("session.created", {"session_id": sid, "owner_id": owner_id, "title": title})
        if self.logger:
            self.logger.info("session", "created", session_id=sid, owner_id=owner_id)
        return session

    def get_session(self, session_id: str) -> Session:
        return Session.from_row(self._row(session_id))

    def rename(self, session_id: str, title: str, *, version: Optional[int] = None) -> Session:
        self._row(session_id)
        self.storage.execute("UPDATE sessions SET title = ? WHERE session_id = ?", (title, session_id))
        self._bump(session_id, expected_version=version)
        self._emit("session.renamed", {"session_id": session_id, "title": title})
        return self.get_session(session_id)

    def archive(self, session_id: str, *, version: Optional[int] = None) -> Session:
        self._row(session_id)
        self.storage.execute(
            "UPDATE sessions SET status = ? WHERE session_id = ?",
            (SessionStatus.ARCHIVED.value, session_id),
        )
        self._bump(session_id, expected_version=version)
        self._emit("session.archived", {"session_id": session_id})
        return self.get_session(session_id)

    def restore(self, session_id: str) -> Session:
        self._row(session_id)
        self.storage.execute(
            "UPDATE sessions SET status = ? WHERE session_id = ?",
            (SessionStatus.ACTIVE.value, session_id),
        )
        self._bump(session_id)
        self._emit("session.restored", {"session_id": session_id})
        return self.get_session(session_id)

    def delete(self, session_id: str) -> None:
        """软删除：status=deleted，数据保留可恢复（数据自主）。"""
        self._row(session_id)
        self.storage.execute(
            "UPDATE sessions SET status = ? WHERE session_id = ?",
            (SessionStatus.DELETED.value, session_id),
        )
        self._bump(session_id)
        self._emit("session.deleted", {"session_id": session_id})

    def update_provider_profile(self, session_id: str, provider_profile_id: str, *, version: Optional[int] = None) -> Session:
        self._row(session_id)
        self.storage.execute(
            "UPDATE sessions SET provider_profile_id = ? WHERE session_id = ?",
            (provider_profile_id, session_id),
        )
        self._bump(session_id, expected_version=version)
        return self.get_session(session_id)

    # -- 列表：分页与增量（方案 4.2.3） ------------------------------------------------

    def list_sessions(
        self,
        *,
        status: Optional[str] = None,
        owner_id: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
        updated_since: Optional[float] = None,
    ) -> Tuple[List[Session], int]:
        """返回 (页, 总数)；updated_since 支持增量加载。"""
        where: List[str] = []
        params: List[Any] = []
        if status:
            where.append("status = ?")
            params.append(status)
        if owner_id:
            where.append("owner_id = ?")
            params.append(owner_id)
        if updated_since is not None:
            where.append("updated_at >= ?")
            params.append(updated_since)
        clause = ("WHERE " + " AND ".join(where)) if where else ""
        total = int(self.storage.query_one(f"SELECT COUNT(*) AS c FROM sessions {clause}", params)["c"])
        rows = self.storage.query_all(
            f"SELECT * FROM sessions {clause} ORDER BY updated_at DESC LIMIT ? OFFSET ?",
            params + [limit, offset],
        )
        return [Session.from_row(r) for r in rows], total

    # -- 消息（方案 4.2.7 / 4.3） -----------------------------------------------------

    def append_message(self, message: Message) -> Message:
        """追加消息：分配会话内单调 sequence_number，会话 version+1，外发事件。"""
        message.validate()
        row = self._row(message.session_id)
        session = Session.from_row(row)
        if session.status == SessionStatus.DELETED.value:
            raise ValidationError("cannot append to deleted session", module="session")
        with self.storage._lock:  # 事务内取号，保证序列唯一且单调
            conn = self.storage.connect()
            cur = conn.execute(
                "SELECT COALESCE(MAX(sequence_number), 0) + 1 AS next FROM messages WHERE session_id = ?",
                (message.session_id,),
            )
            next_seq = int(cur.fetchone()["next"])
            message.sequence_number = next_seq
            now = time.time()
            message.created_at = message.created_at or now
            message.received_at = message.received_at or now
            self._insert_message_row(conn, message)
            conn.execute(
                "UPDATE sessions SET updated_at = ?, version = version + 1 WHERE session_id = ?",
                (now, message.session_id),
            )
            conn.commit()
        self.storage.fts_index_message(message.message_id, message.session_id, message.content)
        self._emit(
            "message.appended",
            {
                "session_id": message.session_id,
                "message_id": message.message_id,
                "sequence_number": message.sequence_number,
                "role": message.role,
                "platform": message.platform,
            },
        )
        return message

    def _insert_message_row(self, conn: Any, m: Message) -> None:
        conn.execute(
            "INSERT INTO messages(message_id, session_id, role, sender_id, sender_name, recipient_id, "
            "platform, content, source, message_type, reply_to, thread_id, status, model_processed, "
            "token_usage_json, metadata_json, sequence_number, created_at, received_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                m.message_id, m.session_id, m.role, m.sender_id, m.sender_name, m.recipient_id,
                m.platform, m.content, m.source, m.message_type, m.reply_to, m.thread_id,
                m.status, 1 if m.model_processed else 0,
                json.dumps(m.token_usage.to_dict(), ensure_ascii=False),
                json.dumps(m.metadata, ensure_ascii=False),
                m.sequence_number, m.created_at, m.received_at,
            ),
        )
        for order, part in enumerate(m.content_parts):
            conn.execute(
                "INSERT INTO message_parts(part_id, message_id, part_order, kind, data_json) VALUES (?,?,?,?,?)",
                ("part-" + uuid.uuid4().hex[:16], m.message_id, order, part.kind,
                 json.dumps(part.to_dict(), ensure_ascii=False)),
            )

    def get_message(self, message_id: str) -> Optional[Message]:
        row = self.storage.query_one("SELECT * FROM messages WHERE message_id = ?", (message_id,))
        return self._row_to_message(row) if row else None

    def get_messages(
        self,
        session_id: str,
        *,
        after_seq: int = 0,
        before_seq: Optional[int] = None,
        limit: int = 100,
    ) -> List[Message]:
        """按序列号取消息（排序稳定：sequence_number 升序）。"""
        where = ["session_id = ?", "sequence_number > ?"]
        params: List[Any] = [session_id, after_seq]
        if before_seq is not None:
            where.append("sequence_number < ?")
            params.append(before_seq)
        rows = self.storage.query_all(
            f"SELECT * FROM messages WHERE {' AND '.join(where)} ORDER BY sequence_number ASC LIMIT ?",
            params + [limit],
        )
        return [m for m in (self._row_to_message(r) for r in rows) if m is not None]

    def _row_to_message(self, row: Dict[str, Any]) -> Optional[Message]:
        try:
            metadata = json.loads(row.get("metadata_json") or "{}")
            token_usage = json.loads(row.get("token_usage_json") or "{}")
        except (TypeError, json.JSONDecodeError):
            metadata, token_usage = {}, {}
        parts_rows = self.storage.query_all(
            "SELECT data_json FROM message_parts WHERE message_id = ? ORDER BY part_order",
            (row["message_id"],),
        )
        parts = []
        for pr in parts_rows:
            try:
                parts.append(ContentPart.from_dict(json.loads(pr["data_json"])))
            except (TypeError, json.JSONDecodeError):
                continue
        return Message(
            message_id=row["message_id"],
            session_id=row["session_id"],
            role=row.get("role", "user"),
            sender_id=row.get("sender_id", ""),
            sender_name=row.get("sender_name", ""),
            recipient_id=row.get("recipient_id", ""),
            platform=row.get("platform", ""),
            content=row.get("content", ""),
            content_parts=parts,
            source=row.get("source", "user_input"),
            message_type=row.get("message_type", "text"),
            reply_to=row.get("reply_to", ""),
            thread_id=row.get("thread_id", ""),
            status=row.get("status", "completed"),
            model_processed=bool(row.get("model_processed", 0)),
            token_usage=TokenUsage.from_dict(token_usage),
            metadata=metadata,
            sequence_number=int(row.get("sequence_number", 0)),
            created_at=float(row.get("created_at", 0.0)),
            received_at=float(row.get("received_at", 0.0)),
        )

    def verify_message_order(self, session_id: str) -> OrderCheckReport:
        """双重校验（方案 4.2.7）：序列号连续唯一 + 时间与序列号方向一致。"""
        rows = self.storage.query_all(
            "SELECT message_id, sequence_number, created_at, received_at FROM messages "
            "WHERE session_id = ? ORDER BY sequence_number",
            (session_id,),
        )
        anomalies: List[Dict[str, Any]] = []
        seqs = [int(r["sequence_number"]) for r in rows]
        sequence_ok = seqs == list(range(1, len(seqs) + 1)) if seqs else True
        if not sequence_ok:
            anomalies.append({"kind": "sequence_gap_or_duplicate", "sequence_numbers": seqs[:50]})
        time_ok = True
        for a, b in zip(rows, rows[1:]):
            if float(b["created_at"]) < float(a["created_at"]):
                time_ok = False
                anomalies.append({
                    "kind": "time_order_inversion",
                    "earlier": {"message_id": a["message_id"], "created_at": a["created_at"]},
                    "later": {"message_id": b["message_id"], "created_at": b["created_at"]},
                })
        return OrderCheckReport(session_id=session_id, total=len(rows),
                                sequence_ok=sequence_ok, time_ok=time_ok, anomalies=anomalies)

    # -- 崩溃恢复（方案 4.2.4 / 4.2.8） --------------------------------------------------

    def recover_incomplete_tasks(self) -> List[Dict[str, Any]]:
        """崩溃后恢复：把上次运行时处于 running/queued 的任务运行标记为 interrupted。

        任务真源在 Scheduler（4.6），会话/UI 关闭不影响任务状态；这里只负责把
        "进程死在半路"的运行记录显式化，避免被当成正常完成。
        """
        if not self.storage.is_open:
            return []
        rows = self.storage.query_all(
            "SELECT run_id, task_id, status, started_at FROM task_runs WHERE status IN ('running', 'queued')"
        )
        recovered = []
        for r in rows:
            self.storage.execute(
                "UPDATE task_runs SET status = 'interrupted', finished_at = ?, "
                "error = 'recovered: process interrupted' WHERE run_id = ?",
                (time.time(), r["run_id"]),
            )
            recovered.append({"run_id": r["run_id"], "task_id": r["task_id"], "previous_status": r["status"]})
        if recovered and self.logger:
            self.logger.warning("session", "recovered incomplete task runs", count=len(recovered))
        if recovered:
            self._emit("session.tasks_recovered", {"count": len(recovered), "runs": recovered})
        return recovered

    # -- 导出/导入（方案 4.2.5） -----------------------------------------------------------

    def export_session(self, session_id: str) -> Dict[str, Any]:
        session = self.get_session(session_id)
        messages = self.storage.query_all(
            "SELECT * FROM messages WHERE session_id = ? ORDER BY sequence_number", (session_id,)
        )
        out_messages = []
        for row in messages:
            m = self._row_to_message(row)
            if m:
                out_messages.append(m.to_dict())
        return {
            "format": "nexora-session-export",
            "format_version": 1,
            "exported_at": time.time(),
            "session": session.to_dict(),
            "messages": out_messages,
        }

    def import_session(self, data: Dict[str, Any], *, new_session_id: Optional[str] = None) -> Session:
        if data.get("format") != "nexora-session-export":
            raise ValidationError(f"unsupported session export: {data.get('format')}", module="session")
        s = data.get("session") or {}
        # 同库导入时原 ID 可能已存在 → 自动取新 ID；显式指定且不存在则沿用
        requested = new_session_id or s.get("session_id") or None
        if requested and self.storage.query_one(
            "SELECT session_id FROM sessions WHERE session_id = ?", (requested,)
        ):
            requested = None
        session = self.create_session(
            session_id=requested,
            owner_id=s.get("owner_id", ""),
            title=s.get("title", ""),
            provider_profile_id=s.get("provider_profile_id", ""),
            context_policy_id=s.get("context_policy_id", ""),
            metadata=dict(s.get("metadata") or {}),
        )
        messages_data = data.get("messages") or []
        id_map = {
            m.get("message_id", ""): "msg-" + uuid.uuid4().hex[:20]
            for m in messages_data if m.get("message_id")
        }
        for m_data in messages_data:
            m_data = dict(m_data)
            if m_data.get("message_id") in id_map:
                m_data["message_id"] = id_map[m_data["message_id"]]
            if m_data.get("reply_to") in id_map:
                m_data["reply_to"] = id_map[m_data["reply_to"]]
            m_data["session_id"] = session.session_id
            m_data["sequence_number"] = 0  # 重新取号，保持本库内单调
            self.append_message(Message.from_dict(m_data))
        self._emit("session.imported", {"session_id": session.session_id})
        return session