# -*- coding: utf-8 -*-
"""AKC 的落盘基础：目录解析、连接参数、事务、完整性检查。

只做「数据库怎么连、放哪里、怎么安全写」这一层，不含任何业务语义
（读写知识的语义在 P2 的 service 里，学习语义在 P3 的 learning engine 里）。

连接参数固定四条，缺一条都会在长期运行时出问题：

- ``journal_mode=WAL``：读写不互相阻塞（同时会在同目录产生 -wal/-shm，正常现象）
- ``foreign_keys=ON``：SQLite 默认**不**开外键，不开等于没有外键
- ``synchronous=NORMAL``：WAL 下的常见折中；断电最多丢最后几笔，不会损坏库
- ``busy_timeout``：多模块并发写入时等锁而不是立刻抛 "database is locked"

时间一律用 :func:`now_ms`（UTC Unix 毫秒）。全系统只有这一个时间来源。
"""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from contextlib import contextmanager

from . import schema

__all__ = [
    "DEFAULT_DIR_NAME",
    "LAYOUT_SUBDIRS",
    "KnowledgeDB",
    "astrbot_data_root",
    "ensure_layout",
    "now_ms",
    "resolve_data_dir",
    "resolve_db_path",
]

#: 数据目录名：与 Astrbot_Amo_forever / Astr_Amo_data 平级
DEFAULT_DIR_NAME = "Astrbot_Amo_knowledge"

#: 数据目录下的固定子目录
LAYOUT_SUBDIRS = ("attachments", "backups", "exports")

#: 数据库文件名
DB_NAME = "knowledge.db"


def now_ms() -> int:
    """UTC Unix 毫秒。写入层唯一的时间来源。"""
    return int(time.time() * 1000)


def astrbot_data_root() -> str:
    """AstrBot 的 data 根目录。

    与 ``amo_core/amo_db.py`` 同一套取法：优先 AstrBot 自己的 API，
    取不到再退回环境变量，最后退回插件目录下的 ``data``（测试/离线可用）。
    """
    try:  # 生产路径
        from astrbot.core.utils.astrbot_path import get_astrbot_data_path

        root = str(get_astrbot_data_path() or "").strip()
        if root:
            return root
    except Exception:
        pass
    env = str(os.environ.get("AMO_DATA_ROOT") or "").strip()
    if env:
        return env
    here = os.path.dirname(os.path.abspath(__file__))          # …/amo_core/knowledge
    plugin_dir = os.path.dirname(os.path.dirname(here))        # …/DeepSeek_Harness_Amo_Terminal
    return os.path.join(plugin_dir, "data")


def resolve_data_dir(base: str = "", dir_name: str = DEFAULT_DIR_NAME) -> str:
    """知识库数据目录：``<data_root>/plugin_data/<dir_name>``（base 可覆盖，测试用）。"""
    root = str(base or "").strip() or astrbot_data_root()
    return os.path.join(root, "plugin_data", dir_name)


def resolve_db_path(base: str = "", dir_name: str = DEFAULT_DIR_NAME) -> str:
    return os.path.join(resolve_data_dir(base, dir_name), DB_NAME)


def ensure_layout(data_dir: str) -> dict:
    """建好数据目录与子目录（幂等）。

    只建目录，不建库、不写文件——库由 manager 在事务里建，
    这样「目录建好但初始化失败」不会留下一个空库冒充知识库。
    """
    created = []
    os.makedirs(data_dir, exist_ok=True)
    for name in LAYOUT_SUBDIRS:
        path = os.path.join(data_dir, name)
        if not os.path.isdir(path):
            os.makedirs(path, exist_ok=True)
            created.append(name)
    return {"data_dir": data_dir, "created": created}


