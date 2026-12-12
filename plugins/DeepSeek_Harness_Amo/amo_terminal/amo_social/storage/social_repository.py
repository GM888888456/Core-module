# -*- coding: utf-8 -*-
"""说说 / 好友动态缓存 / 互动记录的读写。

所有外部动作都带 dedupe_key（唯一索引），重复执行不会重复发。
"""

from __future__ import annotations

import hashlib
import json
import time
from typing import Any, Optional

from .social_db import utc_now


def content_hash(text) -> str:
    raw = str(text or "").strip().encode("utf-8", "ignore")
    return hashlib.sha1(raw).hexdigest()[:20]


def _dumps(value) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except Exception:
        return "null"


def _loads(value, default=None):
    if value in (None, ""):
        return default
    try:
        return json.loads(value)
    except Exception:
        return default


class SocialRepository:
    def __init__(self, db):
        self.db = db

    # ---------- 她自己的说说 ----------
    def record_published(self, account_id, *, content, external_feed_id="", feed_type="text",
                         status="published", source="amo", request_id=None, images=(),
                         raw=None) -> int:
        now = utc_now()
        with self.db.lock, self.db.conn:
            if request_id:
                row = self.db.one("SELECT id FROM amo_social_feeds WHERE request_id=?",
                                  (str(request_id),))
                if row:
                    return int(row["id"])
            if external_feed_id:
                row = self.db.one(
                    "SELECT id FROM amo_social_feeds WHERE account_id=? AND external_feed_id=?",
                    (str(account_id), str(external_feed_id)),
                )
                if row:
                    self.db.conn.execute(
                        "UPDATE amo_social_feeds SET content=?, status=?, updated_at=? WHERE id=?",
                        (str(content or ""), str(status or ""), now, int(row["id"])),
                    )
                    return int(row["id"])
            cur = self.db.conn.execute(
                "INSERT INTO amo_social_feeds(account_id,external_feed_id,content,feed_type,"
                "published_at,status,source,request_id,images,raw,created_at,updated_at,created_ts)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (str(account_id), str(external_feed_id or ""), str(content or ""),
                 str(feed_type or "text"), now, str(status or ""), str(source or ""),
                 (str(request_id) if request_id else None), _dumps(list(images or [])),
                 _dumps(raw), now, now, time.time()),
            )
            return int(cur.lastrowid)

    def get_feed(self, feed_id) -> Optional[dict[str, Any]]:
        return self.db.one("SELECT * FROM amo_social_feeds WHERE id=?", (int(feed_id),))

    def get_feed_by_request(self, request_id) -> Optional[dict[str, Any]]:
        if not request_id:
            return None
        return self.db.one("SELECT * FROM amo_social_feeds WHERE request_id=?", (str(request_id),))

    def recent_published(self, account_id, *, limit=10) -> list[dict[str, Any]]:
        return self.db.query(
            "SELECT * FROM amo_social_feeds WHERE account_id=? ORDER BY id DESC LIMIT ?",
            (str(account_id), int(limit)),
        )

    def find_similar_published(self, account_id, content, *, since_ts) -> Optional[dict[str, Any]]:
        digest = content_hash(content)
        rows = self.db.query(
            "SELECT * FROM amo_social_feeds WHERE account_id=? AND created_ts>=? ORDER BY id DESC LIMIT 50",
            (str(account_id), float(since_ts or 0)),
        )
        for row in rows:
            if content_hash(row.get("content")) == digest:
                return row
        return None

    def update_feed(self, feed_id, **fields) -> bool:
        if not fields:
            return False
        allowed = {"external_feed_id", "content", "feed_type", "status", "source", "raw",
                   "verify_count", "published_at"}
        updates, params = [], []
        for key, value in fields.items():
            if key not in allowed:
                continue
            updates.append("%s=?" % key)
            params.append(_dumps(value) if key == "raw" else value)
        if not updates:
            return False
        updates.append("updated_at=?")
        params.append(utc_now())
        params.append(int(feed_id))
        with self.db.lock, self.db.conn:
            cur = self.db.conn.execute(
                "UPDATE amo_social_feeds SET %s WHERE id=?" % ", ".join(updates), tuple(params)
            )
            return cur.rowcount > 0

    # ---------- 好友动态缓存 ----------
    def upsert_feed(self, feed) -> bool:
        """收一条好友动态；返回 True 表示第一次见。"""
        if not isinstance(feed, dict):
            return False
        feed_id = str(feed.get("external_feed_id") or feed.get("key") or "").strip()
        if not feed_id:
            return False
        now = time.time()
        with self.db.lock, self.db.conn:
            row = self.db.one("SELECT external_feed_id FROM amo_social_feed_cache WHERE external_feed_id=?",
                              (feed_id,))
            if row:
                self.db.conn.execute(
                    "UPDATE amo_social_feed_cache SET content=?, nickname=?, like_count=?,"
                    " comment_count=?, last_seen_ts=? WHERE external_feed_id=?",
                    (str(feed.get("content") or ""), str(feed.get("nickname") or ""),
                     int(feed.get("like_count") or 0), int(feed.get("comment_count") or 0),
                     now, feed_id),
                )
                return False
            self.db.conn.execute(
                "INSERT INTO amo_social_feed_cache(external_feed_id,account_id,uin,nickname,tid,"
                "content,published_ts,like_count,comment_count,raw,first_seen_ts,last_seen_ts,handled)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,0)",
                (feed_id, str(feed.get("account_id") or ""), str(feed.get("uin") or ""),
                 str(feed.get("nickname") or ""), str(feed.get("tid") or ""),
                 str(feed.get("content") or ""), float(feed.get("published_ts") or 0),
                 int(feed.get("like_count") or 0), int(feed.get("comment_count") or 0),
                 _dumps(feed), now, now),
            )
            return True

    def unhandled_feeds(self, *, limit=10) -> list[dict[str, Any]]:
        return self.db.query(
            "SELECT * FROM amo_social_feed_cache WHERE handled=0"
            " ORDER BY published_ts DESC, first_seen_ts DESC LIMIT ?",
            (int(limit),),
        )

    def mark_feed_handled(self, external_feed_id) -> None:
        with self.db.lock, self.db.conn:
            self.db.conn.execute(
                "UPDATE amo_social_feed_cache SET handled=1, last_seen_ts=? WHERE external_feed_id=?",
                (time.time(), str(external_feed_id or "")),
            )

    # ---------- 互动 ----------
    @staticmethod
    def make_dedupe_key(account_id, external_feed_id, action, content="") -> str:
        return "%s|%s|%s|%s" % (
            str(account_id or ""), str(external_feed_id or ""), str(action or ""),
            content_hash(content),
        )

    def interaction_exists(self, dedupe_key) -> Optional[dict[str, Any]]:
        if not dedupe_key:
            return None
        return self.db.one("SELECT * FROM amo_social_interactions WHERE dedupe_key=?",
                           (str(dedupe_key),))

    def record_interaction(self, account_id, *, external_feed_id, action, content="",
                           target_uin="", external_id="", status="sent", request_id=None,
                           dedupe_key=None, meta=None) -> Optional[int]:
        key = dedupe_key or self.make_dedupe_key(account_id, external_feed_id, action, content)
        now = utc_now()
        with self.db.lock, self.db.conn:
            existing = self.db.one("SELECT * FROM amo_social_interactions WHERE dedupe_key=?", (key,))
            if existing:
                return int(existing["id"])
            cur = self.db.conn.execute(
                "INSERT INTO amo_social_interactions(account_id,external_feed_id,action,target_uin,"
                "content,external_id,status,dedupe_key,request_id,meta,created_at,updated_at,created_ts)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (str(account_id or ""), str(external_feed_id or ""), str(action or ""),
                 str(target_uin or ""), str(content or ""), str(external_id or ""),
                 str(status or "sent"), key, (str(request_id) if request_id else None),
                 _dumps(meta), now, now, time.time()),
            )
            return int(cur.lastrowid)

    def update_interaction(self, interaction_id, *, status=None, external_id=None, meta=None) -> bool:
        updates, params = [], []
        if status is not None:
            updates.append("status=?")
            params.append(str(status))
        if external_id is not None:
            updates.append("external_id=?")
            params.append(str(external_id))
        if meta is not None:
            updates.append("meta=?")
            params.append(_dumps(meta))
        if not updates:
            return False
        updates.append("updated_at=?")
        params.append(utc_now())
        params.append(int(interaction_id))
        with self.db.lock, self.db.conn:
            cur = self.db.conn.execute(
                "UPDATE amo_social_interactions SET %s WHERE id=?" % ", ".join(updates), tuple(params)
            )
            return cur.rowcount > 0

    def count_interactions(self, account_id, *, action=None, since_ts=0.0) -> int:
        sql = "SELECT COUNT(1) AS n FROM amo_social_interactions WHERE account_id=? AND created_ts>=?"
        params: list[Any] = [str(account_id or ""), float(since_ts or 0)]
        if action:
            sql += " AND action=?"
            params.append(str(action))
        row = self.db.one(sql, tuple(params))
        return int((row or {}).get("n") or 0)

    def recent_interactions(self, account_id, *, limit=20) -> list[dict[str, Any]]:
        return self.db.query(
            "SELECT * FROM amo_social_interactions WHERE account_id=? ORDER BY id DESC LIMIT ?",
            (str(account_id or ""), int(limit)),
        )

    # ---------- kv ----------
    def kv_get(self, key, default=None):
        row = self.db.one("SELECT value FROM amo_social_kv WHERE key=?", (str(key),))
        if row is None:
            return default
        return _loads(row.get("value"), default)

    def kv_set(self, key, value) -> None:
        with self.db.lock, self.db.conn:
            self.db.conn.execute(
                "INSERT INTO amo_social_kv(key,value,updated_at) VALUES(?,?,?)"
                " ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (str(key), _dumps(value), utc_now()),
            )
