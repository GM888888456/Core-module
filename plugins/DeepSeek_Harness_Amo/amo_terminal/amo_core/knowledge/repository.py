# -*- coding: utf-8 -*-
"""AKC 仓储层：只拼 SQL、只做行↔字典，不含业务判断。

为什么单独一层：

- service 需要**多表原子写**（entries + versions + events + sources 一个事务），
  所以每个写方法都接受可选 ``conn``；给了就加入调用方事务，没给就自己开一个。
- SQL 集中在一处，P4 加 FTS5、P6 加统计都不用满仓库找字符串。
- 不做「顺手校验」：枚举/作用域/保护的判断在 service 与 guard 里，这里只保证
  拼出来的 SQL 参数化、不拼值。

一个坑记一下：``KnowledgeDB.transaction()`` 是 ``BEGIN IMMEDIATE``，
**不能嵌套**（SQLite 不允许事务里再 BEGIN）。所以仓储方法一旦收到 ``conn``
就只用 ``conn.execute``，绝不再开事务。
"""

from __future__ import annotations

import json
import re
import sqlite3

__all__ = ["KnowledgeRepository"]

#: 允许作为筛选/分组用的列（防注入：列名只能来自白名单）
FILTER_COLUMNS = (
    "id", "category", "topic", "status", "source_type", "source_id",
    "scope_type", "scope_id", "protection", "authority", "content_hash",
    "verification_level", "version", "created_at", "updated_at", "learned_at",
)

#: update/verify/archive 这类写操作允许改的列（与筛选白名单分开：
#: content/title/summary/confidence/metadata 能写，但不是筛选条件）
WRITABLE_COLUMNS = (
    "category", "topic", "title", "content", "summary", "status", "confidence",
    "verification_level", "scope_type", "scope_id", "protection", "authority",
    "content_hash", "version", "source_id", "created_at", "updated_at",
    "observed_at", "learned_at", "verified_at", "last_accessed_at", "expires_at",
    "metadata",
)

#: P2 的临时排序：状态优先 → 验证等级 → 新鲜度。真正的相关性排序在 P4。
_STATUS_RANK = ("CASE status WHEN 'active' THEN 0 WHEN 'unverified' THEN 1 "
                "WHEN 'candidate' THEN 2 WHEN 'conflicted' THEN 3 "
                "WHEN 'superseded' THEN 4 WHEN 'archived' THEN 5 ELSE 6 END")
_VERIFY_RANK = ("CASE verification_level WHEN 'user_confirmed' THEN 0 "
                "WHEN 'tool_verified' THEN 1 WHEN 'document_verified' THEN 2 "
                "WHEN 'multi_source' THEN 3 WHEN 'single_source' THEN 4 ELSE 5 END")

ORDERS = {
    "default": "%s, %s, updated_at DESC, id DESC" % (_STATUS_RANK, _VERIFY_RANK),
    "recent": "updated_at DESC, id DESC",
    "confidence": "confidence DESC, updated_at DESC",
    "verified": "%s, updated_at DESC" % _VERIFY_RANK,
}