class KnowledgeDB:
    """AKC 的单连接封装。

    P1 每次只有一个 manager 持有一个连接；多模块共享由 P5 的 service 统一出口，
    不允许各模块自己 ``sqlite3.connect``（否则 WAL + busy_timeout 也救不了并发写）。
    """

    def __init__(self, path: str, timeout: float = 5.0, logger=None):
        self.path = str(path)
        self.timeout = max(0.5, float(timeout or 5.0))
        self.logger = logger
        self._conn = None
        self._lock = threading.RLock()

    # ── 连接 ──────────────────────────────────────────────────────
    def connect(self) -> sqlite3.Connection:
        with self._lock:
            if self._conn is not None:
                return self._conn
            conn = sqlite3.connect(
                self.path,
                timeout=self.timeout,
                isolation_level=None,   # 自己管事务（BEGIN/COMMIT 显式写）
                check_same_thread=False,
            )
            conn.row_factory = sqlite3.Row
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
                conn.execute("PRAGMA foreign_keys=ON")
                conn.execute("PRAGMA busy_timeout=%d" % int(self.timeout * 1000))
            except Exception:
                conn.close()
                raise
            self._conn = conn
            return conn

    @property
    def conn(self) -> sqlite3.Connection:
        return self.connect()

    def close(self) -> None:
        with self._lock:
            if self._conn is None:
                return
            try:
                self._conn.close()
            finally:
                self._conn = None

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    # ── 事务 ──────────────────────────────────────────────────────
    @contextmanager
    def transaction(self, immediate: bool = True):
        """``BEGIN IMMEDIATE`` → 提交/回滚。

        并发初始化、并发写入都靠它串行化：IMMEDIATE 直接拿写锁，
        不会出现「两个连接都读到旧版本、然后一起建表」的经典竞态。
        """
        with self._lock:
            conn = self.connect()
            conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
            try:
                yield conn
            except BaseException:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            else:
                conn.execute("COMMIT")

    # ── 常用读 ────────────────────────────────────────────────────
    def execute(self, sql: str, params=()):
        with self._lock:
            return self.connect().execute(sql, tuple(params or ()))

    def fetchall(self, sql: str, params=()) -> list:
        with self._lock:
            return list(self.connect().execute(sql, tuple(params or ())).fetchall())

    def fetchone(self, sql: str, params=()):
        with self._lock:
            return self.connect().execute(sql, tuple(params or ())).fetchone()

    def scalar(self, sql: str, params=(), default=0):
        row = self.fetchone(sql, params)
        if row is None:
            return default
        value = row[0]
        return default if value is None else value

    def count(self, table: str) -> int:
        return int(self.scalar("SELECT COUNT(*) FROM %s" % self._table(table), (), 0) or 0)

    def insert(self, table: str, row: dict) -> None:
        """最简写入（P1 只为测试与灌种子用；业务写入走 P2 的 repository）。"""
        name = self._table(table)
        columns = list(row.keys())
        if not columns:
            raise ValueError("insert 需要至少一个字段")
        sql = "INSERT INTO %s (%s) VALUES (%s)" % (
            name,
            ", ".join(columns),
            ", ".join("?" for _ in columns),
        )
        with self.transaction() as conn:
            conn.execute(sql, tuple(row[column] for column in columns))

    # ── 诊断 ──────────────────────────────────────────────────────
    def table_names(self) -> list:
        rows = self.fetchall(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
        return [row[0] for row in rows]

    def integrity_check(self) -> str:
        row = self.fetchone("PRAGMA integrity_check")
        return str(row[0]) if row else "unknown"

    def journal_mode(self) -> str:
        row = self.fetchone("PRAGMA journal_mode")
        return str(row[0]).lower() if row else ""

    def foreign_keys_enabled(self) -> bool:
        try:
            row = self.fetchone("PRAGMA foreign_keys")
        except sqlite3.Error:
            return False
        return bool(row and int(row[0]) == 1)

    def file_size(self) -> int:
        try:
            return int(os.path.getsize(self.path))
        except OSError:
            return 0

    @staticmethod
    def _table(name: str) -> str:
        """只允许 schema 里声明过的表名（内部工具，不做转义拼接）。"""
        text = str(name or "").strip()
        if text not in schema.TABLES:
            raise ValueError("表名不在 schema 白名单里：%r" % name)
        return text
