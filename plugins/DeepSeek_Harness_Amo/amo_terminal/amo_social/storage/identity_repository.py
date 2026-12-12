# -*- coding: utf-8 -*-
"""身份库读写：当前身份、别名、身份事件。

三条硬规则：

1. 改昵称是「事件驱动」的：先写 pending 事件，外部确认成功后才改当前昵称；
2. 旧昵称不会丢，降级成 historical；新昵称升成 current；
3. 性别 / 年龄是身份属性，昵称怎么改都不动它们。
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Optional

from .social_db import utc_now

ALIAS_CURRENT = "current"
ALIAS_HISTORICAL = "historical"
ALIAS_PREFERRED = "preferred"
ALIAS_CUSTOM = "custom"

ALIAS_TYPES = (ALIAS_CURRENT, ALIAS_HISTORICAL, ALIAS_PREFERRED, ALIAS_CUSTOM)

EVENT_BOOTSTRAP = "identity_created"
EVENT_NICKNAME_CHANGED = "nickname_changed"
EVENT_EXTERNAL_CHANGE = "external_change"
EVENT_PERSONA_CHANGED = "persona_changed"

STATUS_PENDING = "pending"
STATUS_DONE = "done"
STATUS_VERIFY_FAILED = "verify_failed"
STATUS_FAILED = "failed"

_ALIAS_ORDER = {ALIAS_CURRENT: 0, ALIAS_PREFERRED: 1, ALIAS_CUSTOM: 2, ALIAS_HISTORICAL: 3}


@dataclass(frozen=True)
class Alias:
    alias: str
    alias_type: str
    enabled: bool = True
    source: str = ""
    created_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "alias": self.alias,
            "alias_type": self.alias_type,
            "enabled": self.enabled,
            "source": self.source,
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class Identity:
    account_id: str
    current_nickname: str
    persona_name: str = ""
    display_name: str = ""
    gender: str = ""
    age: Optional[int] = None
    identity_version: int = 1
    updated_at: str = ""
    last_sync_at: str = ""

    @property
    def version(self) -> int:
        return int(self.identity_version or 1)

    def to_dict(self) -> dict[str, Any]:
        return {
            "account_id": self.account_id,
            "current_nickname": self.current_nickname,
            "persona_name": self.persona_name,
            "display_name": self.display_name,
            "gender": self.gender,
            "age": self.age,
            "identity_version": self.identity_version,
            "updated_at": self.updated_at,
            "last_sync_at": self.last_sync_at,
        }


@dataclass(frozen=True)
class IdentityChange:
    changed: bool
    old_nickname: str
    new_nickname: str
    identity_version: int
    event_id: Optional[int] = None
    status: str = STATUS_DONE
    reason: str = ""
    account_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "changed": self.changed,
            "old_nickname": self.old_nickname,
            "new_nickname": self.new_nickname,
            "identity_version": self.identity_version,
            "event_id": self.event_id,
            "status": self.status,
            "reason": self.reason,
        }


def _row_to_identity(row) -> Identity:
    return Identity(
        account_id=str(row.get("account_id") or ""),
        current_nickname=str(row.get("current_nickname") or ""),
        persona_name=str(row.get("persona_name") or ""),
        display_name=str(row.get("display_name") or ""),
        gender=str(row.get("gender") or ""),
        age=(int(row["age"]) if row.get("age") not in (None, "") else None),
        identity_version=int(row.get("identity_version") or 1),
        updated_at=str(row.get("updated_at") or ""),
        last_sync_at=str(row.get("last_sync_at") or ""),
    )


class IdentityRepository:
    """所有 SQL 都在这里；上层（manager / nickname / sync）不直接写 SQL。"""

    def __init__(self, db):
        self.db = db

    # ---------- 读 ----------
    def get(self, account_id) -> Optional[Identity]:
        account_id = str(account_id or "").strip()
        if not account_id:
            return None
        row = self.db.one("SELECT * FROM amo_identity WHERE account_id=?", (account_id,))
        return _row_to_identity(row) if row else None

    def aliases(self, account_id, *, enabled_only=True, types=None) -> list[Alias]:
        account_id = str(account_id or "").strip()
        if not account_id:
            return []
        sql = "SELECT alias, alias_type, enabled, source, created_at FROM amo_identity_aliases WHERE account_id=?"
        params: list[Any] = [account_id]
        if enabled_only:
            sql += " AND enabled=1"
        rows = self.db.query(sql, tuple(params))
        result = [Alias(
            alias=str(row.get("alias") or ""),
            alias_type=str(row.get("alias_type") or ""),
            enabled=bool(row.get("enabled")),
            source=str(row.get("source") or ""),
            created_at=str(row.get("created_at") or ""),
        ) for row in rows]
        if types:
            wanted = set(types)
            result = [item for item in result if item.alias_type in wanted]
        result.sort(key=lambda item: (_ALIAS_ORDER.get(item.alias_type, 9), -len(item.alias), item.alias))
        return result

    def alias_types(self, account_id) -> dict[str, str]:
        return {item.alias: item.alias_type for item in self.aliases(account_id)}

    # ---------- 身份 ----------
    def ensure(self, account_id, current_nickname, *, persona_name="", display_name="",
               gender="", age=None) -> Identity:
        account_id = str(account_id or "").strip()
        nickname = str(current_nickname or "").strip()
        if not account_id:
            raise ValueError("account_id 不能为空")
        if not nickname:
            raise ValueError("current_nickname 不能为空")
        with self.db.lock, self.db.conn:
            row = self.db.one("SELECT * FROM amo_identity WHERE account_id=?", (account_id,))
            now = utc_now()
            if row is None:
                self.db.conn.execute(
                    "INSERT INTO amo_identity(account_id,current_nickname,persona_name,display_name,"
                    "gender,age,identity_version,updated_at,created_ts) VALUES(?,?,?,?,?,?,?,?,?)",
                    (account_id, nickname, str(persona_name or ""), str(display_name or ""),
                     str(gender or ""), (int(age) if age not in (None, "") else None), 1, now, time.time()),
                )
                self._set_alias(account_id, nickname, ALIAS_CURRENT, source="bootstrap",
                                created_at=now, conn=None)
                self.db.conn.execute(
                    "INSERT INTO amo_identity_events(account_id,event_type,old_value,new_value,reason,"
                    "source,status,notified,created_at,updated_at,created_ts) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (account_id, EVENT_BOOTSTRAP, "", nickname, "首次建立身份",
                     "bootstrap", STATUS_DONE, 1, now, now, time.time()),
                )
            else:
                # 只补空字段，绝不覆盖已有昵称/性别/年龄
                updates, params = [], []
                if persona_name and str(row.get("persona_name") or "") != str(persona_name):
                    updates.append("persona_name=?")
                    params.append(str(persona_name))
                if display_name and str(row.get("display_name") or "") != str(display_name):
                    updates.append("display_name=?")
                    params.append(str(display_name))
                if gender and not str(row.get("gender") or ""):
                    updates.append("gender=?")
                    params.append(str(gender))
                if age not in (None, "") and row.get("age") in (None, ""):
                    updates.append("age=?")
                    params.append(int(age))
                if updates:
                    updates.append("updated_at=?")
                    params.append(now)
                    params.append(account_id)
                    self.db.conn.execute(
                        "UPDATE amo_identity SET %s WHERE account_id=?" % ", ".join(updates),
                        tuple(params),
                    )
                self._set_alias(account_id, nickname, ALIAS_CURRENT, source="bootstrap",
                                created_at=now, conn=None)
            row = self.db.one("SELECT * FROM amo_identity WHERE account_id=?", (account_id,))
        return _row_to_identity(row)

    def set_persona(self, account_id, persona_name="", display_name="") -> bool:
        account_id = str(account_id or "").strip()
        if not account_id:
            return False
        updates, params = [], []
        if persona_name:
            updates.append("persona_name=?")
            params.append(str(persona_name))
        if display_name:
            updates.append("display_name=?")
            params.append(str(display_name))
        if not updates:
            return False
        with self.db.lock, self.db.conn:
            row = self.db.one("SELECT * FROM amo_identity WHERE account_id=?", (account_id,))
            if not row:
                return False
            changed = any(str(row.get(key) or "") != value
                          for key, value in (("persona_name", persona_name), ("display_name", display_name))
                          if value)
            if not changed:
                return False
            updates.append("updated_at=?")
            params.append(utc_now())
            params.append(account_id)
            self.db.conn.execute(
                "UPDATE amo_identity SET %s WHERE account_id=?" % ", ".join(updates), tuple(params)
            )
            return True

    def set_attrs(self, account_id, *, gender=None, age=None) -> bool:
        """只改传进来的属性；None 表示不动。"""
        account_id = str(account_id or "").strip()
        updates, params = [], []
        if gender is not None:
            updates.append("gender=?")
            params.append(str(gender or ""))
        if age is not None:
            updates.append("age=?")
            params.append(int(age) if str(age).strip() not in ("", "None") else None)
        if not account_id or not updates:
            return False
        with self.db.lock, self.db.conn:
            if not self.db.one("SELECT 1 AS x FROM amo_identity WHERE account_id=?", (account_id,)):
                return False
            updates.append("updated_at=?")
            params.append(utc_now())
            params.append(account_id)
            self.db.conn.execute(
                "UPDATE amo_identity SET %s WHERE account_id=?" % ", ".join(updates), tuple(params)
            )
            return True

    def touch_sync(self, account_id, when="") -> None:
        account_id = str(account_id or "").strip()
        if not account_id:
            return
        with self.db.lock, self.db.conn:
            self.db.conn.execute("UPDATE amo_identity SET last_sync_at=? WHERE account_id=?",
                                 (when or utc_now(), account_id))

    # ---------- 别名的底层操作 ----------
    def _set_alias(self, account_id, alias, alias_type, *, source="", created_at="", conn=None,
                   enabled=True) -> bool:
        """写一条别名。已有 custom 时不被 preferred/bootstrap 覆盖，只恢复启用。"""
        alias = str(alias or "").strip()
        if not alias:
            return False
        now = utc_now()
        conn = conn or self.db.conn
        row = conn.execute(
            "SELECT id, alias_type FROM amo_identity_aliases WHERE account_id=? AND alias=?",
            (account_id, alias),
        ).fetchone()
        if row is not None:
            current_type = str(row[1] or "")
            final_type = current_type
            # current 永远优先：一个人现在的昵称不可能停在 custom/preferred。
            # 其余情况下 custom 不被 preferred/bootstrap/historical 降级。
            if (alias_type == ALIAS_CURRENT or current_type != ALIAS_CUSTOM
                    or alias_type == ALIAS_CUSTOM):
                final_type = alias_type
            conn.execute(
                "UPDATE amo_identity_aliases SET alias_type=?, enabled=?, updated_at=? WHERE id=?",
                (final_type, 1 if enabled else 0, now, int(row[0])),
            )
            return False
        conn.execute(
            "INSERT INTO amo_identity_aliases(account_id,alias,alias_type,enabled,source,created_at,updated_at)"
            " VALUES(?,?,?,?,?,?,?)",
            (account_id, alias, alias_type, 1 if enabled else 0, str(source or ""),
             created_at or now, now),
        )
        return True

    def add_alias(self, account_id, alias, alias_type, *, source="") -> bool:
        account_id = str(account_id or "").strip()
        alias = str(alias or "").strip()
        if not account_id or not alias:
            return False
        if alias_type not in ALIAS_TYPES:
            raise ValueError("未知别名类型: %s" % alias_type)
        with self.db.lock, self.db.conn:
            if not self.db.one("SELECT 1 AS x FROM amo_identity WHERE account_id=?", (account_id,)):
                return False
            return self._set_alias(account_id, alias, alias_type, source=source)

    def disable_alias(self, account_id, alias) -> bool:
        account_id = str(account_id or "").strip()
        alias = str(alias or "").strip()
        with self.db.lock, self.db.conn:
            cur = self.db.conn.execute(
                "UPDATE amo_identity_aliases SET enabled=0, updated_at=? WHERE account_id=? AND alias=?",
                (utc_now(), account_id, alias),
            )
            return cur.rowcount > 0

    def _apply_alias_switch(self, account_id, old_nickname, new_nickname, now) -> None:
        conn = self.db.conn
        if new_nickname:
            conn.execute(
                "UPDATE amo_identity_aliases SET alias_type=?, updated_at=?"
                " WHERE account_id=? AND alias_type=? AND alias<>?",
                (ALIAS_HISTORICAL, now, account_id, ALIAS_CURRENT, new_nickname),
            )
            if old_nickname and old_nickname != new_nickname:
                self._set_alias(account_id, old_nickname, ALIAS_HISTORICAL,
                                source="nickname_change", created_at=now, conn=conn)
            self._set_alias(account_id, new_nickname, ALIAS_CURRENT,
                            source="nickname_change", created_at=now, conn=conn)

    # ---------- 事件 ----------
    def begin_change(self, account_id, new_nickname, *, source, reason="", request_id=None,
                     event_type=EVENT_NICKNAME_CHANGED) -> dict[str, Any]:
        """先落一条 pending 事件（不碰当前昵称），进程崩了也能靠它恢复。"""
        account_id = str(account_id or "").strip()
        new_nickname = str(new_nickname or "").strip()
        if not account_id or not new_nickname:
            raise ValueError("account_id / new_nickname 不能为空")
        with self.db.lock, self.db.conn:
            row = self.db.one("SELECT * FROM amo_identity WHERE account_id=?", (account_id,))
            if row is None:
                raise KeyError("identity not found: %s" % account_id)
            if request_id:
                existing = self.db.one(
                    "SELECT * FROM amo_identity_events WHERE request_id=?", (str(request_id),)
                )
                if existing:
                    return existing
            now = utc_now()
            cur = self.db.conn.execute(
                "INSERT INTO amo_identity_events(account_id,event_type,old_value,new_value,reason,"
                "source,status,request_id,notified,created_at,updated_at,created_ts)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (account_id, event_type, str(row.get("current_nickname") or ""), new_nickname,
                 str(reason or ""), str(source or ""), STATUS_PENDING,
                 (str(request_id) if request_id else None), 0, now, now, time.time()),
            )
            return self.db.one("SELECT * FROM amo_identity_events WHERE id=?", (cur.lastrowid,))

    def finish_change(self, event_id, *, status, actual_nickname=None, reason="") -> IdentityChange:
        event_id = int(event_id)
        with self.db.lock, self.db.conn:
            event = self.db.one("SELECT * FROM amo_identity_events WHERE id=?", (event_id,))
            if event is None:
                raise KeyError("event not found: %s" % event_id)
            account_id = str(event.get("account_id") or "")
            identity = self.db.one("SELECT * FROM amo_identity WHERE account_id=?", (account_id,))
            if identity is None:
                raise KeyError("identity not found: %s" % account_id)
            now = utc_now()
            if event.get("status") == STATUS_DONE:
                return IdentityChange(
                    changed=False, old_nickname=str(event.get("old_value") or ""),
                    new_nickname=str(event.get("new_value") or ""),
                    identity_version=int(identity.get("identity_version") or 1),
                    event_id=event_id, status=STATUS_DONE, reason="already_done",
                    account_id=account_id,
                )
            old_nickname = str(identity.get("current_nickname") or "")
            if status == STATUS_DONE:
                new_nickname = str(actual_nickname or event.get("new_value") or "").strip()
                changed = bool(new_nickname and new_nickname != old_nickname)
                version = int(identity.get("identity_version") or 1)
                if changed:
                    version += 1
                    self.db.conn.execute(
                        "UPDATE amo_identity SET current_nickname=?, identity_version=?, updated_at=?"
                        " WHERE account_id=?",
                        (new_nickname, version, now, account_id),
                    )
                    self._apply_alias_switch(account_id, old_nickname, new_nickname, now)
                self.db.conn.execute(
                    "UPDATE amo_identity_events SET status=?, old_value=?, new_value=?, reason=?,"
                    " updated_at=? WHERE id=?",
                    (STATUS_DONE, old_nickname, new_nickname,
                     str(reason or event.get("reason") or ""), now, event_id),
                )
                return IdentityChange(
                    changed=changed, old_nickname=old_nickname, new_nickname=new_nickname,
                    identity_version=version, event_id=event_id, status=STATUS_DONE,
                    reason=str(reason or ""), account_id=account_id,
                )
            self.db.conn.execute(
                "UPDATE amo_identity_events SET status=?, reason=?, updated_at=? WHERE id=?",
                (status, str(reason or event.get("reason") or ""), now, event_id),
            )
            return IdentityChange(
                changed=False, old_nickname=old_nickname,
                new_nickname=str(event.get("new_value") or ""),
                identity_version=int(identity.get("identity_version") or 1),
                event_id=event_id, status=status, reason=str(reason or ""),
                account_id=account_id,
            )

    def apply_external_change(self, account_id, new_nickname, *, source="qq_profile",
                              reason="检测到 QQ 昵称变化") -> IdentityChange:
        event = self.begin_change(account_id, new_nickname, source=source, reason=reason,
                                  event_type=EVENT_EXTERNAL_CHANGE)
        return self.finish_change(int(event["id"]), status=STATUS_DONE,
                                  actual_nickname=new_nickname, reason=reason)

    def get_event(self, event_id) -> Optional[dict[str, Any]]:
        return self.db.one("SELECT * FROM amo_identity_events WHERE id=?", (int(event_id),))

    def find_event_by_request(self, request_id) -> Optional[dict[str, Any]]:
        if not request_id:
            return None
        return self.db.one("SELECT * FROM amo_identity_events WHERE request_id=?", (str(request_id),))

    def events(self, account_id, *, limit=20, event_types=None, status=None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM amo_identity_events WHERE account_id=?"
        params: list[Any] = [str(account_id or "")]
        if event_types:
            sql += " AND event_type IN (%s)" % ",".join("?" for _ in event_types)
            params.extend(list(event_types))
        if status:
            sql += " AND status=?"
            params.append(str(status))
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(int(limit))
        return self.db.query(sql, tuple(params))

    def pending_events(self, account_id, *, limit=5) -> list[dict[str, Any]]:
        return self.db.query(
            "SELECT * FROM amo_identity_events WHERE account_id=? AND status=? ORDER BY id ASC LIMIT ?",
            (str(account_id or ""), STATUS_PENDING, int(limit)),
        )

    def undisclosed_events(self, account_id, *, limit=3) -> list[dict[str, Any]]:
        """还没告诉过她的身份变化（成功事件，notified=0）。"""
        return self.db.query(
            "SELECT * FROM amo_identity_events WHERE account_id=? AND status=? AND notified=0"
            " AND event_type IN (?,?) ORDER BY id ASC LIMIT ?",
            (str(account_id or ""), STATUS_DONE, EVENT_NICKNAME_CHANGED, EVENT_EXTERNAL_CHANGE,
             int(limit)),
        )

    def mark_notified(self, event_id) -> None:
        with self.db.lock, self.db.conn:
            self.db.conn.execute("UPDATE amo_identity_events SET notified=1, updated_at=? WHERE id=?",
                                 (utc_now(), int(event_id)))

    def mark_all_notified(self, account_id) -> int:
        with self.db.lock, self.db.conn:
            cur = self.db.conn.execute(
                "UPDATE amo_identity_events SET notified=1, updated_at=?"
                " WHERE account_id=? AND notified=0 AND status=?",
                (utc_now(), str(account_id or ""), STATUS_DONE),
            )
            return cur.rowcount

    # ---------- 面板/调试用 ----------
    def snapshot(self, account_id) -> dict[str, Any]:
        identity = self.get(account_id)
        if identity is None:
            return {}
        data = identity.to_dict()
        data["aliases"] = [item.to_dict() for item in self.aliases(account_id)]
        data["events"] = self.events(account_id, limit=10)
        return data
