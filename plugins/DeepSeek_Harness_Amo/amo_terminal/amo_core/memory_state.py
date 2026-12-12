# -*- coding: utf-8 -*-
"""Memory State Updater：把「事实」从只能追加的记忆，升级成会更新当前状态的记忆。

用户 2026-12-01 的原话：
「前几天我要去面试，后几天我已经进公司了、我在吃食堂，Amo 还问面试有消息了吗？」
根因不是记忆太少，而是旧事实和新事实同时存在，模型自己挑一个相信。

这一层只做四件事：

1. ``memory_state``：每个 uid 每个 topic/slot 只保留**一个当前值**；
2. ``memory_state_history``：旧值不删除，进历史，知道「面试 → 已入职」；
3. 新事实覆盖旧事实时，把旧状态相关的旧记忆标 superseded（不再召回）；
4. 回复前只注入当前状态，并过滤掉与当前状态冲突的旧记忆。

不在这层做回复决策，也不把全部历史记忆塞给模型。
"""
from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone

try:
    from astrbot.api import logger
except Exception:  # pragma: no cover - 单元测试/脱框架运行
    logger = logging.getLogger("amo_terminal")

_TZ = timezone(timedelta(hours=8))

try:
    from . import bots as _bots
except ImportError:  # 直接按文件加载时
    import bots as _bots  # type: ignore

try:
    from .memory_fact_resolver import resolve as _resolve
except ImportError:  # 直接按文件加载时
    from memory_fact_resolver import resolve as _resolve  # type: ignore

#: 低于这个置信度不覆盖旧状态（模型拿不准就保留旧的）
MIN_CONFIDENCE = 0.60

#: 状态抽取器系统提示词（独立任务，不加载人格/世界/聊天历史）
STATE_EXTRACT_SYSTEM = """你是“事实状态更新器”。只输出 JSON，不要解释。
输入：今天日期、现有状态（JSON 数组）、最近聊天（[他] 是用户说的，[我] 是角色说的）。
只处理 [他] 的行，只记录用户明确说出的、关于他自己的事实。
不要记录：疑问、猜测、玩笑、别人的事、角色的话、重复的旧事。

每条 update 带这些字段：
topic / slot / value / label / confidence(0~1) /
decision: noop | update | event | conflict | evidence /
strength(0~1) / temporal_certainty(0~1) /
valid_from / valid_to（绝对日期 YYYY-MM-DD，未知留空）/
event_type / time_expr / evidence / evidence_count

decision 规则：
- update：明确的第一人称已完成变化（我已经入职了、我辞职了、我搬到上海了）
- event：过去发生的事，不是当前状态（上周参加了A公司面试、A公司给我发消息了）
- conflict：可能/应该/不知道/如果（我可能不干了）
- evidence：弱支持（今天上班好累、公司食堂、下班了），用 evidence_count 记有几条支持
- noop：和现有状态相同

计划（明天去面试、下个月准备离职）→ topic=schedule，decision=update，slot=today，
valid_from/valid_to 写绝对日期，不要写 employment.status；
“明天要面试”≠“正在面试流程中”。
conflict 的 employment.status 仍写 canonical 值（unemployed/interviewing/…），
不要写 possibly_leaving 这种词。

同一主题只能有一个当前值；新事实覆盖旧事实。
现有状态里已经是同样的值，输出 noop 或直接不输出。
无法确定时不要 update，用 conflict 或 evidence。
topic 用：employment, location, schedule, project, health, relationship,
device, goal, recent_event；新主题可以自己起英文小写名。
slot 用：status, current, today, company, last。
employment.status 只取 seeking/interviewing/interviewed/employed/unemployed/student。
health 只记生病/受伤/不舒服，作息习惯不要写 health。
validity 只取 temporary/current/stable；temporary 必须给 expires_in_hours。

输出：
{"updates":[{"topic":"employment","slot":"status","value":"employed",
"label":"已入职","confidence":0.9,"decision":"update","strength":0.9,
"temporal_certainty":0.95,"valid_from":"2026-12-01","valid_to":"",
"evidence":"我今天第一天正式上班"}],"no_change":false}"""

#: 当前状态注入的字数上限
STATE_RENDER_BUDGET = 320

#: 状态值最长字符
MAX_VALUE_CHARS = 80

#: 弱证据累计到这么多次才允许更新当前状态
_EVIDENCE_TO_UPDATE = 3

#: 状态表：一个 uid 的同一个 topic/slot 只有一行
STATE_SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_state (
    uid TEXT NOT NULL,
    topic TEXT NOT NULL,
    slot TEXT NOT NULL,
    value TEXT DEFAULT '',
    label TEXT DEFAULT '',
    status TEXT DEFAULT '',
    confidence REAL DEFAULT 0,
    validity TEXT DEFAULT 'current',
    source TEXT DEFAULT '',
    evidence TEXT DEFAULT '',
    updated_at REAL DEFAULT 0,
    last_seen_at REAL DEFAULT 0,
    expires_at REAL DEFAULT 0,
    previous_value TEXT DEFAULT '',
    memory_ids TEXT DEFAULT '[]',
    source_message_id TEXT DEFAULT '',
    valid_from REAL DEFAULT 0,
    valid_to REAL DEFAULT 0,
    PRIMARY KEY(uid, topic, slot)
);
CREATE TABLE IF NOT EXISTS memory_state_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uid TEXT NOT NULL,
    topic TEXT NOT NULL,
    slot TEXT NOT NULL,
    old_value TEXT DEFAULT '',
    new_value TEXT DEFAULT '',
    old_status TEXT DEFAULT '',
    new_status TEXT DEFAULT '',
    reason TEXT DEFAULT '',
    evidence TEXT DEFAULT '',
    at REAL DEFAULT 0,
    valid_from REAL DEFAULT 0,
    valid_to REAL DEFAULT 0,
    source_message_id TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_state_history ON memory_state_history(uid, at DESC);
