# -*- coding: utf-8 -*-
"""Storage 存储层（方案 4.10）：SQLite + 文件系统，数据自主、可迁移、可备份、可恢复。

- SQLite 保存结构化数据（WAL）；文件系统保存图片/音频/文件附件与大对象；
- FTS5 全文检索索引（不可用时自动降级为 LIKE 检索，不阻塞启动）；
- 缓存与正式数据分离（cache/ 目录可随时清空，不进备份/导出）；
- schema 版本化：``schema_migrations`` 表记录已应用版本；
- 迁移前自动备份数据库文件，迁移失败回滚到备份并抛 MigrationError（带诊断 ID）；
- 导入/导出采用稳定 JSON 格式（zip 包 + manifest + SHA-256 校验）；
- 完整性检查：PRAGMA integrity_check + 行数核对。

独立运行（方案 0.3-1）：只用标准库 sqlite3，不依赖远端 DB/Redis/VPS。
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import threading
import time
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .errors import MigrationError, NotFoundError, StorageError, ValidationError
from .observability import StructuredLogger

SCHEMA_VERSION = 1

#: 方案 4.10 建议核心表
CORE_TABLES: Tuple[str, ...] = (
    "users", "profiles", "sessions", "messages", "message_parts", "summaries",
    "context_manifests", "tasks", "task_runs", "events", "providers",
    "provider_models", "plugins", "plugin_settings", "app_settings",
    "migrations", "attachments", "audit_records",
)

_SCHEMA_V1 = """
CREATE TABLE IF NOT EXISTS users (
    user_id TEXT PRIMARY KEY,
    display_name TEXT DEFAULT '',
    metadata_json TEXT DEFAULT '{}',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS profiles (
    profile_id TEXT PRIMARY KEY,
    user_id TEXT,
    kind TEXT NOT NULL DEFAULT 'default',
    data_json TEXT NOT NULL DEFAULT '{}',
    version INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
    provider_profile_id TEXT NOT NULL DEFAULT '',
    context_policy_id TEXT NOT NULL DEFAULT '',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    version INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_status ON sessions(status, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_sessions_owner ON sessions(owner_id, updated_at DESC);
CREATE TABLE IF NOT EXISTS messages (
    message_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    sender_id TEXT NOT NULL DEFAULT '',
    sender_name TEXT NOT NULL DEFAULT '',
    recipient_id TEXT NOT NULL DEFAULT '',
    platform TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'user_input',
    message_type TEXT NOT NULL DEFAULT 'text',
    reply_to TEXT NOT NULL DEFAULT '',
    thread_id TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'completed',
    model_processed INTEGER NOT NULL DEFAULT 0,
    token_usage_json TEXT NOT NULL DEFAULT '{}',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    sequence_number INTEGER NOT NULL,
    created_at REAL NOT NULL,
    received_at REAL NOT NULL,
    UNIQUE(session_id, sequence_number)
);
CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, sequence_number);
CREATE INDEX IF NOT EXISTS idx_messages_time ON messages(created_at);
CREATE TABLE IF NOT EXISTS message_parts (
    part_id TEXT PRIMARY KEY,
    message_id TEXT NOT NULL REFERENCES messages(message_id) ON DELETE CASCADE,
    part_order INTEGER NOT NULL,
    kind TEXT NOT NULL,
    data_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_parts_message ON message_parts(message_id, part_order);
CREATE TABLE IF NOT EXISTS summaries (
    summary_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    source_message_range_json TEXT NOT NULL DEFAULT '[]',
    source_message_ids_json TEXT NOT NULL DEFAULT '[]',
    summary_text TEXT NOT NULL DEFAULT '',
    summary_version INTEGER NOT NULL DEFAULT 1,
    model TEXT NOT NULL DEFAULT '',
    provider TEXT NOT NULL DEFAULT '',
    confidence REAL,
    coverage_json TEXT NOT NULL DEFAULT '{}',
    supersedes_summary_id TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_summaries_session ON summaries(session_id, updated_at DESC);
CREATE TABLE IF NOT EXISTS context_manifests (
    manifest_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL DEFAULT '',
    request_id TEXT NOT NULL DEFAULT '',
    provider TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    entries_json TEXT NOT NULL DEFAULT '[]',
    omitted_json TEXT NOT NULL DEFAULT '[]',
    token_budget_json TEXT NOT NULL DEFAULT '{}',
    actual_usage_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks (
    task_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    handler_ref TEXT NOT NULL DEFAULT '',
    schedule_json TEXT NOT NULL DEFAULT '{}',
    policy_json TEXT NOT NULL DEFAULT '{}',
    state TEXT NOT NULL DEFAULT 'pending',
    priority INTEGER NOT NULL DEFAULT 0,
    run_count INTEGER NOT NULL DEFAULT 0,
    last_run_at REAL,
    last_fire_key TEXT NOT NULL DEFAULT '',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS task_runs (
    run_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
    attempt INTEGER NOT NULL DEFAULT 1,
    fire_key TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'queued',
    started_at REAL,
    finished_at REAL,
    error TEXT NOT NULL DEFAULT '',
    details_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_task_runs_task ON task_runs(task_id, started_at DESC);
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT UNIQUE NOT NULL,
    schema_version INTEGER NOT NULL DEFAULT 1,
    event_type TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT '',
    target TEXT NOT NULL DEFAULT '',
    correlation_id TEXT NOT NULL DEFAULT '',
    occurred_at REAL NOT NULL,
    received_at REAL NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_events_type ON events(event_type, seq);
CREATE TABLE IF NOT EXISTS processed_events (
    event_id TEXT PRIMARY KEY,
    processed_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS providers (
    provider_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL DEFAULT 'openai_compatible',
    base_url TEXT NOT NULL DEFAULT '',
    auth_ref TEXT NOT NULL DEFAULT '',
    capabilities_json TEXT NOT NULL DEFAULT '[]',
    config_json TEXT NOT NULL DEFAULT '{}',
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS provider_models (
    model_id TEXT PRIMARY KEY,
    provider_id TEXT NOT NULL REFERENCES providers(provider_id) ON DELETE CASCADE,
    display_name TEXT NOT NULL DEFAULT '',
    capabilities_json TEXT NOT NULL DEFAULT '[]',
    config_json TEXT NOT NULL DEFAULT '{}',
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS plugins (
    plugin_id TEXT PRIMARY KEY,
    manifest_json TEXT NOT NULL DEFAULT '{}',
    state TEXT NOT NULL DEFAULT 'discovered',
    origin TEXT NOT NULL DEFAULT 'local',
    checksum TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    installed_at REAL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS plugin_settings (
    plugin_id TEXT NOT NULL,
    setting_key TEXT NOT NULL,
    value_json TEXT NOT NULL DEFAULT '{}',
    updated_at REAL NOT NULL,
    PRIMARY KEY (plugin_id, setting_key)
);
CREATE TABLE IF NOT EXISTS app_settings (
    setting_key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL DEFAULT '{}',
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS migrations (
    version INTEGER PRIMARY KEY,
    applied_at REAL NOT NULL,
    checksum TEXT NOT NULL DEFAULT '',
    backup_path TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS attachments (
    attachment_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL DEFAULT '',
    message_id TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'file',
    file_name TEXT NOT NULL DEFAULT '',
    mime_type TEXT NOT NULL DEFAULT '',
    size_bytes INTEGER NOT NULL DEFAULT 0,
    storage_path TEXT NOT NULL DEFAULT '',
    sha256 TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_attachments_session ON attachments(session_id, created_at DESC);
CREATE TABLE IF NOT EXISTS audit_records (
    audit_id TEXT PRIMARY KEY,
    actor TEXT NOT NULL DEFAULT '',
    action TEXT NOT NULL,
    target TEXT NOT NULL DEFAULT '',
    permitted INTEGER NOT NULL DEFAULT 1,
    detail_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_time ON audit_records(created_at DESC);
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at REAL NOT NULL
);
"""

_MIGRATIONS: Tuple[Tuple[int, str], ...] = ((1, _SCHEMA_V1),)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


@dataclass
class MigrationReport:
    from_version: int
    to_version: int
    applied: List[int] = field(default_factory=list)
    backup_path: str = ""
    rolled_back: bool = False


@dataclass
class IntegrityReport:
    ok: bool
    pragma_result: str = ""
    row_counts: Dict[str, int] = field(default_factory=dict)
    fts_available: bool = False
    checked_at: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "pragma_result": self.pragma_result,
            "row_counts": self.row_counts,
            "fts_available": self.fts_available,
            "checked_at": self.checked_at,
        }


class StorageEngine:
    """NEXORA 本地存储引擎：一切数据都在 data_dir 内，可整体迁移/备份/导出。

    目录布局（数据自主，方案 0.3-5）::

        data_dir/
          nexora.db          结构化数据（WAL）
          attachments/       附件与大对象（文件系统保存）
          cache/             缓存（与正式数据分离，可清空）
          logs/              日志
          exports/           用户触发的导出
          backups/           迁移前备份与定期备份
          runtime_state.json Runtime 状态快照（4.1 启动恢复用）
    """

    def __init__(self, data_dir: Any, *, logger: Optional[StructuredLogger] = None) -> None:
        self.data_dir = Path(data_dir)
        self.logger = logger
        self._lock = threading.RLock()
        self._conn: Optional[sqlite3.Connection] = None
        self._closed = True
        self.fts_available = False

    # -- 路径布局 ---------------------------------------------------------------

    @property
    def db_path(self) -> Path:
        return self.data_dir / "nexora.db"

    @property
    def attachments_dir(self) -> Path:
        return self.data_dir / "attachments"

    @property
    def cache_dir(self) -> Path:
        return self.data_dir / "cache"

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def exports_dir(self) -> Path:
        return self.data_dir / "exports"

    @property
    def backups_dir(self) -> Path:
        return self.data_dir / "backups"

    def ensure_layout(self) -> None:
        for d in (self.data_dir, self.attachments_dir, self.cache_dir,
                  self.logs_dir, self.exports_dir, self.backups_dir):
            d.mkdir(parents=True, exist_ok=True)

    # -- 连接与生命周期 ----------------------------------------------------------

    def connect(self) -> sqlite3.Connection:
        with self._lock:
            if self._conn is not None and not self._closed:
                return self._conn
            self.ensure_layout()
            conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA synchronous=NORMAL")
            self._conn = conn
            self._closed = False
            return conn

    def close(self) -> None:
        with self._lock:
            if self._conn is not None and not self._closed:
                try:
                    self._conn.commit()
                    self._conn.close()
                finally:
                    self._conn = None
                    self._closed = True

    @property
    def is_open(self) -> bool:
        return self._conn is not None and not self._closed

    # -- 通用访问 ---------------------------------------------------------------

    def execute(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            conn = self.connect()
            cur = conn.execute(sql, tuple(params))
            conn.commit()
            return cur

    def executemany(self, sql: str, rows: Iterable[Sequence[Any]]) -> None:
        with self._lock:
            conn = self.connect()
            conn.executemany(sql, [tuple(r) for r in rows])
            conn.commit()

    def query_all(self, sql: str, params: Sequence[Any] = ()) -> List[Dict[str, Any]]:
        with self._lock:
            cur = self.connect().execute(sql, tuple(params))
            return [dict(r) for r in cur.fetchall()]

    def query_one(self, sql: str, params: Sequence[Any] = ()) -> Optional[Dict[str, Any]]:
        with self._lock:
            cur = self.connect().execute(sql, tuple(params))
            row = cur.fetchone()
            return dict(row) if row is not None else None

    # -- 初始化与迁移（方案 4.10：版本化、迁移前备份、失败回滚） ---------------------

    def current_schema_version(self) -> int:
        row = self.query_one("SELECT MAX(version) AS v FROM schema_migrations")
        return int(row["v"]) if row and row["v"] is not None else 0

    def initialize(self) -> MigrationReport:
        """首次创建 schema 或把旧版本迁到最新；失败自动回滚到迁移前备份。"""
        self.connect()
        with self._lock:
            conn = self.connect()
            conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, applied_at REAL NOT NULL)"
            )
            conn.commit()
            from_v = self.current_schema_version()
            applied: List[int] = []
            backup_path = ""
            pending = [(v, sql) for (v, sql) in _MIGRATIONS if v > from_v]
            if not pending:
                return MigrationReport(from_v, max(from_v, SCHEMA_VERSION), [], "")
            if self.db_path.exists():
                stamp = time.strftime("%Y%m%d-%H%M%S")
                backup_path = str(self.backups_dir / f"nexora-pre-migration-{stamp}-v{from_v}.db")
                dst = sqlite3.connect(backup_path)
                with dst:
                    self.backup_to(dst)
                dst.close()
            try:
                for version, sql in pending:
                    conn.executescript(sql)
                    conn.execute(
                        "INSERT OR REPLACE INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                        (version, time.time()),
                    )
                    conn.execute(
                        "INSERT OR REPLACE INTO migrations(version, applied_at, checksum, backup_path) VALUES (?, ?, ?, ?)",
                        (version, time.time(), hashlib.sha256(sql.encode()).hexdigest()[:16], backup_path),
                    )
                    conn.commit()
                    applied.append(version)
                    if self.logger:
                        self.logger.info("storage", "schema migrated", version=version, to=SCHEMA_VERSION)
            except Exception as exc:  # 迁移失败：回滚
                if backup_path and Path(backup_path).exists():
                    self._restore_file_from(backup_path)
                raise MigrationError(
                    f"schema migration failed at v{pending[len(applied)] if applied else pending[0][0]}: {exc}",
                    module="storage",
                    suggestions=["恢复 backups/ 下最近一次迁移前备份后重试", "检查磁盘空间与文件权限"],
                    details={"applied": applied, "backup_path": backup_path, "error": str(exc)},
                ) from exc
            return MigrationReport(from_v, SCHEMA_VERSION, applied, backup_path)

    def _restore_file_from(self, backup: str) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                finally:
                    self._conn = None
            shutil.copyfile(backup, self.db_path)
            for suffix in ("-wal", "-shm"):
                p = Path(str(self.db_path) + suffix)
                if p.exists():
                    p.unlink()
            self.connect()

    def backup_to(self, dst_conn: sqlite3.Connection) -> None:
        """SQLite 在线备份 API（不阻塞写入）。"""
        with self._lock:
            self.connect()
            assert self._conn is not None
            self._conn.backup(dst_conn)

    def backup(self, tag: str = "") -> Path:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        name = f"nexora-{stamp}{('-' + tag) if tag else ''}.db"
        dest = self.backups_dir / name
        dst = sqlite3.connect(str(dest))
        try:
            self.backup_to(dst)
        finally:
            dst.close()
        if self.logger:
            self.logger.info("storage", "backup created", path=str(dest))
        return dest

    def restore(self, backup_path: Any) -> None:
        """从备份恢复（数据自主：恢复 = 用备份文件替换当前库）。"""
        backup_path = Path(backup_path)
        if not backup_path.exists():
            raise NotFoundError(f"backup not found: {backup_path}", module="storage")
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                finally:
                    self._conn = None
            shutil.copyfile(backup_path, self.db_path)
            for suffix in ("-wal", "-shm"):
                p = Path(str(self.db_path) + suffix)
                if p.exists():
                    p.unlink()
            self.connect()
        if self.logger:
            self.logger.info("storage", "restored from backup", path=str(backup_path))

    # -- 完整性检查（方案 4.10：定期完整性检查） ------------------------------------

    def integrity_check(self) -> IntegrityReport:
        with self._lock:
            conn = self.connect()
            cur = conn.execute("PRAGMA integrity_check")
            rows = [r[0] for r in cur.fetchall()]
            ok = len(rows) == 1 and rows[0] == "ok"
            counts: Dict[str, int] = {}
            for table in CORE_TABLES:
                try:
                    counts[table] = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
                except sqlite3.Error:
                    counts[table] = -1
            try:
                conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS _fts_probe USING fts5(x)")
                conn.execute("DROP TABLE _fts_probe")
                self.fts_available = True
            except sqlite3.Error:
                self.fts_available = False
            return IntegrityReport(ok=ok, pragma_result=";".join(rows), row_counts=counts, fts_available=self.fts_available)

    def diagnostic_status(self) -> Dict[str, Any]:
        """供诊断包引用：DB 状态 + 迁移记录（方案 4.11）。"""
        try:
            integ = self.integrity_check()
        except Exception as exc:
            integ = None
            integ_err = str(exc)
        else:
            integ_err = ""
        migrations = self.query_all("SELECT version, applied_at, checksum, backup_path FROM migrations ORDER BY version") if self.is_open else []
        return {
            "db_path": str(self.db_path),
            "schema_version": self.current_schema_version() if self.is_open else -1,
            "schema_version_latest": SCHEMA_VERSION,
            "open": self.is_open,
            "integrity": integ.to_dict() if integ else {"ok": False, "error": integ_err},
            "migrations": migrations,
            "data_dir": str(self.data_dir),
        }

    # -- FTS 全文检索（方案 4.4.6 第一阶段：SQLite FTS） ----------------------------

    _CJK_RE = None  # 懒编译

    def _has_cjk(self, query: str) -> bool:
        import re

        if self._CJK_RE is None:
            self._CJK_RE = re.compile(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]")
        return bool(self._CJK_RE.search(query))

    def ensure_fts(self) -> bool:
        """建 FTS 索引表：优先 trigram（子串/多语言友好），退回 unicode61，再退回无 FTS。"""
        with self._lock:
            conn = self.connect()
            for tokenize in ("trigram", "unicode61"):
                try:
                    token_clause = "" if tokenize == "unicode61" else f", tokenize='{tokenize}'"
                    conn.execute(
                        "CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts "
                        f"USING fts5(message_id UNINDEXED, session_id UNINDEXED, content{token_clause})"
                    )
                    conn.commit()
                    self.fts_available = True
                    self._fts_trigram = (tokenize == "trigram")
                    return True
                except sqlite3.Error:
                    continue
            self.fts_available = False
            return False

    def fts_index_message(self, message_id: str, session_id: str, content: str) -> None:
        if not self.ensure_fts():
            return
        with self._lock:
            conn = self.connect()
            conn.execute("DELETE FROM messages_fts WHERE message_id = ?", (message_id,))
            conn.execute(
                "INSERT INTO messages_fts(message_id, session_id, content) VALUES (?, ?, ?)",
                (message_id, session_id, content),
            )
            conn.commit()

    def fts_search(self, query: str, *, session_id: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        """检索：trigram FTS 可用且查询 ≥3 字符非 CJK 走 MATCH；否则 LIKE 兜底（中文/短词）。"""
        use_match = (
            self.fts_available
            and getattr(self, "_fts_trigram", False)
            and len(query) >= 3
            and not self._has_cjk(query)
        )
        if not use_match:
            sql = (
                "SELECT message_id, session_id, content FROM messages "
                "WHERE content LIKE ?" + (" AND session_id = ?" if session_id else "") + " LIMIT ?"
            )
            params: List[Any] = [f"%{query}%"] + ([session_id] if session_id else []) + [limit]
            rows = self.query_all(sql, params)
            return [{"message_id": r["message_id"], "session_id": r["session_id"], "snippet": r["content"][:200]} for r in rows]
        sql = (
            "SELECT message_id, session_id, snippet(messages_fts, 2, '[', ']', '…', 12) AS snippet "
            "FROM messages_fts WHERE messages_fts MATCH ?" + (" AND session_id = ?" if session_id else "") + " LIMIT ?"
        )
        params = [query] + ([session_id] if session_id else []) + [limit]
        return self.query_all(sql, params)

    # -- 应用设置 KV ---------------------------------------------------------------

    def get_setting(self, key: str, default: Any = None) -> Any:
        row = self.query_one("SELECT value_json FROM app_settings WHERE setting_key = ?", (key,))
        if row is None:
            return default
        try:
            return json.loads(row["value_json"])
        except (TypeError, json.JSONDecodeError):
            return default

    def set_setting(self, key: str, value: Any) -> None:
        self.execute(
            "INSERT INTO app_settings(setting_key, value_json, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(setting_key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
            (key, json.dumps(value, ensure_ascii=False), time.time()),
        )

    # -- 审计（方案 4.7/12：插件调用审计） -------------------------------------------

    def audit(self, actor: str, action: str, target: str = "", *, permitted: bool = True, **detail: Any) -> str:
        audit_id = "AUD-" + uuid.uuid4().hex[:12].upper()
        self.execute(
            "INSERT INTO audit_records(audit_id, actor, action, target, permitted, detail_json, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (audit_id, actor, action, target, 1 if permitted else 0,
             json.dumps(detail, ensure_ascii=False), time.time()),
        )
        return audit_id

    def recent_audit(self, limit: int = 100) -> List[Dict[str, Any]]:
        return self.query_all("SELECT * FROM audit_records ORDER BY created_at DESC LIMIT ?", (limit,))

    # -- 缓存清理（缓存与正式数据分离） ------------------------------------------------

    def purge_cache(self) -> int:
        removed = 0
        if self.cache_dir.exists():
            for p in sorted(self.cache_dir.iterdir(), reverse=True):
                if p.is_file():
                    p.unlink()
                    removed += 1
                elif p.is_dir():
                    shutil.rmtree(p)
                    removed += 1
        if self.logger:
            self.logger.info("storage", "cache purged", removed=removed)
        return removed

    # -- 导入导出（方案 4.10：稳定格式；方案 12：用户明确触发） --------------------------

    def export_bundle(self, dest: Optional[Any] = None, *, tag: str = "") -> Path:
        """导出稳定格式：zip(manifest.json + tables/*.json + attachments/ + SHA256SUMS)。"""
        dest_dir = Path(dest) if dest else self.exports_dir
        dest_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        path = dest_dir / f"nexora-export-{stamp}{('-' + tag) if tag else ''}.zip"
        with self._lock:
            self.connect()
            tables: Dict[str, List[Dict[str, Any]]] = {}
            for table in CORE_TABLES:
                try:
                    tables[table] = self.query_all(f"SELECT * FROM {table}")
                except sqlite3.Error:
                    tables[table] = []
        manifest = {
            "format": "nexora-export",
            "format_version": 1,
            "schema_version": SCHEMA_VERSION,
            "exported_at": time.time(),
            "tables": {t: len(rows) for t, rows in tables.items()},
        }
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
            for table, rows in tables.items():
                zf.writestr(f"tables/{table}.json", json.dumps(rows, ensure_ascii=False, default=str))
            att_dir = self.attachments_dir
            if att_dir.exists():
                for p in att_dir.rglob("*"):
                    if p.is_file():
                        zf.write(p, f"attachments/{p.relative_to(att_dir)}")
            sums = []
            for info in zf.infolist():
                data = zf.read(info.filename)
                sums.append(f"{hashlib.sha256(data).hexdigest()}  {info.filename}")
            zf.writestr("SHA256SUMS", "\n".join(sums) + "\n")
        if self.logger:
            self.logger.info("storage", "export bundle created", path=str(path))
        return path

    def import_bundle(self, zip_path: Any) -> Dict[str, Any]:
        """按主键 upsert 合并导入（数据自主：换机/恢复用稳定格式）。"""
        zip_path = Path(zip_path)
        if not zip_path.exists():
            raise NotFoundError(f"export bundle not found: {zip_path}", module="storage")
        report: Dict[str, Any] = {"imported": {}, "skipped": {}, "errors": {}}
        with zipfile.ZipFile(zip_path) as zf:
            names = set(zf.namelist())
            if "manifest.json" not in names:
                raise ValidationError("invalid export bundle: manifest.json missing", module="storage")
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            if manifest.get("format") != "nexora-export":
                raise ValidationError(f"unsupported export format: {manifest.get('format')}", module="storage")
            self.connect()
            for table in CORE_TABLES:
                entry = f"tables/{table}.json"
                if entry not in names:
                    continue
                rows = json.loads(zf.read(entry).decode("utf-8"))
                if not rows:
                    report["imported"][table] = 0
                    continue
                cols = list(rows[0].keys())
                placeholders = ",".join("?" for _ in cols)
                updates = ",".join(f"{c}=excluded.{c}" for c in cols if c != cols[0])
                sql = (
                    f"INSERT INTO {table}({','.join(cols)}) VALUES ({placeholders}) "
                    + (f"ON CONFLICT({cols[0]}) DO UPDATE SET {updates}" if updates else "ON CONFLICT DO NOTHING")
                )
                done = 0
                with self._lock:
                    conn = self.connect()
                    for row in rows:
                        try:
                            conn.execute(sql, tuple(row.get(c) for c in cols))
                            done += 1
                        except (sqlite3.Error, ValueError) as exc:
                            report["errors"].setdefault(table, []).append(str(exc))
                    conn.commit()
                report["imported"][table] = done
            # 附件按文件恢复
            att_prefix = "attachments/"
            for info in zf.infolist():
                if info.filename.startswith(att_prefix) and not info.is_dir():
                    rel = info.filename[len(att_prefix):]
                    dest = self.attachments_dir / rel
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info) as src, open(dest, "wb") as out:
                        shutil.copyfileobj(src, out)
                    report["imported"].setdefault("attachments_files", 0)
                    report["imported"]["attachments_files"] += 1
        if self.logger:
            self.logger.info("storage", "import bundle applied", path=str(zip_path), report=report["imported"])
        return report

    # -- 会话导出（4.2.5：单会话导出/导入） -------------------------------------------

    def export_table_rows(self, table: str, where: str, params: Sequence[Any]) -> List[Dict[str, Any]]:
        return self.query_all(f"SELECT * FROM {table} WHERE {where}", params)


__all__ = [
    "SCHEMA_VERSION",
    "CORE_TABLES",
    "StorageEngine",
    "MigrationReport",
    "IntegrityReport",
]