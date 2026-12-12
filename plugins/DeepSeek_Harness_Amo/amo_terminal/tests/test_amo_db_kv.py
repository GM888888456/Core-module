# -*- coding: utf-8 -*-
"""KV 落库（W004）：nan/inf 不许以 `NaN` 写进库。

需要 astrbot（容器内跑）：
    python -m pytest tests/test_amo_db_kv.py -q
"""

from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

try:
    import astrbot  # noqa: F401
    HAS_ASTRBOT = True
except Exception:  # pragma: no cover
    HAS_ASTRBOT = False


def make_db(path):
    from amo_core.amo_db import AmoDB
    db = object.__new__(AmoDB)
    db.lock = threading.RLock()
    db._conn = None
    db.path = path
    db._open()
    db.conn.execute(
        "CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT, updated REAL)")
    db.conn.commit()
    return db


@unittest.skipUnless(HAS_ASTRBOT, "需要 astrbot（容器内跑）")
class KvSetTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = make_db(os.path.join(self.tmp.name, "kv.db"))

    def tearDown(self):
        try:
            self.db.close()
        except Exception:
            pass
        self.tmp.cleanup()

    def test_normal_value_round_trips(self):
        self.assertTrue(self.db.kv_set("k", {"a": 1, "b": [1, 2]}))
        self.assertEqual(self.db.kv_get("k"), {"a": 1, "b": [1, 2]})

    def test_nan_is_stored_as_zero(self):
        self.db.kv_set("bad", {"x": float("nan")})
        self.assertEqual(self.db.kv_get("bad"), {"x": 0.0})
        raw = self.db.conn.execute("SELECT value FROM kv WHERE key='bad'").fetchone()[0]
        self.assertNotIn("NaN", raw)

    def test_infinity_is_stored_as_zero(self):
        self.db.kv_set("bad", [float("inf"), float("-inf"), 1.5])
        self.assertEqual(self.db.kv_get("bad"), [0.0, 0.0, 1.5])

    def test_nested_numbers_are_cleaned(self):
        payload = {"a": {"b": [{"c": float("nan")}]}, "d": 2.0}
        self.db.kv_set("deep", payload)
        self.assertEqual(self.db.kv_get("deep"), {"a": {"b": [{"c": 0.0}]}, "d": 2.0})

    def test_unserializable_value_is_skipped(self):
        self.assertFalse(self.db.kv_set("obj", {"bad": object()}))
        self.assertIsNone(self.db.kv_get("obj"))

    def test_old_nan_row_does_not_crash_reads(self):
        self.db.conn.execute(
            "INSERT INTO kv(key, value, updated) VALUES('old', ?, 0)", ('{"x": NaN}',))
        self.db.conn.commit()
        value = self.db.kv_get("old", {})
        self.assertTrue(value.get("x") != value.get("x"))   # 老数据仍是 nan，但读不炸


if __name__ == "__main__":
    unittest.main()
