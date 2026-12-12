# -*- coding: utf-8 -*-
"""Relationship domain store.

Owns durable people/organization identities, relationship edges and interaction history.
The Terminal remains the orchestration layer; it must not duplicate these records.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager


class RelationshipStore:
    """Small SQLite-backed relationship domain with idempotent, auditable writes."""

    def __init__(self, data_dir: str):
        self.data_dir = os.path.abspath(str(data_dir))
        os.makedirs(self.data_dir, exist_ok=True)
        self.path = os.path.join(self.data_dir, "relationship.db")
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False, timeout=10)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.executescript("""
                CREATE TABLE IF NOT EXISTS people (
                    person_id TEXT PRIMARY KEY,
                    display_name TEXT NOT NULL,
                    aliases TEXT NOT NULL DEFAULT '[]',
                    entity_type TEXT NOT NULL DEFAULT 'person',
                    attributes TEXT NOT NULL DEFAULT '{}',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS relationships (
                    relation_id TEXT PRIMARY KEY,
                    subject_id TEXT NOT NULL REFERENCES people(person_id) ON DELETE CASCADE,
                    object_id TEXT NOT NULL REFERENCES people(person_id) ON DELETE CASCADE,
                    relation_type TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    familiarity REAL NOT NULL DEFAULT 0,
                    trust REAL NOT NULL DEFAULT 0,
                    confidence REAL NOT NULL DEFAULT 1,
                    source TEXT NOT NULL DEFAULT 'manual',
                    note TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    UNIQUE(subject_id, object_id, relation_type)
                );
                CREATE INDEX IF NOT EXISTS idx_relationship_subject ON relationships(subject_id);
                CREATE INDEX IF NOT EXISTS idx_relationship_object ON relationships(object_id);
                CREATE TABLE IF NOT EXISTS interactions (
                    interaction_id TEXT PRIMARY KEY,
                    person_id TEXT NOT NULL REFERENCES people(person_id) ON DELETE CASCADE,
                    occurred_at REAL NOT NULL,
                    channel TEXT NOT NULL DEFAULT '',
                    kind TEXT NOT NULL DEFAULT 'conversation',
                    summary TEXT NOT NULL DEFAULT '',
                    sentiment REAL,
                    source_event_id TEXT UNIQUE,
                    metadata TEXT NOT NULL DEFAULT '{}'
                );
                CREATE INDEX IF NOT EXISTS idx_interactions_person_time
                    ON interactions(person_id, occurred_at DESC);
                CREATE TABLE IF NOT EXISTS social_events (
                    event_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    event_type TEXT NOT NULL DEFAULT 'social',
                    starts_at REAL,
                    ends_at REAL,
                    location TEXT NOT NULL DEFAULT '',
                    participant_ids TEXT NOT NULL DEFAULT '[]',
                    status TEXT NOT NULL DEFAULT 'planned',
                    metadata TEXT NOT NULL DEFAULT '{}',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                -- 06 社会系统（蓝图 T22/T25）：每段关系自己的历史/信任演化本地镜像。
                -- 真源在数据平台 relationship_events；这里是 Terminal 侧的持久镜像，
                -- 平台不可达时本地历史不丢（fail-open 双写）。
                CREATE TABLE IF NOT EXISTS relationship_history (
                    history_id TEXT PRIMARY KEY,
                    subject_id TEXT NOT NULL,
                    object_id TEXT NOT NULL,
                    event_type TEXT NOT NULL DEFAULT 'INTERACTION',
                    summary TEXT NOT NULL DEFAULT '',
                    trust_delta REAL,
                    intimacy_delta REAL,
                    evidence TEXT NOT NULL DEFAULT '',
                    trust_after REAL,
                    source_event_id TEXT,
                    recorded_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_relationship_history_pair
                    ON relationship_history(subject_id, object_id, recorded_at DESC);
            """)
            self._conn.commit()

    @contextmanager
    def _write(self):
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    @staticmethod
    def _json(value, fallback):
        try:
            return json.dumps(value if value is not None else fallback, ensure_ascii=False)
        except (TypeError, ValueError):
            return json.dumps(fallback, ensure_ascii=False)

    @staticmethod
    def _decode(row):
        return dict(row) if row is not None else None

    def upsert_person(self, display_name, person_id=None, aliases=None,
                      entity_type="person", attributes=None):
        name = str(display_name or "").strip()
        if not name:
            raise ValueError("display_name is required")
        pid = str(person_id or ("P-" + uuid.uuid4().hex[:16]))
        now = time.time()
        with self._write() as conn:
            conn.execute("""
                INSERT INTO people(person_id,display_name,aliases,entity_type,attributes,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?)
                ON CONFLICT(person_id) DO UPDATE SET
                    display_name=excluded.display_name, aliases=excluded.aliases,
                    entity_type=excluded.entity_type, attributes=excluded.attributes,
                    updated_at=excluded.updated_at
            """, (pid, name, self._json(aliases, []), str(entity_type or "person"),
                  self._json(attributes, {}), now, now))
        return self.get_person(pid)

    def get_person(self, person_id):
        with self._lock:
            return self._decode(self._conn.execute(
                "SELECT * FROM people WHERE person_id=?", (str(person_id),)
            ).fetchone())

    def find_people(self, query="", limit=50):
        q = str(query or "").strip()
        limit = max(1, min(int(limit), 200))
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM people WHERE display_name LIKE ? OR aliases LIKE ? "
                "ORDER BY updated_at DESC LIMIT ?", ("%" + q + "%", "%" + q + "%", limit)
            ).fetchall()
        return [self._decode(row) for row in rows]

    def set_relationship(self, subject_id, object_id, relation_type,
                         familiarity=None, trust=None, confidence=1.0,
                         source="manual", note="", status="active"):
        a, b = str(subject_id or "").strip(), str(object_id or "").strip()
        kind = str(relation_type or "").strip()
        if not a or not b or a == b or not kind:
            raise ValueError("distinct subject_id, object_id and relation_type are required")
        now = time.time()
        with self._write() as conn:
            for pid in (a, b):
                if not conn.execute("SELECT 1 FROM people WHERE person_id=?", (pid,)).fetchone():
                    raise ValueError("unknown person_id: " + pid)
            old = conn.execute(
                "SELECT relation_id,familiarity,trust FROM relationships "
                "WHERE subject_id=? AND object_id=? AND relation_type=?", (a, b, kind)
            ).fetchone()
            rid = old["relation_id"] if old else "R-" + uuid.uuid4().hex[:16]
            fam = float(familiarity if familiarity is not None else (old["familiarity"] if old else 0))
            tr = float(trust if trust is not None else (old["trust"] if old else 0))
            conn.execute("""
                INSERT INTO relationships(relation_id,subject_id,object_id,relation_type,status,
                    familiarity,trust,confidence,source,note,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(subject_id,object_id,relation_type) DO UPDATE SET
                    status=excluded.status, familiarity=excluded.familiarity, trust=excluded.trust,
                    confidence=excluded.confidence, source=excluded.source, note=excluded.note,
                    updated_at=excluded.updated_at
            """, (rid, a, b, kind, str(status or "active"), max(0,min(100,fam)),
                  max(0,min(100,tr)), max(0,min(1,float(confidence))), str(source or "manual"),
                  str(note or "")[:1000], now, now))
        return self.list_relationships(a, include_inactive=True)

    def list_relationships(self, person_id=None, include_inactive=False):
        clauses, args = [], []
        if person_id:
            clauses.append("(subject_id=? OR object_id=?)")
            args.extend([str(person_id), str(person_id)])
        if not include_inactive:
            clauses.append("status='active'")
        sql = "SELECT * FROM relationships"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY updated_at DESC"
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
        return [self._decode(row) for row in rows]

    def record_interaction(self, person_id, summary="", channel="", kind="conversation",
                           occurred_at=None, sentiment=None, source_event_id=None, metadata=None):
        pid = str(person_id or "").strip()
        if not self.get_person(pid):
            raise ValueError("unknown person_id: " + pid)
        iid = "I-" + uuid.uuid4().hex[:16]
        with self._write() as conn:
            if source_event_id:
                existing = conn.execute(
                    "SELECT * FROM interactions WHERE source_event_id=?", (str(source_event_id),)
                ).fetchone()
                if existing:
                    return self._decode(existing)
            conn.execute("""
                INSERT INTO interactions(interaction_id,person_id,occurred_at,channel,kind,
                    summary,sentiment,source_event_id,metadata)
                VALUES(?,?,?,?,?,?,?,?,?)
            """, (iid, pid, float(occurred_at or time.time()), str(channel or ""),
                  str(kind or "conversation"), str(summary or "")[:2000],
                  None if sentiment is None else max(-1,min(1,float(sentiment))),
                  str(source_event_id) if source_event_id else None, self._json(metadata, {})))
            row = conn.execute("SELECT * FROM interactions WHERE interaction_id=?", (iid,)).fetchone()
        return self._decode(row)

    def list_interactions(self, person_id, limit=50):
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM interactions WHERE person_id=? ORDER BY occurred_at DESC LIMIT ?",
                (str(person_id), max(1, min(int(limit), 500)))
            ).fetchall()
        return [self._decode(row) for row in rows]

    def record_social_event(self, title, event_type="social", starts_at=None,
                            ends_at=None, location="", participant_ids=None,
                            status="planned", metadata=None, event_id=None):
        name = str(title or "").strip()
        if not name:
            raise ValueError("title is required")
        eid = str(event_id or ("E-" + uuid.uuid4().hex[:16]))
        now = time.time()
        participants = [str(x) for x in (participant_ids or []) if str(x)]
        with self._write() as conn:
            for pid in participants:
                if not conn.execute("SELECT 1 FROM people WHERE person_id=?", (pid,)).fetchone():
                    raise ValueError("unknown participant: " + pid)
            conn.execute("""
                INSERT INTO social_events(event_id,title,event_type,starts_at,ends_at,location,
                    participant_ids,status,metadata,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(event_id) DO UPDATE SET title=excluded.title,
                    event_type=excluded.event_type, starts_at=excluded.starts_at,
                    ends_at=excluded.ends_at, location=excluded.location,
                    participant_ids=excluded.participant_ids, status=excluded.status,
                    metadata=excluded.metadata, updated_at=excluded.updated_at
            """, (eid, name, str(event_type or "social"), starts_at, ends_at,
                  str(location or ""), self._json(participants, []), str(status or "planned"),
                  self._json(metadata, {}), now, now))
            row = conn.execute("SELECT * FROM social_events WHERE event_id=?", (eid,)).fetchone()
        return self._decode(row)

    def list_social_events(self, limit=100):
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM social_events ORDER BY coalesce(starts_at,created_at) DESC LIMIT ?",
                (max(1, min(int(limit), 500)),)
            ).fetchall()
        return [self._decode(row) for row in rows]

    # --- 06 社会系统：关系历史/信任演化本地镜像（蓝图 T22/T25） --------------

    def record_history_event(self, subject_id, object_id, event_type, *,
                             summary="", trust_delta=None, intimacy_delta=None,
                             evidence="", trust_after=None, source_event_id=None,
                             occurred_at=None):
        """追加一条关系历史（CONFLICT/REPAIR/TRUST_SYNC/STAGE_CHANGE/…）。

        只追加不修改；真源在数据平台 relationship_events，这里是本地镜像。
        """
        hid = "H-" + uuid.uuid4().hex[:16]
        with self._write() as conn:
            conn.execute("""
                INSERT INTO relationship_history(history_id,subject_id,object_id,
                    event_type,summary,trust_delta,intimacy_delta,evidence,
                    trust_after,source_event_id,recorded_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)
            """, (hid, str(subject_id), str(object_id), str(event_type or "INTERACTION"),
                  str(summary or "")[:2000],
                  None if trust_delta is None else float(trust_delta),
                  None if intimacy_delta is None else float(intimacy_delta),
                  str(evidence or "")[:4000],
                  None if trust_after is None else max(0.0, min(100.0, float(trust_after))),
                  str(source_event_id) if source_event_id else None,
                  float(occurred_at or time.time())))
        return self.get_history(hid)

    def get_history(self, history_id):
        with self._lock:
            return self._decode(self._conn.execute(
                "SELECT * FROM relationship_history WHERE history_id=?",
                (str(history_id),)).fetchone())

    def list_history(self, subject_id=None, object_id=None, event_type=None, limit=100):
        clauses, args = [], []
        if subject_id:
            clauses.append("subject_id=?")
            args.append(str(subject_id))
        if object_id:
            clauses.append("object_id=?")
            args.append(str(object_id))
        if event_type:
            clauses.append("event_type=?")
            args.append(str(event_type))
        sql = "SELECT * FROM relationship_history"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY recorded_at DESC LIMIT ?"
        args.append(max(1, min(int(limit), 500)))
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
        return [self._decode(row) for row in rows]

    def latest_trust(self, subject_id, object_id):
        """关系当前信任（0-100 口径）：优先最近一次带 trust_after 的历史。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT trust_after FROM relationship_history "
                "WHERE subject_id=? AND object_id=? AND trust_after IS NOT NULL "
                "ORDER BY recorded_at DESC LIMIT 1",
                (str(subject_id), str(object_id))).fetchone()
            if row is not None and row["trust_after"] is not None:
                return float(row["trust_after"])
        edges = self.list_relationships(subject_id, include_inactive=True)
        for edge in edges:
            other = edge["object_id"] if edge["subject_id"] == str(subject_id) else edge["subject_id"]
            if str(other) == str(object_id):
                return float(edge["trust"])
        return None

    def apply_trust_sync(self, subject_id, object_id, trust_01, *,
                         source="platform_sync", min_delta=0.5):
        """平台信任单向同步（T25：真源在平台，本地只接收不反写）。

        ``trust_01`` 是 0-1 口径（平台 trust_level）；本地边用 0-100 口径。
        变化不足 ``min_delta``（0-100 口径）不写历史，避免同步刷屏。
        """
        target = max(0.0, min(100.0, float(trust_01) * 100.0))
        current = self.latest_trust(subject_id, object_id)
        updated = False
        delta = None
        if current is None or abs(target - current) >= float(min_delta):
            edges = self.list_relationships(subject_id, include_inactive=True)
            for edge in edges:
                if str(subject_id) in (edge["subject_id"], edge["object_id"]) and \
                        str(object_id) in (edge["subject_id"], edge["object_id"]):
                    delta = target - float(edge["trust"])
                    self.set_relationship(edge["subject_id"], edge["object_id"],
                                          edge["relation_type"],
                                          familiarity=edge["familiarity"],
                                          trust=target,
                                          confidence=edge["confidence"],
                                          source=edge["source"], note=edge["note"],
                                          status=edge["status"])
                    updated = True
                    break
        if updated:
            self.record_history_event(
                subject_id, object_id, "TRUST_SYNC",
                summary=f"平台信任单向同步（{source}）",
                trust_delta=(delta / 100.0) if delta is not None else None,
                trust_after=target, source_event_id=None)
        return {"updated": updated, "trust": target,
                "delta": delta, "previous": current}

    def record_conflict(self, subject_id, object_id, *, kind="MISUNDERSTANDING",
                        severity="MEDIUM", summary="", trust_after=None,
                        source_event_id=None):
        """本地冲突入账（蓝图 ⑧）：误会可产生；平台侧 POST /v1/social/conflict 对应。"""
        return self.record_history_event(
            subject_id, object_id, "CONFLICT",
            summary=f"[{kind}/{severity}] {summary}",
            trust_after=trust_after, source_event_id=source_event_id)

    def record_repair(self, subject_id, object_id, *, evidence, summary="",
                      trust_after=None, source_event_id=None):
        """本地修复入账（蓝图 ⑨）：修复必须留证据，不可跳过。"""
        ev = str(evidence or "").strip()
        if not ev:
            raise ValueError("repair_requires_evidence")
        return self.record_history_event(
            subject_id, object_id, "REPAIR", summary=summary,
            evidence=ev, trust_after=trust_after, source_event_id=source_event_id)

    def import_legacy(self, profiles=None, relations=None):
        """Idempotently import Terminal's old UID graph without importing its private user-affection state."""
        profile_rows = profiles if isinstance(profiles, list) else []
        relation_rows = relations if isinstance(relations, list) else []
        people_count = edge_count = 0
        for row in profile_rows:
            if not isinstance(row, dict):
                continue
            uid = str(row.get("uid") or "").strip()
            if not uid or uid in ("bot", "self"):
                continue
            name = str(row.get("alias") or row.get("name") or "").strip() or uid
            self.upsert_person(name, person_id=uid, aliases=[row.get("name"), row.get("alias")],
                               entity_type="person",
                               attributes={"legacy_uid": uid})
            people_count += 1
        for row in relation_rows:
            if not isinstance(row, dict):
                continue
            a = str(row.get("a_uid") or "").strip()
            b = str(row.get("b_uid") or "").strip()
            if not a or not b or a in ("bot", "self") or b in ("bot", "self"):
                continue
            for pid in (a, b):
                if not self.get_person(pid):
                    self.upsert_person(pid, person_id=pid, attributes={"legacy_uid": pid})
            self.set_relationship(a, b, str(row.get("relation") or "朋友"),
                                  source="terminal_legacy", note=str(row.get("note") or ""))
            edge_count += 1
        return {"people_imported": people_count, "relationships_imported": edge_count}

    def snapshot(self):
        with self._lock:
            counts = {}
            for table in ("people", "relationships", "interactions", "social_events",
                          "relationship_history"):
                counts[table] = int(self._conn.execute("SELECT COUNT(*) FROM " + table).fetchone()[0])
        return {"database": os.path.basename(self.path), "counts": counts}

    def close(self):
        with self._lock:
            self._conn.close()
