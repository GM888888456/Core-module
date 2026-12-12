# -*- coding: utf-8 -*-
"""AKC 数据库结构（schema v1）。

三条规矩：

1. **13 张表，一张不多**：FTS5 虚表与向量索引在 P4 作为 schema v2 的迁移加进来，
   这样「迁移机制」第一次被真实使用，而不是只在测试里跑假迁移。
2. **枚举不进注释进 CHECK**：所有枚举列的合法值由 ``enums.py`` 生成
   （``_check(KnowledgeStatus)``），SQL 里不手写第二份字符串列表。
3. **时间是 UTC Unix 毫秒，整数**：主键用 TEXT（``<毫秒>-<uuid>``，见 models.py）；
   时间一律由写入层生成，不让模型编。

字段与需求文档的差异只有一处必要增补：``knowledge_entries.protection``
和 ``authority``——前者给「核心人格/关系不可被普通学习覆盖」留位置，
后者给「世界观引用 authority=external」留位置。其余字段与文档一一对应。
"""

from __future__ import annotations

from .enums import (
    KnowledgeAccessAction,
    KnowledgeAuthority,
    KnowledgeCategory,
    KnowledgeConflictStatus,
    KnowledgeConflictType,
    KnowledgeOperation,
    KnowledgeProtection,
    KnowledgeRelationType,
    KnowledgeScope,
    KnowledgeSourceType,
    KnowledgeStatus,
    LearningEventType,
    LearningTaskStatus,
    VerificationLevel,
    values,
)

__all__ = ["DDL_STATEMENTS", "FTS_STATEMENTS", "FTS_TABLES", "INDEX_STATEMENTS",
           "SCHEMA_VERSION", "TABLES"]

#: 当前 schema 版本（= migrations.HEAD_VERSION，两处由 tests 校验一致）
#: v1 = 13 张表；v2 = FTS5 全文索引（P4 加，见 migrations.py）
SCHEMA_VERSION = 2

#: 13 张表，顺序即建表顺序（被引用的表在前）
TABLES = (
    "schema_migrations",
    "knowledge_sources",
    "knowledge_entries",
    "knowledge_versions",
    "knowledge_relations",
    "knowledge_conflicts",
    "learning_events",
    "learning_tasks",
    "knowledge_access_logs",
    "knowledge_enum_registry",
    "knowledge_embeddings",
    "knowledge_tags",
    "knowledge_entry_tags",
)


def _check(enum_cls, column: str) -> str:
    """生成 ``CHECK (column IN (...))``，值来自枚举。"""
    body = ", ".join("'%s'" % value for value in values(enum_cls))
    return "CHECK (%s IN (%s))" % (column, body)


_CATEGORY = _check(KnowledgeCategory, "category")
_SOURCE_TYPE = _check(KnowledgeSourceType, "source_type")
_STATUS = _check(KnowledgeStatus, "status")
_VERIFICATION = _check(VerificationLevel, "verification_level")
_OPERATION = _check(KnowledgeOperation, "operation")
_SCOPE = _check(KnowledgeScope, "scope_type")
_PROTECTION = _check(KnowledgeProtection, "protection")
_AUTHORITY = _check(KnowledgeAuthority, "authority")
_RELATION = _check(KnowledgeRelationType, "relation_type")
_CONFLICT_TYPE = _check(KnowledgeConflictType, "conflict_type")
_CONFLICT_STATUS = _check(KnowledgeConflictStatus, "status")
_EVENT_TYPE = _check(LearningEventType, "event_type")
_TASK_STATUS = _check(LearningTaskStatus, "status")
_ACCESS_ACTION = _check(KnowledgeAccessAction, "action")


