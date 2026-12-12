# -*- coding: utf-8 -*-
"""独立 SQLite 连接 + 迁移执行器。

为什么单独一个库：

- 老库 ``amo_forever.db`` 的表由 AmoDB.init() 一次性建，插件升级、回滚都
  绕不开它；身份/社交是新子系统，放新库可以单独备份、单独删、单独迁移。
- ``PRAGMA user_version`` 记录已执行的迁移脚本序号，脚本只增不改。
"""

from __future__ import annotations

import glob
import logging
import os
import sqlite3
import threading
import time
from datetime import datetime, timezone

logger = logging.getLogger("amo_social")

_MIGRATIONS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "migrations")


def utc_now() -> str:
    """统一的落库时间：UTC ISO8601（秒精度）。"""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def iso_to_ts(value, default=0.0) -> float:
    """ISO8601 -> epoch 秒；解析不了就返回 default。"""
    text = str(value or "").strip()
    if not text:
        return float(default or 0)
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        return datetime.fromisoformat(text).timestamp()
    except Exception:
        return float(default or 0)


class SocialDB:
    """线程安全的 SQLite 封装（WAL，连接断开自动重开）。"""

    def __init__(self, data_dir, filename="amo_social.db"):
        self.data_dir = str(data_dir or ".")
        os.makedirs(self.data_dir, exist_ok=True)
        self.path = os.path.join(self.data_dir, filename)
        self.lock = threading.RLock()
        self._conn = None
        self.connect()
        self.migrate()

    # ---------- 连接 ----------
    def connect(self):
        with self.lock:
            conn = sqlite3.connect(self.path, check_same_thread=False, timeout=15)
            conn.row_factory = sqlite3.Row
            try:
                conn.execute("PRAGMA journal_mode=WAL")
            except Exception:
                pass
            try:
                conn.execute("PRAGMA foreign_keys=ON")
            except Exception:
                pass
            self._conn = conn
            return conn

    @property
    def conn(self):
        if self._conn is None:
            with self.lock:
                if self._conn is None:
                    self.connect()
        return self._conn

    def close(self):
        with self.lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                except Exception:
                    pass
                self._conn = None

    # ---------- 迁移 ----------
    def migrate(self):
        with self.lock:
            conn = self.conn
            try:
                current = int(conn.execute("PRAGMA user_version").fetchone()[0] or 0)
            except Exception:
                current = 0
            files = sorted(glob.glob(os.path.join(_MIGRATIONS_DIR, "*.sql")))
            for index, path in enumerate(files, start=1):
                if index <= current:
                    continue
                with open(path, encoding="utf-8") as handle:
                    script = handle.read()
                conn.executescript(script)
                conn.execute("PRAGMA user_version=%d" % int(index))
                conn.commit()
                logger.info("[social] 已执行迁移 %s", os.path.basename(path))
            return len(files)

    # ---------- 查询 ----------
    def execute(self, sql, params=()):
        with self.lock:
            return self.conn.execute(sql, params)

    def query(self, sql, params=()):
        with self.lock:
            rows = self.conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def one(self, sql, params=()):
        with self.lock:
            row = self.conn.execute(sql, params).fetchone()
        return dict(row) if row is not None else None

    def scalar(self, sql, params=(), default=None):
        with self.lock:
            row = self.conn.execute(sql, params).fetchone()
        if row is None:
            return default
        return row[0]

    def commit(self):
        with self.lock:
            self.conn.commit()

    # ---------- 小工具 ----------
    @staticmethod
    def now() -> str:
        return utc_now()

    @staticmethod
    def now_ts() -> float:
        return time.time()
