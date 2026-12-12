# -*- coding: utf-8 -*-
"""统一 Knowledge API：所有模块只准走这里，不许自己连库。

P2 的边界：

- **有**：add / get / search / update / revise / verify / relate / history /
  archive / restore / stats / sources / relations，写路径带作用域与保护判定，
  每次修改落版本行，写成功落学习事件。
- **没有**：学习提取、去重算法、冲突裁决、检索注入——分别是 P3 / P4。
  这里也**不接**任何现有链路（ticker / auto_learn / mem 都没动）。

一次写入的原子性：entries + versions + events (+sources) 在**同一个事务**里，
中途失败整体回滚，不会留下「有版本没正文」这种半条知识。
"""

from __future__ import annotations

import dataclasses
import re
import json
import sqlite3

from . import enums
from .database import now_ms
from .enums import (
    KnowledgeAuthority,
    KnowledgeCategory,
    KnowledgeDBState,
    KnowledgeOperation,
    KnowledgeScope,
    KnowledgeSourceType,
    KnowledgeStatus,
    LearningEventType,
    VerificationLevel,
    coerce,
)
from .errors import KnowledgeUnavailable, NotFound, ValidationError
from .models import KnowledgeEntry, hash_content, new_id, new_source_row
from .protection_guard import ProtectionGuard
from .repository import KnowledgeRepository
from .scope_guard import ScopeGuard

__all__ = ["KnowledgeService"]

#: update() 允许修改的字段。作用域/来源不在其中：迁移作用域要走专门的审计流程，
#: 换来源要走 revise(..., source=...)，不能顺手改。
UPDATABLE_FIELDS = (
    "title", "summary", "content", "topic", "category", "status", "confidence",
    "verification_level", "metadata", "expires_at", "protection",
)

#: search() 认识的筛选键（不认识的直接报错，避免「筛了但没生效」）
SEARCH_FILTERS = (
    "categories", "statuses", "scope_type", "scope_id", "source_type",
    "protection", "authority", "topic", "min_confidence", "updated_after",
    "updated_before", "learned_after", "include_expired", "ids",
)