CREATE TABLE IF NOT EXISTS memory_state_evidence (
    uid TEXT NOT NULL,
    topic TEXT NOT NULL,
    slot TEXT NOT NULL,
    value TEXT DEFAULT '',
    count INTEGER DEFAULT 0,
    first_at REAL DEFAULT 0,
    last_at REAL DEFAULT 0,
    evidence TEXT DEFAULT '',
    PRIMARY KEY(uid, topic, slot, value)
);
"""

def build_state_prompt(current_state, lines, today=""):
    """状态抽取器的 user prompt：今天 + 现有状态 + 最近 [他] 的话。"""
    brief = []
    for row in current_state or []:
        if not isinstance(row, dict):
            continue
        brief.append({
            "topic": str(row.get("topic") or ""),
            "slot": str(row.get("slot") or ""),
            "value": str(row.get("value") or ""),
            "label": str(row.get("label") or ""),
        })
    return (
        ("今天：%s\n\n" % today if today else "")
        + "现有状态：\n" + json.dumps(brief, ensure_ascii=False)
        + "\n\n最近聊天：\n" + "\n".join(str(line) for line in (lines or [])[-8:])
    )


def ensure_state_schema(conn):
    """建表/加列；AmoDB.init() 和单测都调这里，SQL 只有一份。"""
    conn.executescript(STATE_SCHEMA)
    # 旧库没有 v2 的列：补列，不重建表
    migrations = {
        "memory_state": (
            ("source_message_id", "TEXT DEFAULT ''"),
            ("valid_from", "REAL DEFAULT 0"),
            ("valid_to", "REAL DEFAULT 0"),
        ),
        "memory_state_history": (
            ("valid_from", "REAL DEFAULT 0"),
            ("valid_to", "REAL DEFAULT 0"),
            ("source_message_id", "TEXT DEFAULT ''"),
        ),
    }
    for table, columns in migrations.items():
        try:
            existing = {row[1] for row in conn.execute("PRAGMA table_info(%s)" % table)}
        except Exception:
            continue
        for name, ddl in columns:
            if name not in existing:
                try:
                    conn.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, name, ddl))
                except Exception:
                    pass
    try:
        conn.execute("UPDATE memory_state SET valid_from=updated_at "
                     "WHERE COALESCE(valid_from,0)=0 AND updated_at>0")
    except Exception:
        pass
    conn.commit()


# ---------------------------------------------------------------- 规范化

_TOPIC_ALIASES = {
    "工作": "employment", "职业": "employment", "就业": "employment",
    "工作状态": "employment", "employment": "employment",
    "地点": "location", "位置": "location", "所在地": "location",
    "城市": "location", "location": "location",
    "项目": "project", "project": "project",
    "日程": "schedule", "计划": "schedule", "schedule": "schedule",
    "身体": "health", "健康": "health", "health": "health",
    "关系": "relationship", "relationship": "relationship",
    "活动": "activity", "正在做": "activity", "activity": "activity",
    "最近": "recent_event", "事件": "recent_event", "recent_event": "recent_event",
    "设备": "device", "device": "device",
    "目标": "goal", "近期目标": "goal", "goal": "goal",
}

_SLOT_ALIASES = {
    "状态": "status", "status": "status",
    "当前": "current", "现在": "current", "current": "current",
    "今天": "today", "today": "today",
    "公司": "company", "company": "company",
    "城市": "current", "地点": "current",
    "最近": "last", "last": "last",
}

_EMPLOYMENT_ALIASES = {
    "seeking": "seeking", "interviewing": "interviewing",
    "interviewed": "interviewed", "employed": "employed",
    "unemployed": "unemployed", "student": "student",
    "求职": "seeking", "找工作": "seeking", "找工作中": "seeking", "待业": "seeking",
    "面试中": "interviewing", "准备面试": "interviewing", "要去面试": "interviewing",
    "面试": "interviewing",
    "面试完": "interviewed", "面试过了": "interviewed", "等通知": "interviewed",
    "等消息": "interviewed",
    "入职": "employed", "已入职": "employed", "在职": "employed",
    "上班": "employed", "工作": "employed", "转正": "employed", "试用期": "employed",
    "职员": "employed", "员工": "employed",
    "辞职": "unemployed", "离职": "unemployed", "失业": "unemployed",
    "被裁": "unemployed", "没工作": "unemployed",
    "不干了": "unemployed", "被开": "unemployed", "被炒": "unemployed",
    "下岗": "unemployed", "待业": "unemployed",
    "找到工作": "employed", "跳槽": "employed", "转行": "employed",
    "换工作": "employed",
    "possibly_leaving": "unemployed", "possible_leave": "unemployed",
    "可能离职": "unemployed", "可能辞职": "unemployed", "可能不干": "unemployed",
    "可能不干了": "unemployed",
    "学生": "student", "上学": "student", "在读": "student",
}

_EMPLOYMENT_LABELS = {
    "seeking": "找工作",
    "interviewing": "面试中",
    "interviewed": "面试完等通知",
    "employed": "已入职",
    "unemployed": "待业",
    "student": "在读",
}


def _norm_key(value, aliases, limit=24):
    text = str(value or "").strip().lower()
    text = text.replace("-", "_").replace(" ", "_")
    text = re.sub(r"[^a-z0-9_\u4e00-\u9fff]+", "_", text).strip("_")
    text = aliases.get(text, text)
    return text[:limit]


def _norm_confidence(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    if number > 1.0 and number <= 100.0:
        number /= 100.0
    return round(max(0.0, min(1.0, number)), 2)


def _norm_employment(value):
    text = str(value or "").strip().lower()
    if text in _EMPLOYMENT_ALIASES:
        return _EMPLOYMENT_ALIASES[text]
    for key, canon in _EMPLOYMENT_ALIASES.items():
        if key and key in text:
            return canon
    return ""


def _parse_when(value, now=None):
    """把 YYYY-MM-DD / ISO / epoch 转成 epoch；认不出返回 0。"""
    if value in (None, ""):
        return 0.0
    if isinstance(value, (int, float)):
        try:
            return float(value)
        except Exception:
            return 0.0
    text = str(value).strip()
    if not text:
        return 0.0
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
            fixed = datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=_TZ)
            return fixed.timestamp()
        if "T" in text:
            fixed = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if fixed.tzinfo is None:
                fixed = fixed.replace(tzinfo=_TZ)
            return fixed.timestamp()
    except Exception:
        return 0.0
    return 0.0


def _source_reliability(raw, source):
    try:
        value = float(raw.get("source_reliability"))
        return max(0.0, min(1.0, value))
    except (TypeError, ValueError):
        pass
    return {
        "user_explicit": 1.0, "user": 1.0, "accumulated": 0.85,
        "inferred": 0.5, "bot_commitment": 0.6, "bot": 0.3,
    }.get(str(source or ""), 1.0)


def normalize_update(raw, now=None):
    """把模型给的一条 fact 规范化；不合格返回 None。

    v2 不再用「confidence < 0.6 一律丢弃」：是否覆盖交给 Fact Resolver，
    confidence 只作为 semantic_strength 的兜底。
    """
    if not isinstance(raw, dict):
        return None
    now = float(now or time.time())
    topic = _norm_key(raw.get("topic"), _TOPIC_ALIASES)
    slot = _norm_key(raw.get("slot"), _SLOT_ALIASES)
    if not topic or not slot:
        return None
    value = str(raw.get("value") or raw.get("status") or raw.get("state") or "").strip()
    label = str(raw.get("label") or "").strip()
    confidence = _norm_confidence(raw.get("confidence"))
    if not value:
        return None
    if confidence <= 0:
        confidence = 0.6
    decision = str(raw.get("decision") or "update").strip().lower()
    if decision not in ("noop", "update", "event", "conflict", "evidence"):
        decision = "update"
    validity = str(raw.get("validity") or "current").strip().lower()
    if validity not in ("temporary", "current", "stable"):
        validity = "current"
    try:
        hours = float(raw.get("expires_in_hours") or 0)
    except (TypeError, ValueError):
        hours = 0.0
    if validity == "temporary" and hours <= 0:
        hours = 8.0
    if hours > 24 * 30:
        hours = 24 * 30
    status = str(raw.get("status") or "").strip()
    # 槽位归一到渲染认识的 key
    if topic == "recent_event":
        slot = "last"
    if topic == "schedule" and slot == "current":
        slot = "today"
    # health 只收「真的不舒服」；作息习惯不要伪装成身体状态；历史事件除外
    if (topic == "health" and decision != "event" and not re.search(
            r"(病|疼|痛|感冒|发烧|咳嗽|不舒服|难受|住院|手术|吃药|受伤|过敏|失眠)",
            value + label)):
        return None
    if topic == "employment" and slot == "status" and decision != "event":
        canonical = _norm_employment(value) or _norm_employment(status)
        if not canonical:
            return None
        value, status = canonical, canonical
        label = label or _EMPLOYMENT_LABELS.get(canonical, canonical)
    if not label:
        label = value[:40]
    source = str(raw.get("source") or "user_explicit").strip()[:24]
    valid_from = _parse_when(raw.get("valid_from"), now)
    valid_to = _parse_when(raw.get("valid_to"), now)
    if not valid_from and decision in ("update", "noop", "conflict"):
        valid_from = now
    try:
        evidence_count = max(1, int(raw.get("evidence_count") or 1))
    except (TypeError, ValueError):
        evidence_count = 1
    result = {
        "topic": topic,
        "slot": slot,
        "value": value[:MAX_VALUE_CHARS],
        "label": label[:60],
        "status": status[:MAX_VALUE_CHARS],
        "confidence": confidence,
        "strength": _norm_confidence(raw.get("strength")
                                     or raw.get("semantic_strength")
                                     or confidence),
        "source_reliability": _source_reliability(raw, source),
        "temporal_certainty": _norm_confidence(
            raw.get("temporal_certainty")
            or (0.9 if validity == "current" else 0.6)),
        "decision": decision,
        "validity": validity,
        "valid_from": valid_from,
        "valid_to": valid_to,
        "expires_at": now + hours * 3600 if validity == "temporary" else 0.0,
        "evidence": str(raw.get("evidence") or "").strip()[:120],
        "evidence_count": evidence_count,
        "event_type": str(raw.get("event_type") or "").strip()[:24],
        "time_expr": str(raw.get("time_expr") or "").strip()[:40],
        "source_message_id": str(raw.get("source_message_id") or "").strip()[:64],
        "source": source,
    }
    if topic == "schedule":
        # 计划表按日期失效：到期后进 history，不再当成“现在”
        result["validity"] = "temporary"
        end = valid_to or valid_from or now
        result["expires_at"] = max(now + 3600.0, float(end) + 86400.0)
    return result


# ---------------------------------------------------------------- 状态存储

class StateStore:
    """memory_state / memory_state_history / memory_state_evidence 的读写。

    只依赖一个带 ``conn`` 和 ``lock`` 的对象（生产是 AmoDB，单测是内存 SQLite）。
    """

    def __init__(self, db):
        self.db = db

    @property
    def conn(self):
        return self.db.conn

    @property
    def lock(self):
        return self.db.lock

    def all(self, uid, now=None):
        uid = str(uid or "").strip()
        if not uid:
            return []
        current = float(now or time.time())
        self.expire(uid, current)
        with self.lock:
            rows = self.conn.execute(
                "SELECT * FROM memory_state WHERE uid=? ORDER BY topic, slot",
                (uid,),
            ).fetchall()
        return [dict(row) for row in rows]

    def get(self, uid, topic, slot):
        with self.lock:
            row = self.conn.execute(
                "SELECT * FROM memory_state WHERE uid=? AND topic=? AND slot=?",
                (str(uid), str(topic), str(slot)),
            ).fetchone()
        return dict(row) if row else None

    def touch(self, uid, update, now=None):
        """NOOP：同值只刷新证据，不写 history。"""
        current = float(now or time.time())
        with self.lock:
            self.conn.execute(
                "UPDATE memory_state SET last_seen_at=?, confidence=MAX(confidence, ?), "
                "label=CASE WHEN ?<>'' THEN ? ELSE label END, "
                "evidence=CASE WHEN ?<>'' THEN ? ELSE evidence END, "
                "valid_from=CASE WHEN COALESCE(valid_from,0)=0 THEN ? ELSE valid_from END "
                "WHERE uid=? AND topic=? AND slot=?",
                (current, update["confidence"], update["label"], update["label"],
                 update["evidence"], update["evidence"], current, str(uid),
                 update["topic"], update["slot"]),
            )
            self.conn.commit()
        return True

    def clear_evidence(self, uid, topic, slot):
        with self.lock:
            self.conn.execute(
                "DELETE FROM memory_state_evidence WHERE uid=? AND topic=? AND slot=?",
                (str(uid), str(topic), str(slot)),
            )
            self.conn.commit()

    def add_evidence(self, uid, update, now=None, window=24 * 3600):
        """弱证据按 24 小时窗口累计；返回累计次数。"""
        current = float(now or time.time())
        uid = str(uid)
        count = max(1, int(update.get("evidence_count") or 1))
        with self.lock:
            row = self.conn.execute(
                "SELECT * FROM memory_state_evidence WHERE uid=? AND topic=? AND slot=? AND value=?",
                (uid, update["topic"], update["slot"], update["value"]),
            ).fetchone()
            if row and current - float(row["last_at"] or 0) > window:
                count = max(1, count)          # 窗口外：重新开始
                first_at = current
            elif row:
                count = int(row["count"] or 0) + count
                first_at = float(row["first_at"] or current)
            else:
                first_at = current
            self.conn.execute(
                "INSERT INTO memory_state_evidence(uid, topic, slot, value, count, "
                "first_at, last_at, evidence) VALUES(?,?,?,?,?,?,?,?) "
                "ON CONFLICT(uid, topic, slot, value) DO UPDATE SET "
                "count=excluded.count, first_at=excluded.first_at, "
                "last_at=excluded.last_at, evidence=excluded.evidence",
                (uid, update["topic"], update["slot"], update["value"], count,
                 first_at, current, update.get("evidence") or ""),
            )
            self.conn.commit()
        return count

    @staticmethod
    def _possible_slot(slot):
        return "possible_change" if slot == "status" else "%s_possible" % slot

    def set_possible(self, uid, update, now=None, ttl=7 * 86400):
        """CONFLICT：保留当前状态，只记一条低置信度的待确认值。"""
        current = float(now or time.time())
        slot = self._possible_slot(update["slot"])
        with self.lock:
            self.conn.execute(
                "INSERT INTO memory_state(uid, topic, slot, value, label, status, "
                "confidence, validity, source, evidence, updated_at, last_seen_at, "
                "expires_at, valid_from, source_message_id) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(uid, topic, slot) DO UPDATE SET "
                "value=excluded.value, label=excluded.label, status=excluded.status, "
                "confidence=excluded.confidence, validity=excluded.validity, "
                "source=excluded.source, evidence=excluded.evidence, "
                "updated_at=excluded.updated_at, last_seen_at=excluded.last_seen_at, "
                "expires_at=excluded.expires_at, valid_from=excluded.valid_from, "
                "source_message_id=excluded.source_message_id",
                (str(uid), update["topic"], slot, update["value"], update["label"],
                 "possible", min(0.6, update["confidence"]), "temporary",
                 update.get("source") or "user_explicit", update.get("evidence") or "",
                 current, current, current + ttl, current,
                 update.get("source_message_id") or ""),
            )
            self.conn.commit()
        return True

    def clear_possible(self, uid, topic, slot):
        with self.lock:
            self.conn.execute(
                "DELETE FROM memory_state WHERE uid=? AND topic=? AND slot IN (?,?)",
                (str(uid), str(topic), self._possible_slot(slot),
                 "possible_change" if slot == "status" else "%s_possible" % slot),
            )
            self.conn.commit()

    def expire(self, uid, now=None):
        """临时状态到期：进历史，从当前状态删除。"""
        uid = str(uid or "").strip()
        current = float(now or time.time())
        with self.lock:
            rows = self.conn.execute(
                "SELECT * FROM memory_state WHERE uid=? AND expires_at>0 AND expires_at<=?",
                (uid, current),
            ).fetchall()
            for row in rows:
                self.conn.execute(
                    "INSERT INTO memory_state_history(uid, topic, slot, old_value, new_value, "
                    "old_status, new_status, reason, evidence, at, valid_from, valid_to, "
                    "source_message_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (uid, row["topic"], row["slot"], row["value"], "", row["status"], "",
                     "expired", row["evidence"] or "", current,
                     row["valid_from"] or row["updated_at"] or current, current,
                     row["source_message_id"] or ""),
                )
            if rows:
                self.conn.execute(
                    "DELETE FROM memory_state WHERE uid=? AND expires_at>0 AND expires_at<=?",
                    (uid, current),
                )
                self.conn.commit()
        return [dict(row) for row in rows]

    def apply(self, uid, update, now=None):
        """写入一条规范化后的更新。同值只续期，不同值进历史再覆盖。"""
        uid = str(uid or "").strip()
        current = float(now or time.time())
        topic, slot = update["topic"], update["slot"]
        valid_from = float(update.get("valid_from") or current)
        valid_to = float(update.get("valid_to") or 0)
        with self.lock:
            row = self.conn.execute(
                "SELECT * FROM memory_state WHERE uid=? AND topic=? AND slot=?",
                (uid, topic, slot),
            ).fetchone()
            old = dict(row) if row else None
            if old and str(old.get("value") or "") == update["value"] \
                    and str(old.get("status") or "") == update["status"]:
                expires = float(update.get("expires_at") or 0)
                self.conn.execute(
                    "UPDATE memory_state SET last_seen_at=?, confidence=MAX(confidence, ?), "
                    "label=CASE WHEN ?<>'' THEN ? ELSE label END, "
                    "evidence=CASE WHEN ?<>'' THEN ? ELSE evidence END, "
                    "expires_at=?, valid_from=CASE WHEN COALESCE(valid_from,0)=0 THEN ? "
                    "ELSE valid_from END "
                    "WHERE uid=? AND topic=? AND slot=?",
                    (current, update["confidence"], update["label"], update["label"],
                     update["evidence"], update["evidence"], expires, valid_from,
                     uid, topic, slot),
                )
                self.conn.commit()
                self.clear_evidence(uid, topic, slot)
                return {"result": "same", "old": old, "new": update}

            previous = str(old.get("value") or "") if old else ""
            if old:
                self.conn.execute(
                    "INSERT INTO memory_state_history(uid, topic, slot, old_value, new_value, "
                    "old_status, new_status, reason, evidence, at, valid_from, valid_to, "
                    "source_message_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (uid, topic, slot, old.get("value") or "", update["value"],
                     old.get("status") or "", update["status"], "updated",
                     update["evidence"], current,
                     old.get("valid_from") or old.get("updated_at") or current,
                     current, update.get("source_message_id") or ""),
                )
            self.conn.execute(
                "INSERT INTO memory_state(uid, topic, slot, value, label, status, confidence, "
                "validity, source, evidence, updated_at, last_seen_at, expires_at, "
                "previous_value, memory_ids, source_message_id, valid_from, valid_to) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(uid, topic, slot) DO UPDATE SET "
                "value=excluded.value, label=excluded.label, status=excluded.status, "
                "confidence=excluded.confidence, validity=excluded.validity, "
                "source=excluded.source, evidence=excluded.evidence, "
                "updated_at=excluded.updated_at, last_seen_at=excluded.last_seen_at, "
                "expires_at=excluded.expires_at, previous_value=excluded.previous_value, "
                "source_message_id=excluded.source_message_id, "
                "valid_from=excluded.valid_from, valid_to=excluded.valid_to",
                (uid, topic, slot, update["value"], update["label"], update["status"],
                 update["confidence"], update["validity"], update["source"],
                 update["evidence"], current, current,
                 float(update.get("expires_at") or 0), previous, "[]",
                 update.get("source_message_id") or "", valid_from, valid_to),
            )
            self.conn.commit()
            self.clear_evidence(uid, topic, slot)
        return {"result": "changed" if old else "created", "old": old, "new": update,
                "previous_value": previous}

    def history(self, uid, limit=20):
        with self.lock:
            rows = self.conn.execute(
                "SELECT * FROM memory_state_history WHERE uid=? ORDER BY id DESC LIMIT ?",
                (str(uid), max(1, int(limit or 20))),
            ).fetchall()
        return [dict(row) for row in rows]

    def set_previous(self, uid, topic, slot, value):
        """补写 previous_value（首次状态是从旧记忆推断出来的时候用）。"""
        with self.lock:
            self.conn.execute(
                "UPDATE memory_state SET previous_value=? WHERE uid=? AND topic=? AND slot=?",
                (str(value or ""), str(uid), str(topic), str(slot)),
            )
            self.conn.commit()
        return True

    def record_history(self, uid, topic, slot, old_value, new_value, reason="",
                       evidence="", now=None, valid_from=0, valid_to=0,
                       source_message_id=""):
        """补一条推断出来的迁移。"""
        with self.lock:
            self.conn.execute(
                "INSERT INTO memory_state_history(uid, topic, slot, old_value, new_value, "
                "old_status, new_status, reason, evidence, at, valid_from, valid_to, "
                "source_message_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (str(uid), str(topic), str(slot), str(old_value or ""),
                 str(new_value or ""), str(old_value or ""), str(new_value or ""),
                 str(reason or ""), str(evidence or ""), float(now or time.time()),
                 float(valid_from or 0), float(valid_to or 0),
                 str(source_message_id or "")),
            )
            self.conn.commit()
        return True


# ---------------------------------------------------------------- 渲染

def _stamp(ts):
    try:
        return datetime.fromtimestamp(float(ts), _TZ).strftime("%m-%d")
    except Exception:
        return ""


def _has(text, words):
    return any(word in text for word in words)


def _fresh(row, seconds, now):
    try:
        return now - float(row.get("last_seen_at") or row.get("updated_at") or 0) <= seconds
    except Exception:
        return False


def _employment_word(status):
    return _EMPLOYMENT_LABELS.get(status, status or "")


def _short_date(ts):
    try:
        return datetime.fromtimestamp(float(ts), _TZ).strftime("%Y-%m-%d")
    except Exception:
        return ""


def render_state(store, uid, query="", now=None, budget=STATE_RENDER_BUDGET):
    """把当前状态渲染成结构化短块：[CURRENT_STATE] + 键值行。"""
    now = float(now or time.time())
    rows = store.all(uid, now=now)
    if not rows:
        return ""
    data = {(row.get("topic"), row.get("slot")): row for row in rows}
    core, optional = [], []

    def val(row):
        return str(row.get("label") or row.get("value") or "").strip()

    employment = data.get(("employment", "status"))
    if employment:
        core.append("工作状态：%s" % str(employment.get("status") or employment.get("value") or ""))
    company = data.get(("employment", "company"))
    if company and val(company):
        core.append("公司：%s" % val(company))
    location = data.get(("location", "current"))
    if location and val(location):
        core.append("位置：%s" % val(location))

    schedule = data.get(("schedule", "today")) or data.get(("schedule", "current"))
    if not schedule:
        schedule = next((row for (topic, _slot), row in data.items()
                         if topic == "schedule"), None)
    if schedule and val(schedule):
        day = _short_date(schedule.get("valid_from") or schedule.get("updated_at"))
        optional.append("日程：%s%s" % (day + " " if day else "", val(schedule)))

    project = data.get(("project", "current"))
    if project and val(project):
        optional.append("项目：%s" % val(project))
    health = data.get(("health", "current"))
    if health and val(health):
        optional.append("身体：%s" % val(health))
    relationship = data.get(("relationship", "status"))
    if relationship and val(relationship):
        optional.append("关系：%s" % val(relationship))
    device = data.get(("device", "current"))
    if device and val(device):
        optional.append("设备：%s" % val(device))
    goal = data.get(("goal", "current"))
    if goal and val(goal):
        optional.append("目标：%s" % val(goal))
    recent = data.get(("recent_event", "last"))
    if recent and val(recent):
        optional.append("最近：%s" % val(recent))

    possible = data.get(("employment", "possible_change"))
    if possible and val(possible):
        optional.append("待确认：%s（低置信）" % val(possible))

    updated = max((float(row.get("updated_at") or 0) for row in rows), default=0)
    lines = ["[CURRENT_STATE]"] + core + optional
    if updated:
        lines.append("更新时间：%s" % _short_date(updated))
    lines.append("原则：当前状态优先于已失效状态；历史事件仍可在相关时使用。")

    while optional and len("\n".join(lines)) > budget:
        optional.pop()
        lines = ["[CURRENT_STATE]"] + core + optional
        if updated:
            lines.append("更新时间：%s" % _short_date(updated))
        lines.append("原则：当前状态优先于已失效状态；历史事件仍可在相关时使用。")
    return "\n".join(lines) if (core or optional) else ""


# ---------------------------------------------------------------- 插件方法

class MemoryStateMixin:
    """挂在 HumanCorePlugin 上；不直接决定回复。"""

    def _state_store(self):
        store = getattr(self, "_memory_state_store", None)
        if store is None:
            store = StateStore(self.db)
            self._memory_state_store = store
        return store

    def _state_snapshot(self, uid):
        try:
            return self._state_store().all(uid)
        except Exception as exc:
            logger.debug("[amo] 读当前状态失败: %s" % exc)
            return []

    def _state_render(self, uid, query=""):
        try:
            return render_state(self._state_store(), uid, query)
        except Exception as exc:
            logger.debug("[amo] 渲染当前状态失败: %s" % exc)
            return ""

    def _state_note(self, uid, text, event=None):
        """每轮用户消息后做一次便宜检测。

        返回 True 仅表示「明确的状态变化」——调用方在本轮回复前同步更新；
        其余强/弱信号全部转后台，不再默认同步调模型。
        """
        if not self.cfg_bool("memory_state_enabled", True):
            return None
        uid = str(uid or "").strip()
        text = str(text or "")
        if not uid or not text:
            return None
        strong = bool(_STRONG_STATE_RE.search(text)) and bool(_STATE_STATEMENT_RE.search(text))
        weak = bool(_WEAK_STATE_RE.search(text))
        if not (strong or weak):
            return None
        try:
            private = bool(event.is_private_chat()) if event is not None else True
        except Exception:
            private = True
        relation = ""
        try:
            relation = str((self.db.get_profile(uid) or {}).get("relation") or "")
        except Exception:
            pass
        # 群里别人的状态不追；只有他本人（私聊/恋人）才值得长期记
        if not private and relation not in ("相恋", "恋人", "主人"):
            return None
        umo = ""
        try:
            umo = str(event.unified_msg_origin or "") if event is not None else ""
        except Exception:
            umo = ""
        if not private:
            try:
                home = str((self.db.get_profile(uid) or {}).get("private_umo") or "")
                if home:
                    umo = home
            except Exception:
                pass
        # 只有「我已经辞职了/我入职了/我搬到X」这类明确变化才同步；
        # 「我今天在公司吃饭」只后台抽，不拖慢本轮回复。
        sync = bool(_SYNC_STATE_RE.search(text))
        try:
            self.db.kv_set("state_dirty:" + uid,
                           {"text": text[:200], "ts": time.time(),
                            "strong": strong, "sync": sync})
        except Exception:
            pass
        if sync:
            return True
        now = time.time()
        try:
            last = float(self.db.kv_get("state_last_check_ts:" + uid, 0) or 0)
        except Exception:
            last = 0.0
        if not strong and last and now - last < 300:
            return False
        try:
            self._spawn(self._state_refresh(uid, umo, reason="message",
                                            force=strong, extra_text=text))
        except Exception as exc:
            logger.debug("[amo] 状态抽取调度失败: %s" % exc)
        return False

    async def _state_refresh(self, uid, umo="", lines=None, reason="", force=False,
                             extra_text="", line_limit=4):
        """调一次状态抽取器，更新 current_state。失败绝不影响聊天。"""
        if not self.cfg_bool("memory_state_enabled", True):
            return {}
        uid = str(uid or "").strip()
        if not uid:
            return {}
        refreshing = getattr(self, "_state_refreshing", None)
        if refreshing is None:
            refreshing = set()
            self._state_refreshing = refreshing
        if uid in refreshing:
            return {}
        refreshing.add(uid)
        try:
            now = time.time()
            if not force:
                try:
                    last = float(self.db.kv_get("state_last_check_ts:" + uid, 0) or 0)
                except Exception:
                    last = 0.0
                if last and now - last < 300:
                    return {}
            if lines is None:
                # 抽 60 行再筛他的话，避免关键句落在窗口外
                rows = await self._recent_by_uid(uid, 60, umo=umo)
                lines = []
                for row in rows or []:
                    if not isinstance(row, dict):
                        continue
                    content = str(row.get("content") or "").strip()
                    if not content:
                        continue
                    role = str(row.get("role") or "")
                    who = "[我]" if role in ("bot", "assistant") else "[他]"
                    lines.append(who + " " + content[:160])
            # 正常抽取只给最近 2~4 条他自己的话；bootstrap 才放宽
            count = max(1, int(line_limit or 4))
            lines = [str(line) for line in (lines or [])
                     if str(line).startswith("[他]")][-count:]
            current_text = str(extra_text or "").strip()
            if current_text and not any(current_text[:60] in line for line in lines):
                lines.append("[他] " + current_text[:160])
                lines = lines[-count:]
            if not lines:
                return {}
            today = datetime.fromtimestamp(now, _TZ).strftime("%Y-%m-%d")
            current = self._state_snapshot(uid)
            updates = await self.llm.extract_state_changes(umo, current, lines, today=today)
            outcome = await self._state_apply(uid, updates, source="user_explicit", now=now)
            try:
                self.db.kv_set("state_last_check_ts:" + uid, now)
                self.db.kv_set("state_dirty:" + uid, 0)
            except Exception:
                pass
            if outcome.get("changes"):
                logger.info("[amo] 当前状态更新：%s（%s）%s"
                            % ((self.db.get_profile(uid) or {}).get("name") or uid, uid,
                               "; ".join("%s.%s=%s" % (c["new"]["topic"], c["new"]["slot"],
                                                       c["new"]["label"])
                                         for c in outcome["changes"])))
            return {"updates": len(updates or []),
                    "changes": len(outcome.get("changes") or []),
                    "actions": outcome.get("actions") or {}}
        except Exception as exc:
            logger.debug("[amo] 状态抽取失败（不影响聊天）: %s" % exc)
            return {}
        finally:
            refreshing.discard(uid)

    async def _state_apply(self, uid, updates, source="user_explicit", now=None):
        """Resolver 入口：NOOP / UPDATE / NEW_EVENT / CONFLICT / EVIDENCE。"""
        store = self._state_store()
        current_now = float(now or time.time())
        changes, actions = [], {}
        for raw in updates or []:
            fact = normalize_update(raw, current_now)
            if not fact:
                continue
            fact["source"] = source
            row = store.get(uid, fact["topic"], fact["slot"])
            action = _resolve(fact, row, current_now)
            actions[action] = actions.get(action, 0) + 1
            if action == "noop":
                store.touch(uid, fact, current_now)
                store.clear_evidence(uid, fact["topic"], fact["slot"])
            elif action == "update":
                result = store.apply(uid, fact, current_now)
                store.clear_possible(uid, fact["topic"], fact["slot"])
                if result.get("result") in ("created", "changed"):
                    changes.append(result)
            elif action == "new_event":
                try:
                    await self._state_write_event(uid, fact, current_now)
                except Exception as exc:
                    logger.debug("[amo] 事件写入失败: %s" % exc)
            elif action == "conflict":
                store.set_possible(uid, fact, current_now)
            elif action == "evidence":
                cnt = store.add_evidence(uid, fact, current_now)
                if cnt >= _EVIDENCE_TO_UPDATE:
                    fact["decision"] = "update"
                    fact["confidence"] = max(0.72, fact.get("confidence") or 0)
                    fact["source"] = "accumulated"
                    result = store.apply(uid, fact, current_now)
                    store.clear_possible(uid, fact["topic"], fact["slot"])
                    if result.get("result") in ("created", "changed"):
                        changes.append(result)
        return {"changes": changes, "actions": actions}

    async def _state_write_event(self, uid, fact, now):
        """NEW_EVENT：写历史事件，不动 current_state。"""
        when = _short_date(fact.get("valid_from") or now)
        text = fact.get("label") or fact.get("value") or ""
        content = "【事件】%s %s" % (when, text)
        writer = getattr(self, "_write_memory_checked", None)
        if callable(writer):
            await writer(uid, content, kind="history_event", tier=1)
        else:
            await self._data_call("remember", self._data_bot_id(), uid, content,
                                  "history_event", 0.5, "private", "")
        return True

    async def _state_bootstrap(self):
        """启动时给最近私聊过的人补一次当前状态（已有状态就跳过）。"""
        if not self.cfg_bool("memory_state_enabled", True):
            return
        if not self.cfg_bool("memory_state_bootstrap", True):
            return
        try:
            users = self.db.active_profiles(time.time() - 7 * 86400, limit=5)
        except Exception:
            users = []
        for user in users or []:
            uid = str(user.get("uid") or "").strip()
            if not uid:
                continue
            try:
                if self._state_snapshot(uid):
                    continue
                profile = self.db.get_profile(uid) or {}
                home = str(profile.get("private_umo") or "").strip()
                if not home:
                    continue
                await self._state_refresh(uid, home, reason="bootstrap",
                                          force=True, line_limit=12)
            except Exception as exc:
                logger.debug("[amo] 状态自举失败（%s）: %s" % (uid, exc))


#: 明确的状态变化：只有这些才在本轮回复前同步更新
_SYNC_STATE_RE = re.compile(
    r"(?:我|俺)(?:已经|刚|今天|昨天|现在|正式)?[^。！？\n]{0,12}"
    r"(?:辞职|离职|入职|进公司|搬到|搬去|分手|复婚|结婚|住院|手术|被开|被炒)"
)

#: 强信号：一出现就立刻安排状态抽取（不等 5 分钟）
_STRONG_STATE_RE = re.compile(
    r"(面试|入职|辞职|离职|失业|录用|offer|试用期|转正|搬家|搬去|搬到|"
    r"分手|复合|结婚|住院|手术|换工作|换城市|不干了|被开了|被炒了|"
    r"找到工作|跳槽|转行|下岗|待业)"
)

#: 陈述句标记：没有这些词的「面试/工作」多半是在问别人或问 Amo
_STATE_STATEMENT_RE = re.compile(
    r"(我|俺|本人|已经|刚|今天|昨天|现在|正在|完了|结束了|通过了|没通过|"
    r"入职了|上班了|辞职了|要去|准备|明天|后天|下周|不干了|被开了|被炒了|"
    r"找到工作|跳槽|转行|下岗|待业)"
)

#: 弱信号：私聊/恋人，最多 5 分钟一次
_WEAK_STATE_RE = re.compile(
    r"(上班|下班|加班|公司|工作|项目|生病|感冒|发烧|食堂|出差|"
    r"开学|放假|实习|住在|搬到|城市)"
)


__all__ = [
    "MIN_CONFIDENCE", "STATE_RENDER_BUDGET", "STATE_SCHEMA",
    "STATE_EXTRACT_SYSTEM", "build_state_prompt",
    "ensure_state_schema", "StateStore", "normalize_update",
    "render_state", "MemoryStateMixin",
]
