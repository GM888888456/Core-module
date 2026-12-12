# -*- coding: utf-8 -*-
"""AKC 生命周期管理器：把「库存在 / 库是最新的 / 库没坏」这三件事做对。

``init()`` 的语义（P1 的验收全在这几条上）：

- **幂等**：首次建库、第二次复用、热重载不重建、不重复灌种子；
- **并发安全**：多个 manager 同时初始化也只有一个会真正建表（BEGIN IMMEDIATE 串行化，
  进事务后先看 ``schema_migrations`` 有没有人抢先做过）；
- **失败不覆盖**：库文件不是合法 SQLite、版本比插件新、迁移语句报错 —— 一律 FAILED，
  旧库一个字节都不动；只有「本次新建的库」才在失败后删掉，免得留个半成品冒充知识库；
- **迁移前备份**：已有数据时先 ``backup()`` 并用 ``PRAGMA integrity_check`` 验一遍，
  备份不通过就不迁移；
- **状态可读**：``state`` 是 ``KnowledgeDBState``，``DEGRADED`` 用于「能跑但降级」
  （例如文件系统不支持 WAL），``FAILED`` 一定是真的没起来。
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time

from . import migrations as migration_mod
from . import schema
from .database import (
    DB_NAME,
    DEFAULT_DIR_NAME,
    KnowledgeDB,
    ensure_layout,
    now_ms,
    resolve_data_dir,
)
from .enums import ENUM_REGISTRY, KnowledgeDBState, values

__all__ = ["KnowledgeManager"]

MANIFEST_NAME = "manifest.json"
PLUGIN_NAME = "DeepSeek_Harness_Amo_Terminal"


def _default_logger():
    try:
        from astrbot.api import logger as _logger

        return _logger
    except Exception:
        import logging

        return logging.getLogger("amo_akc")


class KnowledgeManager:
    """AKC 的门面：初始化、健康检查、备份。

    P1 只做生命周期；``add()/search()`` 这些在 P2 的 service 里，
    由 manager 把 ``db`` 交出去，不让别的模块自己连库。
    """

    def __init__(self, base_dir: str = "", dir_name: str = DEFAULT_DIR_NAME,
                 db_path: str = "", migrations=None, timeout: float = 5.0,
                 logger=None, backup_before_migrate: bool = True, clock=None):
        self.logger = logger or _default_logger()
        self.clock = clock or now_ms
        self.timeout = timeout
        self.backup_before_migrate = bool(backup_before_migrate)
        self.migrations = migration_mod.validate_chain(migrations)
        self.head_version = self.migrations[-1].version

        if db_path:
            self.db_path = os.path.abspath(str(db_path))
            self.data_dir = os.path.dirname(self.db_path)
        else:
            self.data_dir = resolve_data_dir(base_dir, dir_name)
            self.db_path = os.path.join(self.data_dir, DB_NAME)
        self.manifest_path = os.path.join(self.data_dir, MANIFEST_NAME)

        self.state = KnowledgeDBState.INITIALIZING
        self.schema_version = 0
        self.errors = []
        self.layout = {}
        self.degraded = []
        self.db = None
        self._lock = threading.RLock()
        self._last_backup = ""

    # ── 对外：生命周期 ────────────────────────────────────────────
    @property
    def ready(self) -> bool:
        return self.state in (KnowledgeDBState.READY, KnowledgeDBState.DEGRADED)

    def init(self) -> KnowledgeDBState:
        """初始化或校验数据库。可重复调用；失败后允许再次调用重试。"""
        with self._lock:
            if self.state is KnowledgeDBState.READY:
                return self.state

            self.state = KnowledgeDBState.INITIALIZING
            self.errors = []
            self.degraded = []
            existed = self._db_exists()
            try:
                self.layout = ensure_layout(self.data_dir)
                self.db = KnowledgeDB(self.db_path, timeout=self.timeout, logger=self.logger)
                self._precheck(existed)
                self.db.connect()
                current = self._bootstrap_migrations()
                if current > self.head_version:
                    raise migration_mod.MigrationError(
                        "知识库版本 v%d 高于本插件支持的 v%d，拒绝启动（不降级、不覆盖）。"
                        "请升级插件，或先备份后手动处理。" % (current, self.head_version)
                    )
                self._verify_applied_checksums()

                todo = migration_mod.pending(current, self.migrations)
                if todo:
                    if existed and self.backup_before_migrate and self._has_any_data():
                        self.backup(tag="pre-v%d" % self.head_version)
                    self.state = KnowledgeDBState.MIGRATING
                    for item in todo:
                        self._apply(item)
                    self.state = KnowledgeDBState.INITIALIZING

                self.schema_version = self._current_version()
                self._seed_enums()
                self._postcheck()
                self._write_manifest()
                self.state = (KnowledgeDBState.DEGRADED if self.degraded
                              else KnowledgeDBState.READY)
            except Exception as exc:
                self.errors.append("%s: %s" % (type(exc).__name__, exc))
                self.state = KnowledgeDBState.FAILED
                try:
                    self.logger.warning("[akc] 知识库初始化失败（不影响聊天）：%s" % exc)
                except Exception:
                    pass
                if not existed:
                    self._discard_fresh_db()
            return self.state

    def close(self) -> None:
        with self._lock:
            if self.db is not None:
                self.db.close()

    # ── 对外：诊断与维护 ──────────────────────────────────────────
    def stats(self) -> dict:
        data = {
            "state": self.state.value,
            "schema_version": self.schema_version,
            "head_version": self.head_version,
            "db_path": self.db_path,
            "data_dir": self.data_dir,
            "db_bytes": 0,
            "tables": {},
            "errors": list(self.errors),
            "degraded": list(self.degraded),
        }
        if self.db is None:
            return data
        data["db_bytes"] = self.db.file_size()
        for table in schema.TABLES:
            try:
                data["tables"][table] = self.db.count(table)
            except sqlite3.Error as exc:
                data["tables"][table] = "error: %s" % exc
        return data

    def health_check(self) -> dict:
        report = {
            "state": self.state.value,
            "db_path": self.db_path,
            "schema_version": self.schema_version,
            "integrity": "unknown",
            "journal_mode": "",
            "foreign_keys": False,
            "missing_tables": list(schema.TABLES),
            "errors": list(self.errors),
        }
        if self.db is None:
            return report
        try:
            report["integrity"] = self.db.integrity_check()
            report["journal_mode"] = self.db.journal_mode()
            report["foreign_keys"] = self.db.foreign_keys_enabled()
            present = set(self.db.table_names())
            report["missing_tables"] = [t for t in schema.TABLES if t not in present]
        except sqlite3.Error as exc:
            report["errors"].append("健康检查失败：%s" % exc)
        return report

    def backup(self, tag: str = "manual") -> str:
        """一致性备份（SQLite Backup API），备份完立刻校验。

        WAL 活跃时直接 cp 主库文件会丢最近的写；Backup API 会把 WAL 里的内容一并落进备份。
        """
        if self.db is None:
            raise RuntimeError("数据库还没连上，不能备份")
        backups = os.path.join(self.data_dir, "backups")
        os.makedirs(backups, exist_ok=True)
        # 备份文件名用 UTC（与库里的 UTC 毫秒对齐）；容器本身跑 UTC，
        # 但这里不依赖那个前提，免得换机器后文件名和内容对不上。
        stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(self.clock() / 1000.0))
        base_name = "knowledge-%s-%s" % (stamp, str(tag or "manual").replace(os.sep, "_"))
        name = base_name + ".db"
        index = 1
        while os.path.exists(os.path.join(backups, name)):
            # 同一秒里连着备份多次：加序号，别互相覆盖
            index += 1
            name = "%s-%d.db" % (base_name, index)
        target_path = os.path.join(backups, name)
        target = sqlite3.connect(target_path)
        try:
            self.db.conn.backup(target)
        finally:
            target.close()
        self._verify_backup(target_path)
        self._last_backup = target_path
        try:
            self.logger.info("[akc] 已备份知识库：%s" % target_path)
        except Exception:
            pass
        return target_path

    # ── 内部：初始化各步 ──────────────────────────────────────────
    def _db_exists(self) -> bool:
        try:
            return os.path.isfile(self.db_path) and os.path.getsize(self.db_path) > 0
        except OSError:
            return False

    def _precheck(self, existed: bool) -> None:
        """动库之前先确认这是个 SQLite 文件。不是 → 报错，不碰文件。"""
        if not existed:
            return
        try:
            probe = sqlite3.connect(self.db_path, timeout=self.timeout)
            try:
                probe.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
            finally:
                probe.close()
        except sqlite3.DatabaseError as exc:
            raise migration_mod.MigrationError(
                "现有文件不是有效的 SQLite 数据库（%s）：%s。为安全起见不覆盖、不重建，请人工确认。"
                % (self.db_path, exc)
            )

    def _bootstrap_migrations(self) -> int:
        """确保台账表存在，返回当前版本。整个动作在一个写事务里。"""
        with self.db.transaction() as conn:
            conn.execute(schema.DDL_STATEMENTS[0])
        return self._current_version()

    def _current_version(self) -> int:
        try:
            value = self.db.scalar("SELECT MAX(version) FROM schema_migrations", (), 0)
        except sqlite3.Error:
            return 0
        return int(value or 0)

    def _applied_rows(self) -> list:
        try:
            return self.db.fetchall(
                "SELECT version, name, checksum FROM schema_migrations ORDER BY version"
            )
        except sqlite3.Error:
            return []

    def _verify_applied_checksums(self) -> None:
        by_version = {item.version: item for item in self.migrations}
        for row in self._applied_rows():
            version = int(row["version"])
            item = by_version.get(version)
            if item is None:
                raise migration_mod.MigrationError(
                    "库里有本插件不认识的迁移 v%d（%s）：迁移链被删改过，拒绝继续。"
                    % (version, row["name"])
                )
            expected = migration_mod.checksum(item)
            stored = str(row["checksum"] or "")
            if stored and stored != expected:
                raise migration_mod.MigrationError(
                    "迁移 v%d 的 checksum 与库中记录不一致（库 %s / 代码 %s）："
                    "已发布的迁移不允许事后修改。" % (version, stored, expected)
                )

    def _apply(self, item) -> None:
        """执行一条迁移；别人已经做完就跳过（并发初始化的关键）。"""
        started = self.clock()
        expected = migration_mod.checksum(item)
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT checksum FROM schema_migrations WHERE version=?", (item.version,)
            ).fetchone()
            if row is not None:
                stored = str(row[0] or "")
                if stored and stored != expected:
                    raise migration_mod.MigrationError(
                        "迁移 v%d 已被别的连接以不同内容写入（%s ≠ %s）"
                        % (item.version, stored, expected)
                    )
                return
            for statement in item.statements:
                conn.execute(statement)
            conn.execute(
                "INSERT INTO schema_migrations (version, name, applied_at, duration_ms, checksum)"
                " VALUES (?, ?, ?, ?, ?)",
                (item.version, item.name, started, max(0, self.clock() - started), expected),
            )

    def _seed_enums(self) -> None:
        """枚举灌库：幂等（INSERT OR IGNORE），热重载不会重复。"""
        stamp = self.clock()
        with self.db.transaction() as conn:
            for enum_name, enum_cls in ENUM_REGISTRY:
                for value in values(enum_cls):
                    conn.execute(
                        "INSERT OR IGNORE INTO knowledge_enum_registry"
                        " (enum_name, enum_value, is_active, note, created_at, updated_at)"
                        " VALUES (?, ?, 1, '', ?, ?)",
                        (enum_name, value, stamp, stamp),
                    )

    def _postcheck(self) -> None:
        present = set(self.db.table_names())
        missing = [table for table in schema.TABLES if table not in present]
        if any(item.name == "fts5_trigram" for item in self.migrations):
            missing += [table for table in schema.FTS_TABLES if table not in present]
        if missing:
            raise migration_mod.MigrationError("建表后仍缺表：%s" % ", ".join(missing))
        integrity = self.db.integrity_check()
        if str(integrity).lower() != "ok":
            raise migration_mod.MigrationError("integrity_check 未通过：%s" % integrity)
        journal = self.db.journal_mode()
        if journal != "wal":
            # 不是致命问题：能写就行，但要如实标降级（例如网络盘不支持 WAL）
            self.degraded.append("journal_mode=%s（期望 wal）" % (journal or "unknown"))
            try:
                self.logger.warning("[akc] 知识库降级运行：journal_mode=%s" % journal)
            except Exception:
                pass
        if not self.db.foreign_keys_enabled():
            raise migration_mod.MigrationError("PRAGMA foreign_keys 没打开，拒绝以无外键状态运行")

    def _has_any_data(self) -> bool:
        try:
            for table in ("knowledge_entries", "knowledge_sources"):
                if table in set(self.db.table_names()) and self.db.count(table) > 0:
                    return True
        except sqlite3.Error:
            pass
        return False

    def _verify_backup(self, path: str) -> None:
        try:
            probe = sqlite3.connect(path, timeout=self.timeout)
            try:
                row = probe.execute("PRAGMA integrity_check").fetchone()
                result = str(row[0]) if row else "unknown"
            finally:
                probe.close()
        except sqlite3.DatabaseError as exc:
            raise migration_mod.MigrationError("备份文件不可用（%s）：%s" % (path, exc))
        if result.lower() != "ok":
            raise migration_mod.MigrationError("备份文件完整性检查未通过（%s）：%s" % (path, result))

    def _discard_fresh_db(self) -> None:
        """只删本次新建的库（旧库永远不删）。"""
        for suffix in ("", "-wal", "-shm", "-journal"):
            path = self.db_path + suffix
            if not os.path.exists(path):
                continue
            try:
                os.remove(path)
            except OSError:
                pass

    # ── manifest ─────────────────────────────────────────────────
    def manifest(self) -> dict:
        created_at = 0
        try:
            with open(self.manifest_path, "r", encoding="utf-8") as handle:
                created_at = int(json.load(handle).get("created_at") or 0)
        except (OSError, ValueError, TypeError):
            created_at = 0
        stamp = self.clock()
        enums = {}
        if self.db is not None:
            try:
                for row in self.db.fetchall(
                    "SELECT enum_name, COUNT(*) FROM knowledge_enum_registry GROUP BY enum_name"
                ):
                    enums[str(row[0])] = int(row[1])
            except sqlite3.Error:
                enums = {}
        return {
            "app": "AKC",
            "plugin": PLUGIN_NAME,
            "schema_version": self.schema_version,
            "head_version": self.head_version,
            "state": self.state.value,
            "created_at": created_at or stamp,
            "updated_at": stamp,
            "time_unit": "unix_ms_utc",
            "db": {
                "name": DB_NAME,
                "path": self.db_path,
                "bytes": self.db.file_size() if self.db is not None else 0,
                "journal_mode": self.db.journal_mode() if self.db is not None else "",
                "tables": len(schema.TABLES),
            },
            "dirs": {
                "attachments": os.path.join(self.data_dir, "attachments"),
                "backups": os.path.join(self.data_dir, "backups"),
                "exports": os.path.join(self.data_dir, "exports"),
            },
            "enums": enums,
            "migrations": [
                {
                    "version": int(row["version"]),
                    "name": str(row["name"]),
                    "checksum": str(row["checksum"]),
                    "applied_at": int(row["applied_at"]) if "applied_at" in row.keys() else 0,
                }
                for row in (self._applied_rows() if self.db is not None else [])
            ],
        }

    def _write_manifest(self) -> str:
        payload = self.manifest()
        tmp = self.manifest_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
        os.replace(tmp, self.manifest_path)
        return self.manifest_path