class KnowledgeService:
    def __init__(self, manager, caller: str = "terminal", logger=None):
        state = getattr(manager, "state", None)
        if state not in (KnowledgeDBState.READY, KnowledgeDBState.DEGRADED):
            raise KnowledgeUnavailable(
                "知识库未就绪（state=%s）：%s"
                % (getattr(state, "value", state), "; ".join(getattr(manager, "errors", []) or []))
            )
        self.manager = manager
        self.db = manager.db
        self.repo = KnowledgeRepository(self.db)
        self.scope = ScopeGuard()
        self.protection = ProtectionGuard()
        self.caller = str(caller or "terminal").strip().lower() or "terminal"
        self.logger = logger or getattr(manager, "logger", None)
        self.clock = getattr(manager, "clock", None) or now_ms

    # ── 写：新增 ──────────────────────────────────────────────────
    def add(self, entry, *, source=None, dedupe: bool = True, caller: str | None = None,
            allow_protected: bool = False, now: int | None = None) -> dict:
        """新增一条知识；完全重复时只挂来源，不产生第二条。"""
        name = self._caller(caller)
        stamp = self._now(now)
        model = entry if isinstance(entry, KnowledgeEntry) else self._entry_from(entry)
        # 主键、版本号、内容哈希由写入层生成：调用方（尤其是模型）给的一律不认。
        model = dataclasses.replace(
            model,
            id=new_id(stamp),
            version=1,
            content_hash=hash_content(model.content),
            created_at=stamp,
            updated_at=stamp,
            learned_at=stamp,
        )
        self.scope.check_write(name, model.scope_type, model.scope_id)
        self.protection.check_create(model.protection, model.authority,
                                     allow_protected=allow_protected)
        source_row = self._source_row(source, stamp)

        with self.db.transaction() as conn:
            existing = {}
            if dedupe and model.content_hash:
                existing = self.repo.find_by_hash(model.content_hash, model.scope_type,
                                                  model.scope_id)
            if existing:
                return self._attach_duplicate(existing, model, source_row, name, stamp, conn)

            if source_row is not None:
                self.repo.insert_source(source_row, conn=conn)   # 先插来源（knowledge_id 暂空）
                model.source_id = source_row["id"]
            row = model.as_row()
            self.repo.insert_entry(row, conn=conn)
            if source_row is not None:
                self._link_source(source_row["id"], model.id, conn)
            self.repo.insert_version({
                "id": new_id(stamp),
                "knowledge_id": model.id,
                "version": model.version,
                "old_content": "",
                "new_content": model.content,
                "operation": KnowledgeOperation.CREATE.value,
                "reason": "",
                "source_id": model.source_id,
                "changed_at": stamp,
                "metadata": json.dumps({"caller": name}, ensure_ascii=False),
            }, conn=conn)
            self.repo.insert_event({
                "id": new_id(stamp),
                "event_type": LearningEventType.WRITE.value,
                "source_type": model.source_type,
                "source_id": model.source_id,
                "knowledge_id": model.id,
                "result": "added",
                "reason": "",
                "created_at": stamp,
                "duration_ms": 0,
                "metadata": json.dumps({"caller": name}, ensure_ascii=False),
            }, conn=conn)

        return {
            "status": "added",
            "id": model.id,
            "version": model.version,
            "source_id": model.source_id,
            "verification_level": model.verification_level,
        }

    def _attach_duplicate(self, existing: dict, model: KnowledgeEntry, source_row,
                          caller: str, stamp: int, conn) -> dict:
        """完全重复：只增加来源；两个独立来源一致时把验证等级提到 multi_source。"""
        # 先算验证等级，再插入来源：插入之后 sources_of() 会包含这条新来源，
        # 判定「是不是独立来源」就永远为假了（P2 第一版踩过这个坑）。
        level = str(existing.get("verification_level") or VerificationLevel.NONE.value)
        bumped = self._bump_verification(existing, level, source_row)

        attached = ""
        if source_row is not None:
            source_row["knowledge_id"] = existing["id"]
            self.repo.insert_source(source_row, conn=conn)
            attached = source_row["id"]
        if bumped:
            version = int(existing["version"]) + 1
            self.repo.update_entry(existing["id"], {
                "verification_level": bumped,
                "version": version,
                "updated_at": stamp,
            }, conn=conn)
            self.repo.insert_version({
                "id": new_id(stamp),
                "knowledge_id": existing["id"],
                "version": version,
                "old_content": existing["content"],
                "new_content": existing["content"],
                "operation": KnowledgeOperation.UPDATE.value,
                "reason": "多来源一致，验证等级提升",
                "source_id": attached or existing.get("source_id"),
                "changed_at": stamp,
                "metadata": json.dumps({"from": level, "to": bumped}, ensure_ascii=False),
            }, conn=conn)

        self.repo.insert_event({
            "id": new_id(stamp),
            "event_type": LearningEventType.DEDUPE.value,
            "source_type": model.source_type,
            "source_id": attached,
            "knowledge_id": existing["id"],
            "result": "duplicate",
            "reason": "内容哈希与作用域完全一致，仅挂来源",
            "created_at": stamp,
            "duration_ms": 0,
            "metadata": json.dumps({"caller": caller}, ensure_ascii=False),
        }, conn=conn)

        return {
            "status": "duplicate",
            "id": existing["id"],
            "version": int(existing["version"]) + (1 if bumped else 0),
            "source_id": attached or existing.get("source_id") or "",
            "verification_level": bumped or level,
        }

    def _bump_verification(self, existing: dict, level: str, source_row) -> str:
        if source_row is None:
            return ""
        if level not in (VerificationLevel.NONE.value, VerificationLevel.SINGLE_SOURCE.value):
            return ""
        known = {(item.get("source_type"), item.get("origin_id"))
                 for item in self.repo.sources_of(existing["id"])}
        incoming = (source_row.get("source_type"), source_row.get("origin_id"))
        if incoming in known:
            return ""
        return VerificationLevel.MULTI_SOURCE.value

    # ── 写：修改 ──────────────────────────────────────────────────
    def update(self, knowledge_id: str, changes: dict, *, reason: str = "", source=None,
               caller: str | None = None, allow_protected: bool = False,
               now: int | None = None) -> dict:
        name = self._caller(caller)
        stamp = self._now(now)
        if not isinstance(changes, dict) or not changes:
            raise ValidationError("update 需要一个非空的 changes")
        unknown = set(changes) - set(UPDATABLE_FIELDS)
        if unknown:
            raise ValidationError("不允许修改的字段：%s" % ", ".join(sorted(unknown)))
        row = self._must_get(knowledge_id)
        self.protection.check_mutation(row, operation="update", allow_protected=allow_protected)
        self.scope.check_write(name, row["scope_type"], row["scope_id"])

        fields = self._normalize_changes(row, changes, stamp)
        if not fields:
            return {"status": "unchanged", "id": row["id"], "version": int(row["version"])}

        operation = (KnowledgeOperation.REVISE if "content" in fields
                     else KnowledgeOperation.UPDATE)
        return self._commit_change(row, fields, operation=operation, reason=reason,
                                   source=source, caller=name, now=stamp, code="updated")

    def revise(self, knowledge_id: str, new_content: str, *, reason: str = "", source=None,
               caller: str | None = None, allow_protected: bool = False,
               now: int | None = None) -> dict:
        text = str(new_content or "").strip()
        if not text:
            raise ValidationError("修订内容不能为空")
        return self.update(knowledge_id, {"content": text}, reason=reason, source=source,
                           caller=caller, allow_protected=allow_protected, now=now)

    def verify(self, knowledge_id: str, *, level=None, evidence: str = "",
               caller: str | None = None, allow_protected: bool = False,
               now: int | None = None) -> dict:
        name = self._caller(caller)
        stamp = self._now(now)
        row = self._must_get(knowledge_id)
        self.protection.check_mutation(row, operation="verify", allow_protected=allow_protected)
        self.scope.check_write(name, row["scope_type"], row["scope_id"])

        target = coerce(VerificationLevel, level or row["verification_level"],
                        "verification_level")
        fields = {
            "verification_level": target.value,
            "verified_at": stamp,
            "updated_at": stamp,
            "version": int(row["version"]) + 1,
        }
        if row["status"] in (KnowledgeStatus.CANDIDATE.value, KnowledgeStatus.UNVERIFIED.value):
            fields["status"] = KnowledgeStatus.ACTIVE.value
        return self._commit_change(row, fields, operation=KnowledgeOperation.VERIFY,
                                   reason=str(evidence or "")[:500], source=None,
                                   caller=name, now=stamp, code="verified")

    def archive(self, knowledge_id: str, *, reason: str = "", caller: str | None = None,
                allow_protected: bool = False, now: int | None = None) -> dict:
        return self._set_status(knowledge_id, KnowledgeStatus.ARCHIVED,
                                KnowledgeOperation.ARCHIVE, reason=reason, caller=caller,
                                allow_protected=allow_protected, now=now, code="archived")

    def restore(self, knowledge_id: str, *, reason: str = "", caller: str | None = None,
                allow_protected: bool = False, now: int | None = None) -> dict:
        return self._set_status(knowledge_id, KnowledgeStatus.ACTIVE,
                                KnowledgeOperation.RESTORE, reason=reason, caller=caller,
                                allow_protected=allow_protected, now=now, code="restored")

    def _set_status(self, knowledge_id: str, status, operation, *, reason: str,
                    caller, allow_protected: bool, now, code: str) -> dict:
        name = self._caller(caller)
        stamp = self._now(now)
        row = self._must_get(knowledge_id)
        self.protection.check_mutation(row, operation=operation.value,
                                       allow_protected=allow_protected)
        self.scope.check_write(name, row["scope_type"], row["scope_id"])
        if row["status"] == status.value:
            return {"status": "unchanged", "id": row["id"], "version": int(row["version"])}
        fields = {"status": status.value, "updated_at": stamp,
                  "version": int(row["version"]) + 1}
        return self._commit_change(row, fields, operation=operation, reason=reason,
                                   source=None, caller=name, now=stamp, code=code)

    def relate(self, source_id: str, target_id: str, relation_type, *,
               confidence: float = 0.5, caller: str | None = None,
               now: int | None = None) -> dict:
        name = self._caller(caller)
        stamp = self._now(now)
        kind = coerce(enums.KnowledgeRelationType, relation_type, "relation_type")
        if str(source_id) == str(target_id):
            raise ValidationError("知识不能和自己建立关联")
        self._must_get(source_id)
        self._must_get(target_id)
        row = {
            "id": new_id(stamp),
            "source_knowledge_id": str(source_id),
            "target_knowledge_id": str(target_id),
            "relation_type": kind.value,
            "confidence": max(0.0, min(1.0, float(confidence))),
            "created_at": stamp,
        }
        self.repo.insert_relation(row)
        stored = self.repo.get_relation(str(source_id), str(target_id), kind.value)
        return {
            "status": "created" if stored.get("id") == row["id"] else "exists",
            "relation": stored or row,
            "caller": name,
        }

    # ── 写：来源与冲突（P3 用） ───────────────────────────────────
    def attach_source(self, knowledge_id: str, source, *, caller: str | None = None,
                      reason: str = "", now: int | None = None) -> dict:
        """给已有知识再挂一个来源（近似重复时用）。

        只加证据、不改正文，所以不触发保护级别拦截。
        """
        name = self._caller(caller)
        stamp = self._now(now)
        row = self._must_get(knowledge_id)
        source_row = self._source_row(source, stamp)
        if source_row is None:
            raise ValidationError("attach_source 需要 source")
        with self.db.transaction() as conn:
            level = str(row.get("verification_level") or VerificationLevel.NONE.value)
            bumped = self._bump_verification(row, level, source_row)
            source_row["knowledge_id"] = row["id"]
            self.repo.insert_source(source_row, conn=conn)
            version = int(row["version"])
            if bumped:
                version += 1
                self.repo.update_entry(row["id"], {
                    "verification_level": bumped,
                    "version": version,
                    "updated_at": stamp,
                }, conn=conn)
                self.repo.insert_version({
                    "id": new_id(stamp),
                    "knowledge_id": row["id"],
                    "version": version,
                    "old_content": row["content"],
                    "new_content": row["content"],
                    "operation": KnowledgeOperation.UPDATE.value,
                    "reason": str(reason or "补充来源")[:500],
                    "source_id": source_row["id"],
                    "changed_at": stamp,
                    "metadata": json.dumps({"from": level, "to": bumped}, ensure_ascii=False),
                }, conn=conn)
            self.repo.insert_event({
                "id": new_id(stamp),
                "event_type": LearningEventType.DEDUPE.value,
                "source_type": source_row.get("source_type"),
                "source_id": source_row["id"],
                "knowledge_id": row["id"],
                "result": "attached",
                "reason": str(reason or "近似重复，只补来源")[:500],
                "created_at": stamp,
                "duration_ms": 0,
                "metadata": json.dumps({"caller": name}, ensure_ascii=False),
            }, conn=conn)
        return {"status": "attached", "id": row["id"], "version": version,
                "source_id": source_row["id"],
                "verification_level": bumped or level}

    def report_conflict(self, knowledge_id: str, other_knowledge_id: str = "", *,
                        conflict_type="value_conflict", detail: str = "",
                        caller: str | None = None, now: int | None = None) -> dict:
        """把一条知识标成 conflicted 并留档；**不碰**与之冲突的另一条。"""
        name = self._caller(caller)
        stamp = self._now(now)
        row = self._must_get(knowledge_id)
        kind = coerce(enums.KnowledgeConflictType, conflict_type, "conflict_type")
        other = (self.repo.get_entry(str(other_knowledge_id))
                 if str(other_knowledge_id or "").strip() else {})
        conflict_id = new_id(stamp)
        version = int(row["version"])
        fields = {}
        if row["status"] != KnowledgeStatus.CONFLICTED.value:
            version += 1
            fields = {
                "status": KnowledgeStatus.CONFLICTED.value,
                "version": version,
                "updated_at": stamp,
            }
        with self.db.transaction() as conn:
            self.repo.insert_conflict({
                "id": conflict_id,
                "knowledge_id": row["id"],
                "other_knowledge_id": other.get("id"),
                "conflict_type": kind.value,
                "detail": str(detail or "")[:1000],
                "status": "open",
                "resolution": "",
                "resolved_knowledge_id": None,
                "created_at": stamp,
                "resolved_at": None,
                "metadata": json.dumps({"caller": name}, ensure_ascii=False),
            }, conn=conn)
            if other:
                self.repo.insert_relation({
                    "id": new_id(stamp),
                    "source_knowledge_id": row["id"],
                    "target_knowledge_id": other["id"],
                    "relation_type": enums.KnowledgeRelationType.CONTRADICTS.value,
                    "confidence": 0.5,
                    "created_at": stamp,
                }, conn=conn)
            if fields:
                self.repo.update_entry(row["id"], fields, conn=conn)
                self.repo.insert_version({
                    "id": new_id(stamp),
                    "knowledge_id": row["id"],
                    "version": version,
                    "old_content": row["content"],
                    "new_content": row["content"],
                    "operation": KnowledgeOperation.UPDATE.value,
                    "reason": str(detail or "检测到冲突")[:500],
                    "source_id": row.get("source_id"),
                    "changed_at": stamp,
                    "metadata": json.dumps({"status": "conflicted"}, ensure_ascii=False),
                }, conn=conn)
            self.repo.insert_event({
                "id": new_id(stamp),
                "event_type": LearningEventType.CONFLICT.value,
                "source_type": row.get("source_type"),
                "source_id": row.get("source_id"),
                "knowledge_id": row["id"],
                "result": "conflict",
                "reason": str(detail or "")[:500],
                "created_at": stamp,
                "duration_ms": 0,
                "metadata": json.dumps({"conflict_id": conflict_id}, ensure_ascii=False),
            }, conn=conn)
        return {"status": "conflict", "id": row["id"], "version": version,
                "conflict_id": conflict_id, "other": other.get("id", "")}

    def record_event(self, event_type, *, knowledge_id: str = "", source_type: str = "",
                     source_id: str = "", result: str = "", reason: str = "",
                     metadata=None, caller: str | None = None, now: int | None = None) -> str:
        """写一条学习事件（引擎的 skip/fail 用）。"""
        stamp = self._now(now)
        kind = coerce(LearningEventType, event_type, "event_type")
        event_id = new_id(stamp)
        source_kind = (coerce(KnowledgeSourceType, source_type, "source_type").value
                       if str(source_type or "").strip() else None)
        self.repo.insert_event({
            "id": event_id,
            "event_type": kind.value,
            "source_type": source_kind,
            "source_id": str(source_id or "") or None,
            "knowledge_id": str(knowledge_id or "") or None,
            "result": str(result or "")[:64],
            "reason": str(reason or "")[:500],
            "created_at": stamp,
            "duration_ms": 0,
            "metadata": json.dumps(dict(metadata or {}, caller=self._caller(caller)),
                                   ensure_ascii=False),
        })
        return event_id


    # ── 读 ────────────────────────────────────────────────────────
    def get(self, knowledge_id: str, *, caller: str | None = None, grants=None,
            log: bool = True) -> dict:
        name = self._caller(caller)
        row = self._must_get(knowledge_id, caller=name, grants=grants)
        if log:
            self._log_access(row["id"], enums.KnowledgeAccessAction.READ, name)
        return row

    def search(self, query: str = "", *, caller: str | None = None, grants=None,
               limit: int = 10, offset: int = 0, order: str = "default",
               log: bool = False, **filters) -> dict:
        name = self._caller(caller)
        unknown = set(filters) - set(SEARCH_FILTERS)
        if unknown:
            raise ValidationError("不认识的筛选键：%s" % ", ".join(sorted(unknown)))
        where, params = self._build_where(query, filters, name, grants)
        limit = max(1, min(100, int(limit)))
        offset = max(0, int(offset))
        items = self.repo.search(where, params, limit=limit, offset=offset, order=order)
        total = self.repo.count_entries(where, params)
        if log:
            for item in items[:5]:
                self._log_access(item["id"], enums.KnowledgeAccessAction.SEARCH, name, query)
        return {"items": items, "total": total, "limit": limit, "offset": offset,
                "query": str(query or "")}

    def search_fts(self, query: str, *, caller: str | None = None, grants=None,
                   limit: int = 6, offset: int = 0, log: bool = False, **filters) -> dict:
        """全文检索（FTS5 trigram，短查询自动回落 LIKE）。"""
        from .retriever import Retriever

        return Retriever(self).search(query, caller=caller, grants=grants, limit=limit,
                                      offset=offset, log=log, **filters)

    def retrieve(self, query: str, *, caller: str | None = None, grants=None,
                 limit: int = 3, budget_chars: int = 600, log: bool = True,
                 **filters) -> dict:
        """检索 + 注入包装。

        P4 只提供能力，**不接聊天**：谁要用谁显式拿 ``text`` 并计入自己的预算。
        """
        from .retriever import Retriever

        return Retriever(self).retrieve(query, caller=caller, grants=grants, limit=limit,
                                        budget_chars=budget_chars, log=log, **filters)

    def history(self, knowledge_id: str, *, limit: int = 50, caller: str | None = None,
                grants=None) -> list:
        name = self._caller(caller)
        row = self._must_get(knowledge_id, caller=name, grants=grants)
        return self.repo.versions_of(row["id"], limit=max(1, min(200, int(limit))))

    def sources(self, knowledge_id: str, *, caller: str | None = None, grants=None) -> list:
        row = self._must_get(knowledge_id, caller=self._caller(caller), grants=grants)
        return self.repo.sources_of(row["id"])

    def relations(self, knowledge_id: str, *, caller: str | None = None, grants=None) -> list:
        row = self._must_get(knowledge_id, caller=self._caller(caller), grants=grants)
        return self.repo.relations_of(row["id"])

    def events(self, knowledge_id: str, *, limit: int = 20, caller: str | None = None,
               grants=None) -> list:
        row = self._must_get(knowledge_id, caller=self._caller(caller), grants=grants)
        return self.repo.events_of(row["id"], limit=limit)

    def stats(self) -> dict:
        conflicts_open = 0
        try:
            conflicts_open = int(self.db.scalar(
                "SELECT COUNT(*) FROM knowledge_conflicts WHERE status = 'open'", (), 0) or 0)
        except sqlite3.Error:
            conflicts_open = 0
        return {
            "state": getattr(self.manager.state, "value", str(self.manager.state)),
            "schema_version": getattr(self.manager, "schema_version", 0),
            "db_bytes": self.db.file_size(),
            "total": self.db.count("knowledge_entries"),
            "by_status": self.repo.counts_by("status"),
            "by_category": self.repo.counts_by("category"),
            "by_scope_type": self.repo.counts_by("scope_type"),
            "by_verification": self.repo.counts_by("verification_level"),
            "by_authority": self.repo.counts_by("authority"),
            "sources": self.db.count("knowledge_sources"),
            "versions": self.db.count("knowledge_versions"),
            "relations": self.db.count("knowledge_relations"),
            "events": self.db.count("learning_events"),
            "conflicts_open": conflicts_open,
            "tables": self.repo.table_counts(),
        }

    # ── 内部 ──────────────────────────────────────────────────────
    def _caller(self, caller) -> str:
        text = str(caller or "").strip().lower()
        return text or self.caller

    def _now(self, now) -> int:
        stamp = int(now) if now else int(self.clock())
        if stamp <= 0:
            raise ValidationError("时间戳必须大于 0（UTC 毫秒），不信任外部传入的 0/负数")
        return stamp

    def _entry_from(self, entry) -> KnowledgeEntry:
        if isinstance(entry, KnowledgeEntry):
            return entry
        if not isinstance(entry, dict):
            raise ValidationError("entry 需要 KnowledgeEntry 或 dict")
        data = dict(entry)
        data.pop("id", None)          # id 永远由写入层生成，不信外部
        data.pop("version", None)
        data.pop("content_hash", None)
        return KnowledgeEntry(**data)

    def _source_row(self, source, stamp: int):
        if source is None:
            return None
        if not isinstance(source, dict):
            raise ValidationError("source 需要 dict（new_source_row 的字段）")
        if "source_type" not in source:
            raise ValidationError("source 必须带 source_type")
        if "id" in source and "source_type" in source:
            row = dict(source)
            default_authority = (KnowledgeAuthority.EXTERNAL.value
                                 if row.get("source_type") == "world_reference"
                                 else KnowledgeAuthority.INTERNAL.value)
            row.setdefault("authority", default_authority)
            row.setdefault("observed_at", None)
            row.setdefault("metadata", "{}")
            row.setdefault("collected_at", stamp)
            return row
        return new_source_row(now=stamp, **source)

    def _link_source(self, source_id: str, knowledge_id: str, conn) -> None:
        conn.execute("UPDATE knowledge_sources SET knowledge_id = ? WHERE id = ?",
                     (knowledge_id, source_id))

    def _must_get(self, knowledge_id: str, caller: str | None = None, grants=None,
                  include_deleted: bool = False) -> dict:
        row = self.repo.get_entry(str(knowledge_id or ""), include_deleted=include_deleted)
        if not row:
            raise NotFound("知识不存在：%s" % knowledge_id)
        if not self.scope.visible(row, self._caller(caller), grants):
            # 不可见一律按不存在处理，别用「没权限」泄漏存在性
            raise NotFound("知识不存在：%s" % knowledge_id)
        return row

    def _normalize_changes(self, row: dict, changes: dict, stamp: int) -> dict:
        fields = {}
        for key, value in changes.items():
            if key == "content":
                text = str(value or "").strip()
                if not text:
                    raise ValidationError("内容不能为空")
                if text != row["content"]:
                    fields["content"] = text
                    fields["content_hash"] = hash_content(text)
            elif key == "category":
                fields[key] = coerce(KnowledgeCategory, value, "category").value
            elif key == "status":
                fields[key] = coerce(KnowledgeStatus, value, "status").value
            elif key == "verification_level":
                fields[key] = coerce(VerificationLevel, value, "verification_level").value
            elif key == "protection":
                fields[key] = coerce(enums.KnowledgeProtection, value, "protection").value
            elif key == "confidence":
                fields[key] = max(0.0, min(1.0, float(value)))
            elif key == "expires_at":
                fields[key] = int(value) if value else None
            elif key == "metadata":
                fields[key] = json.dumps(value, ensure_ascii=False) \
                    if isinstance(value, (dict, list)) else str(value or "{}")
            else:
                text = str(value or "").strip()
                if text != str(row.get(key) or ""):
                    fields[key] = text
        if fields:
            fields["updated_at"] = int(stamp)
        return fields

    def _commit_change(self, row: dict, fields: dict, *, operation, reason: str, source,
                       caller: str, now: int, code: str) -> dict:
        stamp = int(fields.get("updated_at") or now)
        version = int(fields.get("version") or (int(row["version"]) + 1))
        fields["version"] = version
        fields["updated_at"] = stamp
        source_row = self._source_row(source, stamp)
        source_id = row.get("source_id")
        with self.db.transaction() as conn:
            if source_row is not None:
                source_row["knowledge_id"] = row["id"]
                self.repo.insert_source(source_row, conn=conn)
                source_id = source_row["id"]
                fields["source_id"] = source_id
            self.repo.update_entry(row["id"], fields, conn=conn)
            self.repo.insert_version({
                "id": new_id(stamp),
                "knowledge_id": row["id"],
                "version": version,
                "old_content": row["content"],
                "new_content": fields.get("content", row["content"]),
                "operation": operation.value,
                "reason": str(reason or "")[:500],
                "source_id": source_id,
                "changed_at": stamp,
                "metadata": json.dumps({"caller": caller}, ensure_ascii=False),
            }, conn=conn)
            self.repo.insert_event({
                "id": new_id(stamp),
                "event_type": (LearningEventType.VERIFY.value
                               if operation is KnowledgeOperation.VERIFY
                               else LearningEventType.WRITE.value),
                "source_type": row.get("source_type"),
                "source_id": source_id,
                "knowledge_id": row["id"],
                "result": code,
                "reason": str(reason or "")[:500],
                "created_at": stamp,
                "duration_ms": 0,
                "metadata": json.dumps({"caller": caller, "operation": operation.value},
                                       ensure_ascii=False),
            }, conn=conn)
        return {"status": code, "id": row["id"], "version": version,
                "verification_level": fields.get("verification_level",
                                                 row.get("verification_level")),
                "source_id": source_id or ""}

    def _build_where(self, query: str, filters: dict, caller: str, grants) -> tuple:
        clauses, params = [], []
        text = str(query or "").strip()
        if text:
            # 多个词分别 LIKE 再 AND：整串匹配会让「并发 写入」这种查询永远落空
            for term in [item for item in re.split(r"\s+", text) if item]:
                like = "%" + term.replace("\\", "\\\\").replace("%", "\\%") \
                    .replace("_", "\\_") + "%"
                clauses.append("(title LIKE ? ESCAPE '\\' OR summary LIKE ? ESCAPE '\\' "
                               "OR content LIKE ? ESCAPE '\\' OR topic LIKE ? ESCAPE '\\')")
                params.extend([like, like, like, like])

        scope_sql, scope_params = self.scope.visible_sql(caller, grants)
        if scope_sql:
            clauses.append(scope_sql)
            params.extend(scope_params)

        statuses = filters.get("statuses")
        if statuses:
            values = [coerce(KnowledgeStatus, item, "status").value for item in statuses]
            clauses.append("status IN (%s)" % ", ".join("?" for _ in values))
            params.extend(values)
        else:
            clauses.append("status NOT IN ('deleted', 'archived')")

        categories = filters.get("categories")
        if categories:
            values = [coerce(KnowledgeCategory, item, "category").value for item in categories]
            clauses.append("category IN (%s)" % ", ".join("?" for _ in values))
            params.extend(values)

        for key in ("scope_type", "scope_id", "source_type", "protection", "authority", "topic"):
            value = filters.get(key)
            if value is None or value == "":
                continue
            if key == "scope_type":
                value = coerce(KnowledgeScope, value, "scope_type").value
            elif key == "source_type":
                value = coerce(KnowledgeSourceType, value, "source_type").value
            elif key == "protection":
                value = coerce(enums.KnowledgeProtection, value, "protection").value
            elif key == "authority":
                value = coerce(KnowledgeAuthority, value, "authority").value
            clauses.append("%s = ?" % key)
            params.append(str(value))

        if filters.get("min_confidence") is not None:
            clauses.append("confidence >= ?")
            params.append(max(0.0, min(1.0, float(filters["min_confidence"]))))

        for key in ("updated_after", "updated_before", "learned_after"):
            if filters.get(key) is not None:
                clause_key = key.replace("_after", "").replace("_before", "")
                op = ">=" if key.endswith("_after") else "<="
                clauses.append("%s %s ?" % (clause_key, op))
                params.append(int(filters[key]))

        ids = filters.get("ids")
        if ids:
            values = [str(item) for item in ids]
            clauses.append("id IN (%s)" % ", ".join("?" for _ in values))
            params.extend(values)

        if not filters.get("include_expired"):
            clauses.append("(expires_at IS NULL OR expires_at > ?)")
            params.append(int(self.clock()))

        return " AND ".join(clauses), params

    def _log_access(self, knowledge_id: str, action, caller: str, query: str = "") -> None:
        """访问日志是旁路：写失败绝不能影响读结果。"""
        try:
            stamp = int(self.clock())
            self.repo.insert_access({
                "knowledge_id": knowledge_id,
                "action": action.value,
                "caller": caller,
                "query": str(query or "")[:200],
                "created_at": stamp,
                "metadata": "{}",
            })
            self.db.execute(
                "UPDATE knowledge_entries SET last_accessed_at = ? WHERE id = ?",
                (stamp, knowledge_id))
        except Exception as exc:  # pragma: no cover - 只可能在磁盘故障时触发
            if self.logger is not None:
                try:
                    self.logger.debug("[akc] 写访问日志失败：%s" % exc)
                except Exception:
                    pass
