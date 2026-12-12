# -*- coding: utf-8 -*-
"""学习引擎：一条候选材料 → 一个明确决定（入库 / 只挂来源 / 冲突 / 跳过 / 失败）。

七步对应需求第六节，但**没有一步是"每轮重新读一遍聊天"**：

    normalize          → 清洗（零宽、空白、引号）
    reject_reason      → 规则筛（人物事实、问题、太短、世界观原文…）
    classify           → 规则分类（技术/科学/历史/…、主题、置信度）
    candidates         → 同作用域相近知识（最多 5 条）
    conflict_resolver  → 数字/版本不同、否定相反 → 冲突留档
    deduplicator       → 近似重复只挂来源；同主题 → 新增 + similar_to
    service.add        → 事务写入（版本、事件、来源一起）

三条硬约束（用户第 2 节）：

1. **不循环写入**：本引擎只喂「外部材料」；``world_reference`` 直接拒（只引用不复制），
   检索结果永远不会回到这里——``service.search`` 的输出没有任何路径调用 consider。
2. **人物事实先拦**：在 ``classify`` 之前就按规则拒掉（不是靠分类结果事后过滤）。
3. **失败不影响聊天**：``consider_safe`` 吞掉异常并写 fail 事件；重试交给 scheduler。
"""

from __future__ import annotations

import json

from . import classifier, conflict_resolver, deduplicator, extractor
from .enums import KnowledgeStatus, VerificationLevel
from .models import KnowledgeEntry, hash_content

__all__ = ["LearningEngine"]

#: 检索候选时看的状态（归档/删除的不参与判重）
CANDIDATE_STATUSES = (
    KnowledgeStatus.ACTIVE.value,
    KnowledgeStatus.UNVERIFIED.value,
    KnowledgeStatus.CANDIDATE.value,
    KnowledgeStatus.CONFLICTED.value,
)


