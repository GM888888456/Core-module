# -*- coding: utf-8 -*-
"""我想永远陪着你-记忆 —— 数据存储入口（组合各子模块，对外 API 不变）。

    store_util.py      常量 + 纯函数
    store_schema.py    建表/迁移/备份/快照
    store_people.py    画像/身份/人物
    store_memory.py    记忆写入/召回/压缩
    store_messages.py  消息/时间窗/总结
    store_logs.py      关系/缓存/日志
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from typing import Any
from typing import Dict
from typing import List
from typing import Optional
import os
import queue
import sqlite3
import threading

if TYPE_CHECKING:  # 只给类型检查看：包内相对导入
    from .store_schema import SchemaMixin
    from .store_people import PeopleMixin
    from .store_memory import MemoryMixin
    from .store_messages import MessagesMixin
    from .store_logs import LogsMixin
    from .store_vitals import VitalsMixin
    from .store_wardrobe import WardrobeMixin
    from .store_diary import DiaryMixin
    from .store_util import (
        DEFAULT_SETTINGS,
        KNOWN_PLATFORMS,
        PLATFORM_ALIASES,
        PLATFORM_LABELS,
        RECALL_HALF_LIFE_DAYS,
        RECALL_IMPORTANCE_DECAY,
        RECALL_MIN_REL,
        RECALL_POOL,
        RECALL_W_FRESH,
        RECALL_W_IMPORTANCE,
        RECALL_W_REL,
        SLOT_PATTERNS,
        STOP_BIGRAMS,
        STOP_CHARS,
        _bm25_scores,
        _bot_filter,
        _clean,
        _clock,
        _cosine,
        _freshness,
        _from_vec,
        _informative_terms,
        _jaccard,
        _name_key,
        _norm_key,
        _now,
        _parse_time_span,
        _query_chars,
        _recall_tokens,
        _slot_facts,
        _to_vec,
        _unique_labels,
        logger,
        normalize_platform,
        platform_label,
        platform_of_umo,
    )
else:  # 运行时：包模式优先，按文件直接加载时退回绝对导入
    try:
        from .store_schema import SchemaMixin
        from .store_people import PeopleMixin
        from .store_memory import MemoryMixin
        from .store_messages import MessagesMixin
        from .store_logs import LogsMixin
        from .store_vitals import VitalsMixin
        from .store_wardrobe import WardrobeMixin
        from .store_diary import DiaryMixin
        from .store_util import (
            DEFAULT_SETTINGS,
            KNOWN_PLATFORMS,
            PLATFORM_ALIASES,
            PLATFORM_LABELS,
            RECALL_HALF_LIFE_DAYS,
            RECALL_IMPORTANCE_DECAY,
            RECALL_MIN_REL,
            RECALL_POOL,
            RECALL_W_FRESH,
            RECALL_W_IMPORTANCE,
            RECALL_W_REL,
            SLOT_PATTERNS,
            STOP_BIGRAMS,
            STOP_CHARS,
            _bm25_scores,
            _bot_filter,
            _clean,
            _clock,
            _cosine,
            _freshness,
            _from_vec,
            _informative_terms,
            _jaccard,
            _name_key,
            _norm_key,
            _now,
            _parse_time_span,
            _query_chars,
            _recall_tokens,
            _slot_facts,
            _to_vec,
            _unique_labels,
            logger,
            normalize_platform,
            platform_label,
            platform_of_umo,
        )
    except ImportError:  # 直接按文件加载时
        from store_schema import SchemaMixin
        from store_people import PeopleMixin
        from store_memory import MemoryMixin
        from store_messages import MessagesMixin
        from store_logs import LogsMixin
        from store_vitals import VitalsMixin
        from store_wardrobe import WardrobeMixin
        from store_diary import DiaryMixin
        from store_util import (
            DEFAULT_SETTINGS,
            KNOWN_PLATFORMS,
            PLATFORM_ALIASES,
            PLATFORM_LABELS,
            RECALL_HALF_LIFE_DAYS,
            RECALL_IMPORTANCE_DECAY,
            RECALL_MIN_REL,
            RECALL_POOL,
            RECALL_W_FRESH,
            RECALL_W_IMPORTANCE,
            RECALL_W_REL,
            SLOT_PATTERNS,
            STOP_BIGRAMS,
            STOP_CHARS,
            _bm25_scores,
            _bot_filter,
            _clean,
            _clock,
            _cosine,
            _freshness,
            _from_vec,
            _informative_terms,
            _jaccard,
            _name_key,
            _norm_key,
            _now,
            _parse_time_span,
            _query_chars,
            _recall_tokens,
            _slot_facts,
            _to_vec,
            _unique_labels,
            logger,
            normalize_platform,
            platform_label,
            platform_of_umo,
        )

# 旧 API 兼容：常量/纯函数仍从 store 模块直接取（测试和面板都在用）
__all__ = [
    "DataStore",
    "DEFAULT_SETTINGS",
    "KNOWN_PLATFORMS",
    "PLATFORM_ALIASES",
    "PLATFORM_LABELS",
    "RECALL_HALF_LIFE_DAYS",
    "RECALL_IMPORTANCE_DECAY",
    "RECALL_MIN_REL",
    "RECALL_POOL",
    "RECALL_W_FRESH",
    "RECALL_W_IMPORTANCE",
    "RECALL_W_REL",
    "SLOT_PATTERNS",
    "STOP_BIGRAMS",
    "STOP_CHARS",
    "_bm25_scores",
    "_bot_filter",
    "_clean",
    "_clock",
    "_cosine",
    "_freshness",
    "_from_vec",
    "_informative_terms",
    "_jaccard",
    "_name_key",
    "_norm_key",
    "_now",
    "_parse_time_span",
    "_query_chars",
    "_recall_tokens",
    "_slot_facts",
    "_to_vec",
    "_unique_labels",
    "logger",
    "normalize_platform",
    "platform_label",
    "platform_of_umo",
]


class DataStore(SchemaMixin, PeopleMixin, MemoryMixin, MessagesMixin, LogsMixin,
                 VitalsMixin, WardrobeMixin, DiaryMixin):
    """连接/设置/关闭留在这一层，其余方法见各 mixin。"""

    _CN_NUM = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
               "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
    _PERIODS = (
        (("凌晨",), 0, 6),
        (("早上", "早晨", "上午"), 6, 12),
        (("中午",), 11, 14),
        (("下午",), 12, 18),
        (("傍晚", "晚上", "今晚", "昨晚", "夜里", "深夜"), 18, 24),
    )
    _EXPORT_TABLES = ("memories", "profiles", "relations", "persons",
                      "person_links", "identity_alias")
    def __init__(self, db_path: str, settings: Optional[Dict[str, Any]] = None):
        self.path = str(db_path)
        self.lock = threading.RLock()
        self._conn: Optional[sqlite3.Connection] = None
        self.settings: Dict[str, Any] = dict(DEFAULT_SETTINGS)
        if settings:
            self.settings.update({k: v for k, v in settings.items() if v is not None})
        # 向量回落：Ollama 挂了就别每条查询都等超时
        self._emb_down_until = 0.0
        self._emb_cache: Dict[str, List[float]] = {}
        self._emb_queue: "queue.Queue" = queue.Queue(maxsize=512)
        self._emb_pending: set = set()
        self._emb_pending_lock = threading.Lock()
        self._emb_thread: Optional[threading.Thread] = None
        self._emb_total = 0
        self._emb_failed = 0
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        self._open()
        self._init_schema()
        if self.setting("embedding_enabled"):
            self._ensure_emb_worker()
            if self.setting("embedding_backfill"):
                self.backfill_embeddings(limit=int(self.setting("embedding_backfill_limit", 200)))
    def setting(self, key: str, default: Any = None) -> Any:
        return self.settings.get(key, DEFAULT_SETTINGS.get(key, default))
    def rename_bot(self, old: str, new: str, old_aliases=None, new_aliases=None) -> dict:
        """人格改名：把整个记忆库的 bot_id 从旧名迁到新名，并清掉她自己的旧称呼。

        - bot_id 是命名空间，不迁的话新名字读不到旧记忆（几十万条历史会被拆成两份）
        - 只改「她」的结构化字段，不改聊天原文（别人当时怎么叫的属于历史）
        - 改前先整库备份；整个过程一个事务，失败回滚
        """
        import shutil
        import time

        old = str(old or "").strip()
        new = str(new or "").strip()
        if not new:
            return {"ok": False, "error": "empty new name"}
        try:
            conn = self.conn
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        backup = ""
        if old and old != new:
            try:
                folder = os.path.join(os.path.dirname(self.path), "backups")
                os.makedirs(folder, exist_ok=True)
                backup = os.path.join(folder, "amo_data-%s-rename.db" % time.strftime("%Y%m%d-%H%M%S"))
                with self.lock:
                    try:
                        conn.execute("PRAGMA wal_checkpoint(FULL)")
                    except Exception:
                        pass
                shutil.copy2(self.path, backup)
            except Exception as exc:
                logger.warning("[amo_data] 改名备份失败（继续迁移）: %s" % exc)
                backup = ""
        pairs = []
        if old and old != new:
            pairs.append((old, new))
        fresh = {str(a or "").strip() for a in (new_aliases or [])}
        for item in old_aliases or []:
            text = str(item or "").strip()
            if text and text not in fresh and text != old:
                pairs.append((text, new))
        counts = {}
        texts = {}
        try:
            with self.lock:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    tables = [row[0] for row in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                    )]
                    for table in tables:
                        try:
                            cols = [row[1] for row in conn.execute('PRAGMA table_info("%s")' % table)]
                        except Exception:
                            continue
                        if "bot_id" not in cols or not old or old == new:
                            continue
                        cur = conn.execute('UPDATE "%s" SET bot_id=? WHERE bot_id=?' % table, (new, old))
                        if cur.rowcount:
                            counts[table] = cur.rowcount
                    if pairs:
                        def _fix(table, column, where="", args=()):
                            try:
                                rows = conn.execute(
                                    'SELECT rowid, "%s" FROM "%s" %s' % (column, table, where), args
                                ).fetchall()
                            except Exception:
                                return 0
                            changed = 0
                            for rowid, value in rows:
                                text = str(value or "")
                                fresh_text = text
                                for a, b in pairs:
                                    fresh_text = fresh_text.replace(a, b)
                                if fresh_text != text:
                                    conn.execute(
                                        'UPDATE "%s" SET "%s"=? WHERE rowid=?' % (table, column),
                                        (fresh_text, rowid),
                                    )
                                    changed += 1
                            return changed
                        texts["memories"] = _fix("memories", "content")
                        texts["records"] = _fix("records", "detail")
                        texts["relations"] = _fix("relations", "note")
                        texts["diary"] = _fix("diary", "text")
                        texts["profiles"] = _fix("profiles", "name")
                        texts["persons"] = _fix("persons", "name")
                        texts["cache"] = _fix("cache", "value")
                        texts["messages"] = _fix("messages", "name", "WHERE role='bot'")
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
        except Exception as exc:
            logger.warning("[amo_data] 改名迁移失败: %s" % exc)
            return {"ok": False, "error": str(exc), "backup": backup}
        try:
            conn.execute("INSERT INTO memories_fts(memories_fts) VALUES('rebuild')")
            conn.commit()
        except Exception:
            pass
        try:
            conn.execute("INSERT INTO memories_ftst(memories_ftst) VALUES('rebuild')")
            conn.commit()
        except Exception:
            pass
        updated = sum(int(v) for v in counts.values())
        logger.info(
            "[amo_data] 改名迁移完成：%s → %s，bot_id %d 行，文本 %d 处，备份 %s",
            old or "?", new, updated, sum(texts.values()), backup or "无",
        )
        return {"ok": True, "old": old, "new": new, "updated": updated, "tables": counts,
                "texts": texts, "backup": backup}

    def _open(self) -> None:
        with self.lock:
            self._conn = sqlite3.connect(self.path, check_same_thread=False, timeout=15)
            self._conn.row_factory = sqlite3.Row
            try:
                self._conn.execute("PRAGMA journal_mode=WAL")
            except Exception:
                pass
    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            with self.lock:
                if self._conn is None:
                    self._open()
        assert self._conn is not None
        return self._conn
    def close(self) -> None:
        with self.lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                except Exception:
                    pass
                self._conn = None
        # 让后台向量任务尽快退出（worker 只处理到队列空）
        try:
            self._emb_queue.put_nowait(None)
        except Exception:
            pass