DDL_STATEMENTS = (
    # ── 0. 结构迁移台账（必须最先存在，迁移器自己要用） ──────────────
    """
    CREATE TABLE IF NOT EXISTS schema_migrations (
        version     INTEGER PRIMARY KEY,
        name        TEXT    NOT NULL,
        applied_at  INTEGER NOT NULL,
        duration_ms INTEGER NOT NULL DEFAULT 0,
        checksum    TEXT    NOT NULL DEFAULT ''
    )
    """,
    # ── 1. 来源：每条知识都能追到「哪里来的、什么时候采的」 ────────────
    """
    CREATE TABLE IF NOT EXISTS knowledge_sources (
        id             TEXT    PRIMARY KEY,
        -- 同一个条目可以有多个来源（去重时「只增加来源」就落在这里）；
        -- entries.source_id 记的是**主来源**，这里记的是全部来源。
        knowledge_id   TEXT    REFERENCES knowledge_entries(id) ON DELETE CASCADE,
        source_type    TEXT    NOT NULL %s,
        origin_id      TEXT    NOT NULL DEFAULT '',
        source_name    TEXT    NOT NULL DEFAULT '',
        source_excerpt TEXT    NOT NULL DEFAULT '',
        source_hash    TEXT    NOT NULL DEFAULT '',
        authority      TEXT    NOT NULL DEFAULT 'internal' %s,
        observed_at    INTEGER,
        collected_at   INTEGER NOT NULL,
        metadata       TEXT    NOT NULL DEFAULT '{}'
    )
    """
    % (_SOURCE_TYPE, _AUTHORITY),
    # ── 2. 知识主表 ─────────────────────────────────────────────────
    """
    CREATE TABLE IF NOT EXISTS knowledge_entries (
        id                 TEXT    PRIMARY KEY,
        category           TEXT    NOT NULL %s,
        topic              TEXT    NOT NULL DEFAULT '',
        title              TEXT    NOT NULL DEFAULT '',
        content            TEXT    NOT NULL,
        summary            TEXT    NOT NULL DEFAULT '',
        source_type        TEXT    NOT NULL %s,
        source_id          TEXT    REFERENCES knowledge_sources(id) ON DELETE SET NULL,
        status             TEXT    NOT NULL DEFAULT 'candidate' %s,
        confidence         REAL    NOT NULL DEFAULT 0.0
                                   CHECK (confidence >= 0.0 AND confidence <= 1.0),
        verification_level TEXT    NOT NULL DEFAULT 'none' %s,
        scope_type         TEXT    NOT NULL DEFAULT 'global' %s,
        scope_id           TEXT    NOT NULL DEFAULT '',
        protection         TEXT    NOT NULL DEFAULT 'normal' %s,
        authority          TEXT    NOT NULL DEFAULT 'internal' %s,
        content_hash       TEXT    NOT NULL DEFAULT '',
        version            INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
        created_at         INTEGER NOT NULL CHECK (created_at > 0),
        updated_at         INTEGER NOT NULL CHECK (updated_at > 0),
        observed_at        INTEGER,
        learned_at         INTEGER NOT NULL,
        verified_at        INTEGER,
        last_accessed_at   INTEGER,
        expires_at         INTEGER,
        metadata           TEXT    NOT NULL DEFAULT '{}'
    )
    """
    % (_CATEGORY, _SOURCE_TYPE, _STATUS, _VERIFICATION, _SCOPE, _PROTECTION, _AUTHORITY),
    # ── 3. 版本：改知识只能追加，不能覆盖历史 ─────────────────────────
    """
    CREATE TABLE IF NOT EXISTS knowledge_versions (
        id           TEXT    PRIMARY KEY,
        knowledge_id TEXT    NOT NULL REFERENCES knowledge_entries(id) ON DELETE CASCADE,
        version      INTEGER NOT NULL CHECK (version >= 1),
        old_content  TEXT    NOT NULL DEFAULT '',
        new_content  TEXT    NOT NULL DEFAULT '',
        operation    TEXT    NOT NULL %s,
        reason       TEXT    NOT NULL DEFAULT '',
        source_id    TEXT    REFERENCES knowledge_sources(id) ON DELETE SET NULL,
        changed_at   INTEGER NOT NULL,
        metadata     TEXT    NOT NULL DEFAULT '{}',
        UNIQUE (knowledge_id, version)
    )
    """
    % _OPERATION,
    # ── 4. 关联 ────────────────────────────────────────────────────
    """
    CREATE TABLE IF NOT EXISTS knowledge_relations (
        id                   TEXT    PRIMARY KEY,
        source_knowledge_id  TEXT    NOT NULL REFERENCES knowledge_entries(id) ON DELETE CASCADE,
        target_knowledge_id  TEXT    NOT NULL REFERENCES knowledge_entries(id) ON DELETE CASCADE,
        relation_type        TEXT    NOT NULL %s,
        confidence           REAL    NOT NULL DEFAULT 0.5
                                     CHECK (confidence >= 0.0 AND confidence <= 1.0),
        created_at           INTEGER NOT NULL,
        CHECK (source_knowledge_id <> target_knowledge_id),
        UNIQUE (source_knowledge_id, target_knowledge_id, relation_type)
    )
    """
    % _RELATION,
    # ── 5. 冲突：新旧矛盾时双方都留，不覆盖 ─────────────────────────
    """
    CREATE TABLE IF NOT EXISTS knowledge_conflicts (
        id                    TEXT    PRIMARY KEY,
        knowledge_id          TEXT    NOT NULL REFERENCES knowledge_entries(id) ON DELETE CASCADE,
        other_knowledge_id    TEXT    REFERENCES knowledge_entries(id) ON DELETE SET NULL,
        conflict_type         TEXT    NOT NULL DEFAULT 'value_conflict' %s,
        detail                TEXT    NOT NULL DEFAULT '',
        status                TEXT    NOT NULL DEFAULT 'open' %s,
        resolution            TEXT    NOT NULL DEFAULT '',
        resolved_knowledge_id TEXT    REFERENCES knowledge_entries(id) ON DELETE SET NULL,
        created_at            INTEGER NOT NULL,
        resolved_at           INTEGER,
        metadata              TEXT    NOT NULL DEFAULT '{}'
    )
    """
    % (_CONFLICT_TYPE, _CONFLICT_STATUS),
    # ── 6. 学习事件：为什么学了 / 为什么没入库 ───────────────────────
    """
    CREATE TABLE IF NOT EXISTS learning_events (
        id           TEXT    PRIMARY KEY,
        event_type   TEXT    NOT NULL %s,
        source_type  TEXT    %s,
        source_id    TEXT,
        knowledge_id TEXT    REFERENCES knowledge_entries(id) ON DELETE SET NULL,
        result       TEXT    NOT NULL DEFAULT '',
        reason       TEXT    NOT NULL DEFAULT '',
        created_at   INTEGER NOT NULL,
        duration_ms  INTEGER NOT NULL DEFAULT 0,
        metadata     TEXT    NOT NULL DEFAULT '{}'
    )
    """
    % (_EVENT_TYPE, _SOURCE_TYPE),
    # ── 7. 自主学习任务 ────────────────────────────────────────────
    """
    CREATE TABLE IF NOT EXISTS learning_tasks (
        id           TEXT    PRIMARY KEY,
        task_type    TEXT    NOT NULL DEFAULT '',
        title        TEXT    NOT NULL DEFAULT '',
        goal         TEXT    NOT NULL DEFAULT '',
        status       TEXT    NOT NULL DEFAULT 'pending' %s,
        progress     REAL    NOT NULL DEFAULT 0.0
                             CHECK (progress >= 0.0 AND progress <= 1.0),
        priority     INTEGER NOT NULL DEFAULT 0,
        attempts     INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
        max_attempts INTEGER NOT NULL DEFAULT 3 CHECK (max_attempts >= 0),
        last_error   TEXT    NOT NULL DEFAULT '',
        created_at   INTEGER NOT NULL,
        updated_at   INTEGER NOT NULL,
        started_at   INTEGER,
        finished_at  INTEGER,
        metadata     TEXT    NOT NULL DEFAULT '{}'
    )
    """
    % _TASK_STATUS,
    # ── 8. 访问日志（采样写入，不是全量审计） ────────────────────────
    """
    CREATE TABLE IF NOT EXISTS knowledge_access_logs (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        knowledge_id TEXT    REFERENCES knowledge_entries(id) ON DELETE CASCADE,
        action       TEXT    NOT NULL %s,
        caller       TEXT    NOT NULL DEFAULT '',
        query        TEXT    NOT NULL DEFAULT '',
        created_at   INTEGER NOT NULL,
        metadata     TEXT    NOT NULL DEFAULT '{}'
    )
    """
    % _ACCESS_ACTION,
    # ── 9. 枚举注册表（启动时幂等灌入，供面板/排查用） ───────────────
    """
    CREATE TABLE IF NOT EXISTS knowledge_enum_registry (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        enum_name  TEXT    NOT NULL,
        enum_value TEXT    NOT NULL,
        is_active  INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
        note       TEXT    NOT NULL DEFAULT '',
        created_at INTEGER NOT NULL,
        updated_at INTEGER NOT NULL,
        UNIQUE (enum_name, enum_value)
    )
    """,
    # ── 10. 向量（P1 只建表不启用） ─────────────────────────────────
    """
    CREATE TABLE IF NOT EXISTS knowledge_embeddings (
        knowledge_id TEXT    PRIMARY KEY REFERENCES knowledge_entries(id) ON DELETE CASCADE,
        model        TEXT    NOT NULL DEFAULT '',
        dim          INTEGER NOT NULL DEFAULT 0 CHECK (dim >= 0),
        vec          BLOB,
        updated_at   INTEGER NOT NULL
    )
    """,
    # ── 11. 标签 ───────────────────────────────────────────────────
    """
    CREATE TABLE IF NOT EXISTS knowledge_tags (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        name       TEXT    NOT NULL UNIQUE,
        created_at INTEGER NOT NULL
    )
    """,
    # ── 12. 知识 × 标签 ────────────────────────────────────────────
    """
    CREATE TABLE IF NOT EXISTS knowledge_entry_tags (
        knowledge_id TEXT    NOT NULL REFERENCES knowledge_entries(id) ON DELETE CASCADE,
        tag_id       INTEGER NOT NULL REFERENCES knowledge_tags(id) ON DELETE CASCADE,
        created_at   INTEGER NOT NULL,
        PRIMARY KEY (knowledge_id, tag_id)
    )
    """,
)