class LearningEngine:
    def __init__(self, service, *, logger=None, clock=None, min_chars: int = 8,
                 max_chars: int = extractor.MAX_CHARS, candidate_limit: int = 5):
        self.service = service
        self.logger = logger
        self.clock = clock or getattr(service, "clock", None)
        self.min_chars = int(min_chars)
        self.max_chars = int(max_chars)
        self.candidate_limit = max(1, int(candidate_limit))

    # ── 对外 ──────────────────────────────────────────────────────
    def consider(self, item, *, source=None, scope_type: str = "private",
                 scope_id: str = "", caller: str | None = None,
                 status: str = KnowledgeStatus.UNVERIFIED.value,
                 category: str = "", screener: str = "") -> dict:
        data = item if isinstance(item, dict) else {"content": item}
        text = extractor.normalize(data.get("content"))
        source = source if source is not None else data.get("source")
        source_type = str(data.get("source_type")
                          or (source or {}).get("source_type")
                          or "private_chat")
        scope_type = str(data.get("scope_type") or scope_type or "private")
        scope_id = str(data.get("scope_id") or scope_id or "")

        # screener 只影响「规则筛用哪套闸门」，落库的 source_type 仍是真实来源
        reason = classifier.reject_reason(text, screener or source_type, self.min_chars)
        if reason:
            return self._skip(reason, text, source_type, caller)

        info = classifier.classify(text)
        if category:
            info["category"] = category
        candidates = self._candidates(text, info["topic"], scope_type, scope_id, caller)

        # 一模一样的内容交给 service 的哈希去重（不重复建条目，只挂来源）
        exact = next((row for row in candidates
                      if row.get("content_hash") == hash_content(text)), None)

        conflict = conflict_resolver.detect(text, candidates)
        entry = KnowledgeEntry(
            text,
            category=info["category"],
            topic=info["topic"],
            title=info["title"],
            summary=info["summary"],
            source_type=source_type,
            status=status,
            confidence=info["confidence"],
            verification_level=(VerificationLevel.SINGLE_SOURCE.value if source
                                else VerificationLevel.NONE.value),
            scope_type=scope_type,
            scope_id=scope_id,
        )

        if exact:
            added = self.service.add(entry, source=source, caller=caller)
            return {"status": added.get("status", "duplicate"), "id": added.get("id", ""),
                    "category": info["category"], "reason": "内容完全相同"}

        if conflict:
            added = self.service.add(entry, source=source, caller=caller)
            if added.get("status") == "duplicate":
                return {"status": "duplicate", "id": added["id"],
                        "category": info["category"], "reason": "内容完全相同"}
            reported = self.service.report_conflict(
                added["id"], conflict["other"]["id"],
                conflict_type=conflict["kind"], detail=conflict["detail"],
                caller=caller)
            return {"status": "conflict", "id": added["id"],
                    "conflict_id": reported["conflict_id"],
                    "other": conflict["other"]["id"],
                    "category": info["category"], "reason": conflict["detail"]}

        decision = deduplicator.decide(candidates, text)
        if decision["verdict"] == "supplement" and decision["match"]:
            attached = self.service.attach_source(
                decision["match"]["id"], source, caller=caller, reason="近似重复，只补来源")
            return {"status": "attached", "id": attached["id"],
                    "score": decision["score"], "category": info["category"],
                    "verification_level": attached["verification_level"],
                    "reason": "近似重复"}

        added = self.service.add(entry, source=source, caller=caller)
        if decision["verdict"] == "similar" and decision["match"]:
            self.service.relate(added["id"], decision["match"]["id"], "similar_to",
                                confidence=decision["score"], caller=caller)
            return {"status": "similar", "id": added["id"],
                    "related": decision["match"]["id"], "score": decision["score"],
                    "category": info["category"]}
        return {"status": added.get("status", "added"), "id": added.get("id", ""),
                "category": info["category"], "topic": info["topic"]}

    def consider_safe(self, item, **kwargs) -> dict:
        """不抛异常的版本：失败写事件，返回 status=failed（交给 scheduler 重试）。"""
        try:
            return self.consider(item, **kwargs)
        except Exception as exc:
            self._fail(item, exc, kwargs.get("caller"))
            return {"status": "failed", "reason": "%s: %s" % (type(exc).__name__, exc)}

    def consider_batch(self, items, *, source=None, scope_type: str = "private",
                       scope_id: str = "", caller: str | None = None,
                       status: str = KnowledgeStatus.UNVERIFIED.value) -> dict:
        summary = {"total": 0, "added": 0, "duplicate": 0, "attached": 0,
                   "similar": 0, "conflict": 0, "skipped": 0, "failed": 0,
                   "items": []}
        for item in items or ():
            summary["total"] += 1
            result = self.consider_safe(item, source=source, scope_type=scope_type,
                                        scope_id=scope_id, caller=caller, status=status)
            key = result.get("status", "failed")
            if key in ("attached",):
                summary["attached"] += 1
            elif key in summary:
                summary[key] += 1
            else:
                summary["failed"] += 1
            summary["items"].append(result)
        return summary

    # ── 内部 ──────────────────────────────────────────────────────
    def _candidates(self, text: str, topic: str, scope_type: str, scope_id: str,
                    caller) -> list:
        query = str(topic or "").strip() or text[:12]
        if not query:
            return []
        try:
            found = self.service.search(
                query, caller=caller, limit=self.candidate_limit,
                statuses=list(CANDIDATE_STATUSES),
                scope_type=scope_type, scope_id=scope_id)
        except Exception:
            return []
        return list(found.get("items") or [])

    def _skip(self, reason: str, text: str, source_type: str, caller) -> dict:
        try:
            self.service.record_event(
                "skip", result=reason, reason=text[:200], source_type=source_type,
                caller=caller, metadata={"reason_code": reason})
        except Exception:
            pass
        return {"status": "skipped", "reason": reason}

    def _fail(self, item, exc: Exception, caller) -> None:
        data = item if isinstance(item, dict) else {"content": str(item or "")}
        try:
            self.service.record_event(
                "fail", result=type(exc).__name__, reason=str(exc)[:300],
                source_type=str(data.get("source_type") or "private_chat"),
                caller=caller, metadata={"content": str(data.get("content") or "")[:200]})
        except Exception:
            pass
        if self.logger is not None:
            try:
                self.logger.debug("[akc] 学习失败：%s" % exc)
            except Exception:
                pass

    # ── 便于测试/排查 ─────────────────────────────────────────────
    def explain(self, text: str, source_type: str = "private_chat") -> dict:
        """只做判断不落库：为什么学 / 为什么没学。"""
        body = extractor.normalize(text)
        reason = classifier.reject_reason(body, source_type, self.min_chars)
        info = classifier.classify(body) if not reason else {}
        return {"content": body, "accepted": not reason, "reason": reason or "ok",
                "classification": json.loads(json.dumps(info, ensure_ascii=False)) if info else {}}