def _escape_like(text: str) -> str:
    return (str(text).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_"))


class KnowledgeRepository:
    def __init__(self, db):
        self.db = db

    # ── 行转换 ────────────────────────────────────────────────────
    @staticmethod
    def _entry(row) -> dict:
        if row is None:
            return {}
        data = dict(row)
        try:
            data["metadata"] = json.loads(data.get("metadata") or "{}")
        except (TypeError, ValueError):
            data["metadata"] = {}
        return data

    @staticmethod
    def _plain(row) -> dict:
        return dict(row) if row is not None else {}

    # ── 写：来源 ──────────────────────────────────────────────────
    def insert_source(self, row: dict, conn=None) -> None:
        columns = list(row.keys())
        sql = "INSERT INTO knowledge_sources (%s) VALUES (%s)" % (
            ", ".join(columns), ", ".join("?" for _ in columns))
        self._write(conn, sql, tuple(row[column] for column in columns))

    def set_entry_source(self, knowledge_id: str, source_id: str, conn=None) -> None:
        self._write(conn, "UPDATE knowledge_entries SET source_id = ? WHERE id = ?",
                    (source_id, knowledge_id))

    def get_source(self, source_id: str) -> dict:
        row = self.db.fetchone("SELECT * FROM knowledge_sources WHERE id = ?", (source_id,))
        return self._plain(row)

    def sources_of(self, knowledge_id: str) -> list:
        rows = self.db.fetchall(
            "SELECT * FROM knowledge_sources WHERE knowledge_id = ? OR id = "
            "(SELECT source_id FROM knowledge_entries WHERE id = ?) "
            "ORDER BY collected_at ASC", (knowledge_id, knowledge_id))
        return [self._plain(row) for row in rows]

    # ── 写：知识主表 ──────────────────────────────────────────────
    def insert_entry(self, row: dict, conn=None) -> None:
        columns = list(row.keys())
        sql = "INSERT INTO knowledge_entries (%s) VALUES (%s)" % (
            ", ".join(columns), ", ".join("?" for _ in columns))
        self._write(conn, sql, tuple(row[column] for column in columns))

    def update_entry(self, knowledge_id: str, fields: dict, conn=None) -> None:
        columns = [column for column in fields.keys() if column in WRITABLE_COLUMNS]
        unknown = set(fields) - set(columns)
        if unknown:
            raise ValueError("不允许更新的列：%s" % ", ".join(sorted(unknown)))
        if not columns:
            return
        assignments = ", ".join("%s = ?" % column for column in columns)
        self._write(conn, "UPDATE knowledge_entries SET %s WHERE id = ?" % assignments,
                    tuple(fields[column] for column in columns) + (knowledge_id,))

    def delete_entry(self, knowledge_id: str, conn=None) -> None:
        """物理删除：只给测试/管理用；服务层一律走 archive（逻辑删除）。"""
        self._write(conn, "DELETE FROM knowledge_entries WHERE id = ?", (knowledge_id,))

    # ── 读：知识 ──────────────────────────────────────────────────
    def get_entry(self, knowledge_id: str, include_deleted: bool = False) -> dict:
        row = self.db.fetchone("SELECT * FROM knowledge_entries WHERE id = ?", (knowledge_id,))
        data = self._entry(row)
        if not data:
            return {}
        if not include_deleted and data.get("status") == "deleted":
            return {}
        return data

    def find_by_hash(self, content_hash: str, scope_type: str, scope_id: str) -> dict:
        row = self.db.fetchone(
            "SELECT * FROM knowledge_entries WHERE content_hash = ? AND scope_type = ? "
            "AND scope_id = ? AND status NOT IN ('deleted', 'archived') "
            "ORDER BY created_at ASC LIMIT 1",
            (content_hash, scope_type, scope_id or ""))
        return self._entry(row)

    def search(self, where: str, params: list, limit: int = 10, offset: int = 0,
               order: str = "default") -> list:
        clause = (" WHERE " + where) if where else ""
        sql = ("SELECT * FROM knowledge_entries%s ORDER BY %s LIMIT ? OFFSET ?"
               % (clause, ORDERS.get(order, ORDERS["default"])))
        rows = self.db.fetchall(sql, tuple(params) + (int(limit), int(offset)))
        return [self._entry(row) for row in rows]

    def count_entries(self, where: str, params: list) -> int:
        clause = (" WHERE " + where) if where else ""
        return int(self.db.scalar("SELECT COUNT(*) FROM knowledge_entries%s" % clause,
                                  tuple(params), 0) or 0)

    # ── 版本 ──────────────────────────────────────────────────────
    def insert_version(self, row: dict, conn=None) -> None:
        columns = list(row.keys())
        sql = "INSERT INTO knowledge_versions (%s) VALUES (%s)" % (
            ", ".join(columns), ", ".join("?" for _ in columns))
        self._write(conn, sql, tuple(row[column] for column in columns))

    def versions_of(self, knowledge_id: str, limit: int = 50) -> list:
        rows = self.db.fetchall(
            "SELECT * FROM knowledge_versions WHERE knowledge_id = ? "
            "ORDER BY version DESC LIMIT ?", (knowledge_id, int(limit)))
        return [self._plain(row) for row in rows]

    # ── 关联 ──────────────────────────────────────────────────────
    def insert_relation(self, row: dict, conn=None) -> None:
        columns = list(row.keys())
        sql = "INSERT OR IGNORE INTO knowledge_relations (%s) VALUES (%s)" % (
            ", ".join(columns), ", ".join("?" for _ in columns))
        self._write(conn, sql, tuple(row[column] for column in columns))

    def get_relation(self, source_id: str, target_id: str, relation_type: str) -> dict:
        row = self.db.fetchone(
            "SELECT * FROM knowledge_relations WHERE source_knowledge_id = ? "
            "AND target_knowledge_id = ? AND relation_type = ?",
            (source_id, target_id, relation_type))
        return self._plain(row)

    def relations_of(self, knowledge_id: str, limit: int = 50) -> list:
        rows = self.db.fetchall(
            "SELECT r.*, s.title AS source_title, t.title AS target_title "
            "FROM knowledge_relations r "
            "JOIN knowledge_entries s ON s.id = r.source_knowledge_id "
            "JOIN knowledge_entries t ON t.id = r.target_knowledge_id "
            "WHERE r.source_knowledge_id = ? OR r.target_knowledge_id = ? "
            "ORDER BY r.created_at DESC LIMIT ?",
            (knowledge_id, knowledge_id, int(limit)))
        return [self._plain(row) for row in rows]

    # ── 学习事件 ──────────────────────────────────────────────────
    def insert_event(self, row: dict, conn=None) -> None:
        columns = list(row.keys())
        sql = "INSERT INTO learning_events (%s) VALUES (%s)" % (
            ", ".join(columns), ", ".join("?" for _ in columns))
        self._write(conn, sql, tuple(row[column] for column in columns))

    def events_of(self, knowledge_id: str, limit: int = 20) -> list:
        rows = self.db.fetchall(
            "SELECT * FROM learning_events WHERE knowledge_id = ? "
            "ORDER BY created_at DESC LIMIT ?", (knowledge_id, int(limit)))
        return [self._plain(row) for row in rows]

    # ── 访问日志 ──────────────────────────────────────────────────
    def insert_access(self, row: dict, conn=None) -> None:
        columns = list(row.keys())
        sql = "INSERT INTO knowledge_access_logs (%s) VALUES (%s)" % (
            ", ".join(columns), ", ".join("?" for _ in columns))
        self._write(conn, sql, tuple(row[column] for column in columns))

    # ── 统计 ──────────────────────────────────────────────────────
    def counts_by(self, column: str) -> dict:
        if column not in FILTER_COLUMNS:
            raise ValueError("不允许分组的列：%r" % column)
        rows = self.db.fetchall(
            "SELECT %s AS key, COUNT(*) AS total FROM knowledge_entries "
            "GROUP BY %s ORDER BY total DESC" % (column, column))
        return {str(row["key"]): int(row["total"]) for row in rows}

    # ── 全文检索（FTS5 trigram，v2） ─────────────────────────────
    @staticmethod
    def fts_query(query: str) -> str:
        """把用户输入变成安全的 MATCH 表达式：分词后逐词加引号，AND 连接。"""
        parts = [item for item in re.split(r"\s+", str(query or "").strip()) if item]
        return " AND ".join('"' + item.replace('"', '""') + '"' for item in parts)

    def search_fts(self, query: str, where: str, params: list, limit: int = 10,
                   offset: int = 0) -> tuple:
        """返回 ``(按相关度排序的 rows, 总数)``。

        ``where`` 是 ``knowledge_entries`` 的条件（不带表别名），放进子查询里，
        这样 FTS 与作用域过滤都生效，且不会因为 join 出现同名列歧义。
        """
        match = self.fts_query(query)
        if not match:
            return [], 0
        inner = ("SELECT id FROM knowledge_entries" + (" WHERE " + where if where else ""))
        base = ("FROM knowledge_fts WHERE knowledge_fts MATCH ? "
                "AND entry_id IN (" + inner + ")")
        total = int(self.db.scalar("SELECT COUNT(*) " + base, tuple([match] + list(params)),
                                   0) or 0)
        ranked = self.db.fetchall(
            "SELECT entry_id, bm25(knowledge_fts) AS rank " + base +
            " ORDER BY rank LIMIT ? OFFSET ?",
            tuple([match] + list(params) + [int(limit), int(offset)]))
        if not ranked:
            return [], total
        ids = [row["entry_id"] for row in ranked]
        rows = self.db.fetchall(
            "SELECT * FROM knowledge_entries WHERE id IN (%s)" % ", ".join("?" for _ in ids),
            tuple(ids))
        by_id = {row["id"]: self._entry(row) for row in rows}
        ordered = []
        for position, entry_id in enumerate(ids):
            row = by_id.get(entry_id)
            if row is None:
                continue
            row["fts_rank"] = float(ranked[position]["rank"])
            ordered.append(row)
        return ordered, total


    # ── 冲突 ──────────────────────────────────────────────────────
    def insert_conflict(self, row: dict, conn=None) -> None:
        columns = list(row.keys())
        sql = "INSERT INTO knowledge_conflicts (%s) VALUES (%s)" % (
            ", ".join(columns), ", ".join("?" for _ in columns))
        self._write(conn, sql, tuple(row[column] for column in columns))

    def get_conflict(self, conflict_id: str) -> dict:
        row = self.db.fetchone("SELECT * FROM knowledge_conflicts WHERE id = ?", (conflict_id,))
        return self._plain(row)

    def open_conflicts(self, limit: int = 20) -> list:
        rows = self.db.fetchall(
            "SELECT * FROM knowledge_conflicts WHERE status = 'open' "
            "ORDER BY created_at DESC LIMIT ?", (int(limit),))
        return [self._plain(row) for row in rows]

    # ── 学习任务（重试用） ────────────────────────────────────────
    def insert_task(self, row: dict, conn=None) -> None:
        columns = list(row.keys())
        sql = "INSERT INTO learning_tasks (%s) VALUES (%s)" % (
            ", ".join(columns), ", ".join("?" for _ in columns))
        self._write(conn, sql, tuple(row[column] for column in columns))

    def claim_tasks(self, limit: int = 5) -> list:
        """取出可重试的任务：待处理，或失败但还有次数。"""
        rows = self.db.fetchall(
            "SELECT * FROM learning_tasks WHERE status IN ('pending', 'failed') "
            "AND attempts < max_attempts ORDER BY priority DESC, created_at ASC LIMIT ?",
            (int(limit),))
        return [self._plain(row) for row in rows]

    def update_task(self, task_id: str, fields: dict, conn=None) -> None:
        if not fields:
            return
        allowed = ("status", "progress", "attempts", "last_error", "updated_at",
                   "started_at", "finished_at", "metadata")
        columns = [column for column in fields if column in allowed]
        if not columns:
            return
        assignments = ", ".join("%s = ?" % column for column in columns)
        self._write(conn, "UPDATE learning_tasks SET %s WHERE id = ?" % assignments,
                    tuple(fields[column] for column in columns) + (task_id,))


    # ── 内部 ──────────────────────────────────────────────────────
    def _write(self, conn, sql: str, params: tuple) -> None:
        if conn is not None:
            conn.execute(sql, params)
            return
        with self.db.transaction() as own:
            own.execute(sql, params)

    def table_counts(self) -> dict:
        from . import schema

        data = {}
        for table in schema.TABLES:
            try:
                data[table] = self.db.count(table)
            except sqlite3.Error as exc:
                data[table] = "error: %s" % exc
        return data