#: FTS5 虚表（v2 加的，不进 v1 的 DDL——v1 已冻结，改它会破 checksum 测试）
#:
#: 用独立表而不是 external-content：主键是 TEXT id，独立表只需要 entry_id，
#: 触发器维护，删改都不会踩 rowid/内容同步的坑。
#: tokenize='trigram' 是中文能搜的关键（unicode61 会把整句当一个词）；
#: 代价是查询至少 3 个字符，1~2 字查询由 retriever 回落 LIKE。
FTS_TABLES = ("knowledge_fts",)

FTS_STATEMENTS = (
    """
    CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_fts USING fts5(
        entry_id UNINDEXED,
        title,
        summary,
        content,
        topic,
        tokenize='trigram'
    )
    """,
    "INSERT INTO knowledge_fts (entry_id, title, summary, content, topic) "
    "SELECT id, title, summary, content, topic FROM knowledge_entries",
    """
    CREATE TRIGGER IF NOT EXISTS knowledge_fts_ai AFTER INSERT ON knowledge_entries BEGIN
        INSERT INTO knowledge_fts (entry_id, title, summary, content, topic)
        VALUES (new.id, new.title, new.summary, new.content, new.topic);
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS knowledge_fts_au AFTER UPDATE ON knowledge_entries BEGIN
        DELETE FROM knowledge_fts WHERE entry_id = old.id;
        INSERT INTO knowledge_fts (entry_id, title, summary, content, topic)
        VALUES (new.id, new.title, new.summary, new.content, new.topic);
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS knowledge_fts_ad AFTER DELETE ON knowledge_entries BEGIN
        DELETE FROM knowledge_fts WHERE entry_id = old.id;
    END
    """,
)


INDEX_STATEMENTS = (
    "CREATE INDEX IF NOT EXISTS idx_src_origin ON knowledge_sources(source_type, origin_id)",
    "CREATE INDEX IF NOT EXISTS idx_src_hash ON knowledge_sources(source_hash)",
    "CREATE INDEX IF NOT EXISTS idx_src_collected ON knowledge_sources(collected_at)",
    "CREATE INDEX IF NOT EXISTS idx_src_knowledge ON knowledge_sources(knowledge_id)",
    "CREATE INDEX IF NOT EXISTS idx_entry_category ON knowledge_entries(category)",
    "CREATE INDEX IF NOT EXISTS idx_entry_status ON knowledge_entries(status)",
    "CREATE INDEX IF NOT EXISTS idx_entry_topic ON knowledge_entries(topic)",
    "CREATE INDEX IF NOT EXISTS idx_entry_scope ON knowledge_entries(scope_type, scope_id)",
    "CREATE INDEX IF NOT EXISTS idx_entry_source ON knowledge_entries(source_type, source_id)",
    "CREATE INDEX IF NOT EXISTS idx_entry_hash ON knowledge_entries(content_hash)",
    "CREATE INDEX IF NOT EXISTS idx_entry_updated ON knowledge_entries(updated_at)",
    "CREATE INDEX IF NOT EXISTS idx_entry_learned ON knowledge_entries(learned_at)",
    "CREATE INDEX IF NOT EXISTS idx_version_knowledge ON knowledge_versions(knowledge_id, version DESC)",
    "CREATE INDEX IF NOT EXISTS idx_relation_source ON knowledge_relations(source_knowledge_id, relation_type)",
    "CREATE INDEX IF NOT EXISTS idx_relation_target ON knowledge_relations(target_knowledge_id, relation_type)",
    "CREATE INDEX IF NOT EXISTS idx_conflict_status ON knowledge_conflicts(status, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_conflict_knowledge ON knowledge_conflicts(knowledge_id)",
    "CREATE INDEX IF NOT EXISTS idx_event_created ON learning_events(created_at)",
    "CREATE INDEX IF NOT EXISTS idx_event_knowledge ON learning_events(knowledge_id)",
    "CREATE INDEX IF NOT EXISTS idx_event_type ON learning_events(event_type, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_task_status ON learning_tasks(status, updated_at)",
    "CREATE INDEX IF NOT EXISTS idx_access_knowledge ON knowledge_access_logs(knowledge_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_access_caller ON knowledge_access_logs(caller, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_tag_name ON knowledge_tags(name)",
)
