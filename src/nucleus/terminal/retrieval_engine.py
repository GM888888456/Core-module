# -*- coding: utf-8 -*-
"""NEXORA 检索引擎（方案 4.4.6 + 任务④）：并行多路召回 → RRF → 冲突 → 重排 → 证据包。

与 data 平台 ``memory_retrieval.py``（065 主动召回）同一套算法口径，但按
NEXORA 自己的数据模型重写成可注入存储的独立实现（不把平台模块作运行依赖）：

- **并行四路召回**：FTS（全文）、vector（向量）、entity（实体关系）、time
  （时间窗）——任一路失败/降级不影响其他路（error/skipped 记录在案）；
- **RRF 融合**：score(d) = Σ_paths 1/(k + rank)，同 id/同 dedup_key 去重合并
  （多路命中共用一个分数 = 一致性加分）；
- **冲突检测**：conflict_group 同组、同题不同文、共享实体信任对立三类；
- **信任/时效重排**：verification→trust 权重 + 线性时效衰减 + 置信度 +
  查询词覆盖 + 多路一致性，权限硬过滤、REJECTED/SUPERSEDED 硬剔除；
- **证据包 token 截断**：带 source_uri/provenance/epistemic_status，按预算
  截断，放不下丢弃并计数，绝不凭空补齐；
- **证据不足 abstain**：no_evidence / insufficient_trust / insufficient_relevance /
  all_evidence_expired / all_evidence_disputed / permission_denied；
- **retrieval trace**：每次检索写审计轨迹（内存 sink + 可选持久化 hook，
  列契约对齐 054/058 retrieval_traces）。

存储协议 ``RetrievalStore`` 可接 065 五类表（messages/conversation_summaries/
memory_events/entity_relations/memory_embeddings）或任何实现；``InMemoryStore``
供单测与离线。纯逻辑步骤（rrf_fuse/detect_conflicts/rerank/build_evidence_pack/
should_abstain）不依赖数据库，可单测。
"""
from __future__ import annotations

import asyncio
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Protocol, Sequence, Tuple

RRF_K = 60  # 与 memory_retrieval.RRF_K 同一惯例

# verification 状态 → 可信度权重（与 memory_retrieval.TRUST_BY_VERIFICATION 一致）。
TRUST_BY_VERIFICATION: Dict[str, float] = {
    "CONFIRMED_BY_USER": 1.0,
    "CONFIRMED_BY_ADMIN": 0.95,
    "OBSERVED": 0.85,
    "UNCONFIRMED": 0.5,
    "INFERRED": 0.4,
    "PROPOSED": 0.3,
    "DISPUTED": 0.1,
    "REJECTED": 0.0,
    "SUPERSEDED": 0.0,
}

EPISTEMIC_BY_VERIFICATION: Dict[str, str] = {
    "CONFIRMED_BY_USER": "CONFIRMED",
    "CONFIRMED_BY_ADMIN": "CONFIRMED",
    "OBSERVED": "OBSERVED",
    "UNCONFIRMED": "UNVERIFIED",
    "INFERRED": "INFERRED",
    "PROPOSED": "PROPOSED",
    "DISPUTED": "DISPUTED",
    "REJECTED": "INVALID",
    "SUPERSEDED": "INVALID",
}

TRUST_ACCEPTED_STATUSES = frozenset({"CONFIRMED_BY_USER", "CONFIRMED_BY_ADMIN", "OBSERVED"})
INVALID_STATUSES = frozenset({"REJECTED", "SUPERSEDED"})

# rerank 权重（与 memory_retrieval 一致，合计 1.0）。
W_RRF = 0.40
W_TRUST = 0.18
W_FRESHNESS = 0.12
W_CONFIDENCE = 0.08
W_QUERY_COVERAGE = 0.12
W_MULTIPATH = 0.06
FRESHNESS_DECAY_DAYS = 730.0

# abstain 阈值。
MIN_STRICT_SCORE = 0.25
MIN_RELAXED_SCORE = 0.05
MIN_STRICT_COUNT = 1
RELAXED_MIN_RELEVANCE_OVERLAP = 0.2

ABSTAIN_NO_EVIDENCE = "no_evidence"
ABSTAIN_INSUFFICIENT_TRUST = "insufficient_trust"
ABSTAIN_INSUFFICIENT_RELEVANCE = "insufficient_relevance"
ABSTAIN_ALL_EXPIRED = "all_evidence_expired"
ABSTAIN_ALL_DISPUTED = "all_evidence_disputed"
ABSTAIN_PERMISSION_DENIED = "permission_denied"

DEFAULT_EVIDENCE_TOKEN_BUDGET = 2000
_EVIDENCE_RECORD_OVERHEAD_TOKENS = 24

# 四路召回路径名。
PATH_FTS = "fts"
PATH_VECTOR = "vector"
PATH_ENTITY = "entity"
PATH_TIME = "time"
RETRIEVAL_PATHS: Tuple[str, ...] = (PATH_FTS, PATH_VECTOR, PATH_ENTITY, PATH_TIME)


# ---------------------------------------------------------------------------
# 数据模型（NEXORA 自己的检索数据模型；字段与 065 表列对齐）
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class RetrievalHit:
    """一路召回命中的候选（对齐 065 五类表的列语义）。"""

    id: str
    source_kind: str = "RAW_MESSAGE"  # RAW_MESSAGE/MODEL_SUMMARY/MEMORY_EVENT/ENTITY_RELATION
    source_table: str = "messages"
    source_id: str = ""
    title: str = ""
    body: str = ""
    occurred_at: Optional[datetime] = None
    verification: str = "UNCONFIRMED"
    confidence: Optional[float] = None
    valid_from: Optional[datetime] = None
    valid_to: Optional[datetime] = None
    visibility: str = "PRIVATE"
    domain: str = ""
    paths: Tuple[str, ...] = ()
    dedup_key: Optional[str] = None
    conflict_group: Optional[str] = None
    entity_ids: Tuple[str, ...] = ()
    relevance: Optional[float] = None
    score: float = 0.0
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "source_kind": self.source_kind,
            "source_table": self.source_table,
            "source_id": self.source_id,
            "title": self.title,
            "body": self.body,
            "occurred_at": self.occurred_at.isoformat() if self.occurred_at else None,
            "verification": self.verification,
            "confidence": self.confidence,
            "valid_from": self.valid_from.isoformat() if self.valid_from else None,
            "valid_to": self.valid_to.isoformat() if self.valid_to else None,
            "visibility": self.visibility,
            "domain": self.domain,
            "paths": list(self.paths),
            "dedup_key": self.dedup_key,
            "conflict_group": self.conflict_group,
            "entity_ids": list(self.entity_ids),
            "relevance": self.relevance,
            "score": self.score,
        }


@dataclass(frozen=True)
class RetrievalQuery:
    """一次检索请求（会话/用户/任务范围 + 时间窗 + 已知实体）。"""

    text: str
    conversation_id: str = ""
    user_id: str = ""
    task_id: str = ""
    time_from: Optional[datetime] = None
    time_to: Optional[datetime] = None
    limit_per_path: int = 20
    known_entities: Tuple[str, ...] = ()
    allowed_visibility: Tuple[str, ...] = ("PRIVATE", "RELATIONSHIP", "GROUP", "PUBLIC")
    include_proposed: bool = False


@dataclass
class PathResult:
    """单路召回结果；status ∈ ok / skipped / error。"""

    path: str
    status: str
    reason: Optional[str] = None
    hits: List[RetrievalHit] = field(default_factory=list)
    latency_ms: float = 0.0

    def stat(self) -> Dict[str, Any]:
        return {
            "path": self.path,
            "status": self.status,
            "reason": self.reason,
            "count": len(self.hits),
            "latency_ms": round(self.latency_ms, 2),
        }


@dataclass
class FusedHit:
    """RRF 融合后的条目（已按 id/dedup_key 去重）。"""

    hit: RetrievalHit
    rrf_score: float
    ranks: Dict[str, int] = field(default_factory=dict)


@dataclass
class ConflictReport:
    item_ids: List[str]
    reason: str


@dataclass
class RankedHit:
    """重排后的条目（附得分分解）。"""

    hit: RetrievalHit
    score: float
    rrf_score: float = 0.0
    trust: float = 0.0
    freshness: float = 0.0
    confidence_score: float = 0.0
    query_coverage: float = 0.0
    multipath: float = 0.0
    expired: bool = False
    ranks: Dict[str, int] = field(default_factory=dict)


@dataclass
class EvidenceRecord:
    """证据包条目：带来源、认知状态、得分分解、截断标记。"""

    rank: int
    id: str
    source_uri: str
    title: str
    body: str
    source_kind: str
    verification: str
    epistemic_status: str
    confidence: Optional[float]
    occurred_at: Optional[datetime]
    valid_from: Optional[datetime]
    valid_to: Optional[datetime]
    retrieval_paths: List[str]
    scores: Dict[str, float]
    truncated_body: bool = False
    conflict_with: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "rank": self.rank,
            "id": self.id,
            "source_uri": self.source_uri,
            "title": self.title,
            "body": self.body,
            "source_kind": self.source_kind,
            "verification": self.verification,
            "epistemic_status": self.epistemic_status,
            "confidence": self.confidence,
            "occurred_at": self.occurred_at.isoformat() if self.occurred_at else None,
            "valid_from": self.valid_from.isoformat() if self.valid_from else None,
            "valid_to": self.valid_to.isoformat() if self.valid_to else None,
            "retrieval_paths": self.retrieval_paths,
            "scores": self.scores,
            "truncated_body": self.truncated_body,
            "conflict_with": self.conflict_with,
        }


@dataclass
class EvidencePack:
    request_id: str
    items: List[EvidenceRecord] = field(default_factory=list)
    token_budget: int = DEFAULT_EVIDENCE_TOKEN_BUDGET
    tokens_used: int = 0
    truncated_count: int = 0
    dropped_count: int = 0
    conflicts: List[ConflictReport] = field(default_factory=list)
    path_stats: List[Dict[str, Any]] = field(default_factory=list)
    abstain: Optional["AbstainDecision"] = None

    @property
    def count(self) -> int:
        return len(self.items)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "request_id": self.request_id,
            "count": self.count,
            "token_budget": self.token_budget,
            "tokens_used": self.tokens_used,
            "truncated_count": self.truncated_count,
            "dropped_count": self.dropped_count,
            "conflicts": [{"item_ids": c.item_ids, "reason": c.reason} for c in self.conflicts],
            "path_stats": self.path_stats,
            "abstain": self.abstain.to_dict() if self.abstain else None,
            "items": [item.to_dict() for item in self.items],
        }


@dataclass
class AbstainDecision:
    abstain: bool
    reason: str
    detail: str = ""
    evidence_count: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "abstain": self.abstain,
            "reason": self.reason,
            "detail": self.detail,
            "evidence_count": self.evidence_count,
        }


@dataclass
class RetrievalTrace:
    """一次检索的审计轨迹（列契约对齐 054/058 retrieval_traces）。"""

    request_id: str
    query: str
    mode: str = "context_engine"
    recalled_ids: List[str] = field(default_factory=list)
    evidence_count: int = 0
    abstained: bool = False
    abstain_reason: str = ""
    fused_count: int = 0
    path_stats: List[Dict[str, Any]] = field(default_factory=list)
    latency_ms: float = 0.0
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "request_id": self.request_id,
            "query": self.query,
            "mode": self.mode,
            "recalled_ids": self.recalled_ids,
            "evidence_count": self.evidence_count,
            "abstained": self.abstained,
            "abstain_reason": self.abstain_reason,
            "fused_count": self.fused_count,
            "path_stats": self.path_stats,
            "latency_ms": round(self.latency_ms, 2),
            "created_at": self.created_at.isoformat(),
        }


@dataclass
class RetrievalResult:
    """retrieve() 的完整产出。"""

    request_id: str
    query: RetrievalQuery
    paths: List[PathResult] = field(default_factory=list)
    fused: List[FusedHit] = field(default_factory=list)
    conflicts: List[ConflictReport] = field(default_factory=list)
    ranked: List[RankedHit] = field(default_factory=list)
    evidence_pack: Optional[EvidencePack] = None
    abstain: Optional[AbstainDecision] = None
    trace: Optional[RetrievalTrace] = None
    latency_ms: float = 0.0

    @property
    def path_stats(self) -> List[Dict[str, Any]]:
        return [path.stat() for path in self.paths]


# ---------------------------------------------------------------------------
# 存储协议 + 内存实现
# ---------------------------------------------------------------------------

class RetrievalStore(Protocol):
    """四路召回的存储协议；实现方可接 065 五类表或任意后端。"""

    async def fts_search(self, query: RetrievalQuery, *, limit: int) -> List[RetrievalHit]: ...

    async def vector_search(self, query: RetrievalQuery, *, limit: int) -> List[RetrievalHit]: ...

    async def entity_search(self, query: RetrievalQuery, *, limit: int) -> List[RetrievalHit]: ...

    async def time_search(self, query: RetrievalQuery, *, limit: int) -> List[RetrievalHit]: ...


class InMemoryStore:
    """内存存储：单测与离线用。四路各自独立打分，模拟真实召回差异。"""

    def __init__(self) -> None:
        self.hits: List[RetrievalHit] = []

    def add(self, hit: RetrievalHit) -> None:
        self.hits.append(hit)

    def _match(self, hit: RetrievalHit, query: RetrievalQuery) -> bool:
        if query.conversation_id and hit.metadata.get("conversation_id") not in (
            None, query.conversation_id
        ):
            return False
        if query.user_id and hit.metadata.get("user_id") not in (None, query.user_id):
            return False
        return True

    async def fts_search(self, query: RetrievalQuery, *, limit: int) -> List[RetrievalHit]:
        tokens = _query_tokens(query.text)
        scored: List[Tuple[float, RetrievalHit]] = []
        for hit in self.hits:
            if not self._match(hit, query):
                continue
            overlap = len(tokens & set(_query_tokens(hit.title + " " + hit.body)))
            if overlap:
                scored.append((overlap / max(1, len(tokens)), hit))
        scored.sort(key=lambda pair: (-pair[0], pair[1].id))
        return [hit for _score, hit in scored[:limit]]

    async def vector_search(self, query: RetrievalQuery, *, limit: int) -> List[RetrievalHit]:
        # 内存实现用语义占位：relevance 字段直接作相似度（真实部署走 pgvector）。
        scored = [
            (hit.relevance or 0.0, hit)
            for hit in self.hits
            if self._match(hit, query) and (hit.relevance or 0.0) > 0
        ]
        scored.sort(key=lambda pair: (-pair[0], pair[1].id))
        return [hit for _score, hit in scored[:limit]]

    async def entity_search(self, query: RetrievalQuery, *, limit: int) -> List[RetrievalHit]:
        known = {name.lower() for name in query.known_entities}
        matched = [
            hit
            for hit in self.hits
            if self._match(hit, query)
            and (
                any(entity.lower() in known for entity in hit.entity_ids)
                or any(name in (hit.title + hit.body) for name in known)
            )
        ]
        return matched[:limit]

    async def time_search(self, query: RetrievalQuery, *, limit: int) -> List[RetrievalHit]:
        windowed = [
            hit
            for hit in self.hits
            if self._match(hit, query)
            and hit.occurred_at is not None
            and (query.time_from is None or hit.occurred_at >= query.time_from)
            and (query.time_to is None or hit.occurred_at <= query.time_to)
        ]
        windowed.sort(key=lambda hit: hit.occurred_at or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
        return windowed[:limit]


# ---------------------------------------------------------------------------
# 纯函数：分词 / RRF / 冲突 / 重排 / 证据包 / abstain
# ---------------------------------------------------------------------------

_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
_LATIN_RE = re.compile(r"[A-Za-z0-9_]+")
_STOPWORDS = frozenset(
    {"的", "了", "是", "在", "我", "你", "他", "她", "它", "们", "这", "那", "和", "与",
     "the", "a", "an", "is", "are", "was", "were", "of", "to", "and", "or", "in", "on", "for"}
)


def _query_tokens(text: str) -> set:
    """确定性分词：CJK 双字滑窗 + 拉丁词，去停用词（与平台口径近似的独立实现）。"""
    text = str(text or "")
    tokens: set = set()
    cjk_runs = _CJK_RE.findall(text)
    for run in cjk_runs:
        if len(run) == 1:
            tokens.add(run)
        else:
            for i in range(len(run) - 1):
                tokens.add(run[i : i + 2])
    for word in _LATIN_RE.findall(text):
        lowered = word.lower()
        if lowered not in _STOPWORDS:
            tokens.add(lowered)
    return {token for token in tokens if token not in _STOPWORDS}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _ensure_aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def rrf_fuse(
    rankings: Sequence[Any],
    *,
    k: int = RRF_K,
) -> List[FusedHit]:
    """Reciprocal Rank Fusion：score(d) = Σ_paths 1/(k + rank)。

    ``rankings`` 每项为 ``(path_name, hits)`` 或带 ``.path``/``.hits`` 的对象。
    同 id 去重；同 ``dedup_key`` 的不同来源候选合并为一条（多路命中共享分数）。
    """
    group_scores: Dict[str, float] = {}
    group_ranks: Dict[str, Dict[str, int]] = {}
    representatives: Dict[str, RetrievalHit] = {}

    for position, entry in enumerate(rankings):
        if isinstance(entry, tuple):
            path, items = entry
        else:
            path = getattr(entry, "path", None) or f"path_{position}"
            items = list(getattr(entry, "hits", entry))
        for rank, hit in enumerate(items, start=1):
            key = hit.dedup_key or f"id:{hit.id}"
            group_scores[key] = group_scores.get(key, 0.0) + 1.0 / (k + rank)
            path_ranks = group_ranks.setdefault(key, {})
            path_name = str(path)
            if path_name not in path_ranks or rank < path_ranks[path_name]:
                path_ranks[path_name] = rank
            representative = representatives.get(key)
            if representative is None:
                representatives[key] = RetrievalHit(
                    **{
                        **hit.__dict__,
                        "paths": tuple(dict.fromkeys(list(hit.paths) + [path_name])),
                    }
                )
            else:
                # 合并路径集合（多路一致性）；保留首见者其余字段。
                merged_paths = tuple(
                    dict.fromkeys(list(representative.paths) + list(hit.paths) + [path_name])
                )
                representatives[key] = RetrievalHit(
                    **{**representative.__dict__, "paths": merged_paths}
                )

    fused = [
        FusedHit(hit=representatives[key], rrf_score=group_scores[key], ranks=group_ranks[key])
        for key in group_scores
    ]
    fused.sort(key=lambda item: (-item.rrf_score, item.hit.id))
    return fused


def detect_conflicts(fused: Sequence[FusedHit]) -> List[ConflictReport]:
    """冲突检测：① conflict_group 同组；② 同题不同文；③ 共享实体信任对立。"""
    reports: List[ConflictReport] = []

    groups: Dict[str, List[str]] = {}
    title_bodies: Dict[Tuple[str, str], List[Tuple[str, str]]] = {}
    entity_verifications: Dict[str, List[Tuple[str, str]]] = {}
    for item in fused:
        hit = item.hit
        if hit.conflict_group:
            groups.setdefault(hit.conflict_group, []).append(hit.id)
        title_key = (hit.source_kind, (hit.title or "").strip().lower())
        title_bodies.setdefault(title_key, []).append((hit.id, hit.body))
        for entity_id in hit.entity_ids:
            entity_verifications.setdefault(entity_id, []).append((hit.id, hit.verification))

    for group, ids in groups.items():
        if len(ids) > 1:
            reports.append(ConflictReport(item_ids=sorted(ids), reason="conflict_group"))

    for (_kind, _title), entries in title_bodies.items():
        bodies = {body for (_id, body) in entries}
        if len(entries) > 1 and len(bodies) > 1:
            reports.append(
                ConflictReport(
                    item_ids=sorted(id_ for id_, _body in entries),
                    reason="divergent_bodies_same_title",
                )
            )

    for _entity_id, entries in entity_verifications.items():
        verifications = {verification for (_id, verification) in entries}
        confirmed = verifications & {"CONFIRMED_BY_USER", "CONFIRMED_BY_ADMIN"}
        disputed = verifications & {"DISPUTED", "REJECTED"}
        if confirmed and disputed:
            reports.append(
                ConflictReport(
                    item_ids=sorted(id_ for id_, _v in entries),
                    reason="trust_conflict_on_shared_entity",
                )
            )

    return reports


def _freshness(hit: RetrievalHit, *, now: datetime, window: Optional[Tuple[datetime, datetime]]) -> float:
    """时效得分：有效期内=1；过期线性衰减（两年归零）；时间窗重叠给高分。"""
    if hit.valid_from is not None and hit.valid_to is not None:
        start = _ensure_aware(hit.valid_from)
        end = _ensure_aware(hit.valid_to)
        if window is not None and start <= window[1] and end >= window[0]:
            return 0.9
        if end < now:
            age_days = max(0.0, (now - end).total_seconds() / 86400.0)
            return max(0.0, 1.0 - age_days / FRESHNESS_DECAY_DAYS)
        return 1.0
    if hit.occurred_at is not None:
        age_days = max(0.0, (now - _ensure_aware(hit.occurred_at)).total_seconds() / 86400.0)
        return max(0.0, 1.0 - age_days / FRESHNESS_DECAY_DAYS)
    return 0.5


def _query_coverage(hit: RetrievalHit, query_tokens: Sequence[str]) -> float:
    if not query_tokens:
        return 0.0
    hit_tokens = _query_tokens(hit.title + " " + hit.body)
    if not hit_tokens:
        return 0.0
    overlap = len(set(query_tokens) & hit_tokens)
    return overlap / max(1, len(set(query_tokens)))


def rerank(
    fused: Sequence[FusedHit],
    *,
    query: RetrievalQuery,
    now: Optional[datetime] = None,
    allowed_visibility: Optional[Sequence[str]] = None,
) -> Tuple[List[RankedHit], List[RetrievalHit], List[RetrievalHit]]:
    """信任/时效/置信/覆盖/多路重排 + 权限硬过滤 + 无效状态硬剔除。

    返回 (ranked, permission_filtered, invalid_filtered)。
    """
    now = _ensure_aware(now) if now is not None else _utcnow()
    allowed = set(allowed_visibility if allowed_visibility is not None else query.allowed_visibility)
    window = (
        (query.time_from, query.time_to)
        if query.time_from is not None and query.time_to is not None
        else None
    )
    query_tokens = _query_tokens(query.text)
    max_rrf = max((item.rrf_score for item in fused), default=0.0)

    ranked: List[RankedHit] = []
    permission_filtered: List[RetrievalHit] = []
    invalid_filtered: List[RetrievalHit] = []

    for item in fused:
        hit = item.hit
        if hit.verification in INVALID_STATUSES:
            invalid_filtered.append(hit)
            continue
        if allowed and hit.visibility not in allowed:
            permission_filtered.append(hit)
            continue
        trust = TRUST_BY_VERIFICATION.get(hit.verification, 0.3)
        freshness = _freshness(hit, now=now, window=window)
        confidence_score = hit.confidence if hit.confidence is not None else 0.5
        norm_rrf = item.rrf_score / max_rrf if max_rrf > 0 else 0.0
        coverage = _query_coverage(hit, query_tokens)
        multipath = min(1.0, len(set(hit.paths)) / 2.0)
        score = (
            W_RRF * norm_rrf
            + W_TRUST * trust
            + W_FRESHNESS * freshness
            + W_CONFIDENCE * confidence_score
            + W_QUERY_COVERAGE * coverage
            + W_MULTIPATH * multipath
        )
        expired = hit.valid_to is not None and _ensure_aware(hit.valid_to) < now
        ranked.append(
            RankedHit(
                hit=hit,
                score=score,
                rrf_score=item.rrf_score,
                trust=trust,
                freshness=freshness,
                confidence_score=confidence_score,
                query_coverage=coverage,
                multipath=multipath,
                expired=expired,
                ranks=item.ranks,
            )
        )

    ranked.sort(key=lambda item: (-item.score, item.hit.id))
    return ranked, permission_filtered, invalid_filtered


def build_evidence_pack(
    ranked: Sequence[RankedHit],
    *,
    token_budget: int,
    request_id: str,
    count_tokens: Callable[[str], int],
    conflicts: Sequence[ConflictReport] = (),
    path_stats: Sequence[Dict[str, Any]] = (),
) -> EvidencePack:
    """证据包：带来源/认知状态/得分分解，按 token 预算截断，绝不凭空补齐。"""
    conflict_partners: Dict[str, List[str]] = {}
    for report in conflicts:
        for item_id in report.item_ids:
            partners = [other for other in report.item_ids if other != item_id]
            if partners:
                conflict_partners.setdefault(item_id, []).extend(partners)

    records: List[EvidenceRecord] = []
    tokens_used = 0
    truncated_count = 0

    for rank, ranked_hit in enumerate(ranked, start=1):
        hit = ranked_hit.hit
        title_tokens = count_tokens(hit.title)
        body_tokens = count_tokens(hit.body)
        item_tokens = title_tokens + body_tokens + _EVIDENCE_RECORD_OVERHEAD_TOKENS

        if tokens_used + item_tokens <= token_budget:
            body = hit.body
            truncated = False
            used = item_tokens
        else:
            remaining = token_budget - tokens_used - title_tokens - _EVIDENCE_RECORD_OVERHEAD_TOKENS
            if remaining < 8:
                break
            body = hit.body[: max(0, remaining)]
            truncated = True
            used = title_tokens + count_tokens(body) + _EVIDENCE_RECORD_OVERHEAD_TOKENS
            truncated_count += 1

        source_uri = f"nexora://{hit.source_table}/{hit.source_id or hit.id}"
        records.append(
            EvidenceRecord(
                rank=rank,
                id=hit.id,
                source_uri=source_uri,
                title=hit.title,
                body=body,
                source_kind=hit.source_kind,
                verification=hit.verification,
                epistemic_status=EPISTEMIC_BY_VERIFICATION.get(hit.verification, "UNVERIFIED"),
                confidence=hit.confidence,
                occurred_at=hit.occurred_at,
                valid_from=hit.valid_from,
                valid_to=hit.valid_to,
                retrieval_paths=sorted(set(hit.paths)),
                scores={
                    "total": round(ranked_hit.score, 6),
                    "rrf_norm": round(
                        ranked_hit.rrf_score
                        / max(1e-9, max((r.rrf_score for r in ranked), default=0.0)),
                        6,
                    ),
                    "trust": round(ranked_hit.trust, 6),
                    "freshness": round(ranked_hit.freshness, 6),
                    "confidence": round(ranked_hit.confidence_score, 6),
                    "query_coverage": round(ranked_hit.query_coverage, 6),
                    "multipath": round(ranked_hit.multipath, 6),
                },
                truncated_body=truncated,
                conflict_with=sorted(set(conflict_partners.get(hit.id, []))),
            )
        )
        tokens_used += used

    return EvidencePack(
        request_id=request_id,
        items=records,
        token_budget=token_budget,
        tokens_used=tokens_used,
        truncated_count=truncated_count,
        dropped_count=len(ranked) - len(records),
        conflicts=list(conflicts),
        path_stats=list(path_stats),
    )


def should_abstain(
    ranked: Sequence[RankedHit],
    *,
    strict_mode: bool = False,
    lightweight_mode: bool = False,
    now: Optional[datetime] = None,
    min_strict_score: float = MIN_STRICT_SCORE,
    min_relaxed_score: float = MIN_RELAXED_SCORE,
    query_text: str = "",
) -> AbstainDecision:
    """证据不足 → abstain（不允许凭空补齐）。"""
    now = _ensure_aware(now) if now is not None else _utcnow()

    if not ranked:
        if lightweight_mode:
            return AbstainDecision(False, "", "lightweight mode: no evidence required", 0)
        return AbstainDecision(True, ABSTAIN_NO_EVIDENCE, "no evidence candidates survived retrieval", 0)

    if lightweight_mode:
        return AbstainDecision(False, "", "lightweight mode", len(ranked))

    live = [item for item in ranked if not item.expired]
    if not live:
        return AbstainDecision(True, ABSTAIN_ALL_EXPIRED, "all evidence expired", 0)

    if all(item.hit.verification == "DISPUTED" for item in live):
        return AbstainDecision(True, ABSTAIN_ALL_DISPUTED, "all evidence is disputed", 0)

    trusted = [item for item in live if item.hit.verification in TRUST_ACCEPTED_STATUSES]

    if strict_mode:
        qualifying = [item for item in trusted if item.score >= min_strict_score]
        if len(qualifying) < MIN_STRICT_COUNT:
            if not trusted:
                return AbstainDecision(
                    True,
                    ABSTAIN_INSUFFICIENT_TRUST,
                    f"strict mode: no trusted evidence (have {len(live)} weak items)",
                    0,
                )
            return AbstainDecision(
                True,
                ABSTAIN_INSUFFICIENT_RELEVANCE,
                f"strict mode: {len(trusted)} trusted item(s) below score threshold",
                len(trusted),
            )
        return AbstainDecision(False, "", "", len(qualifying))

    top_score = max(item.score for item in live)
    if top_score < min_relaxed_score:
        return AbstainDecision(
            True,
            ABSTAIN_INSUFFICIENT_RELEVANCE,
            f"top score {top_score:.4f} below relaxed threshold {min_relaxed_score}",
            0,
        )
    # 词面相关闸门：top 证据须与问题有最低重叠（防时间/实体路弱命中装相关）。
    query_tokens = _query_tokens(query_text)
    if query_tokens:
        top = max(live, key=lambda item: item.score)
        overlap = _query_coverage(top.hit, query_tokens)
        if overlap < RELAXED_MIN_RELEVANCE_OVERLAP:
            return AbstainDecision(
                True,
                ABSTAIN_INSUFFICIENT_RELEVANCE,
                "top evidence lacks lexical relevance to the query",
                0,
            )
    return AbstainDecision(False, "", "", len(live))


# ---------------------------------------------------------------------------
# trace sink：内存 + 可选持久化 hook
# ---------------------------------------------------------------------------

class TraceSink(Protocol):
    async def write(self, trace: RetrievalTrace) -> str: ...


class InMemoryTraceSink:
    """内存 trace sink：单测/离线用；records 保留全部轨迹供调试视图。"""

    def __init__(self) -> None:
        self.records: List[RetrievalTrace] = []

    async def write(self, trace: RetrievalTrace) -> str:
        self.records.append(trace)
        return "memory"


# ---------------------------------------------------------------------------
# 引擎门面：并行召回 → RRF → 冲突 → 重排 → 证据包 → abstain → trace
# ---------------------------------------------------------------------------

class NexoraRetrievalEngine:
    """NEXORA 检索引擎门面（模型无关、存储可注入、trace 可落盘）。

    用法::

        engine = NexoraRetrievalEngine(store, trace_sink=InMemoryTraceSink())
        result = await engine.retrieve(RetrievalQuery(text="他上周说的那个方案"))
        if result.abstain and result.abstain.abstain:
            ...  # 证据不足：不编造，走 abstain 分支
        else:
            pack = result.evidence_pack
    """

    def __init__(
        self,
        store: RetrievalStore,
        *,
        trace_sink: Optional[TraceSink] = None,
        token_budget: int = DEFAULT_EVIDENCE_TOKEN_BUDGET,
        count_tokens: Optional[Callable[[str], int]] = None,
        now: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self.store = store
        self.trace_sink = trace_sink
        self.token_budget = token_budget
        self._count_tokens = count_tokens or (lambda text: max(1, len(str(text or "")) // 2))
        self._now = now or _utcnow

    async def retrieve(
        self,
        query: RetrievalQuery,
        *,
        strict_mode: bool = False,
        lightweight_mode: bool = False,
        token_budget: Optional[int] = None,
    ) -> RetrievalResult:
        started = time.monotonic()
        request_id = str(uuid.uuid4())
        now = self._now()

        # ① 并行四路召回（任一路失败降级为 error，不拖垮整体）。
        paths = await asyncio.gather(
            self._guarded(PATH_FTS, self.store.fts_search, query, limit=query.limit_per_path),
            self._guarded(PATH_VECTOR, self.store.vector_search, query, limit=query.limit_per_path),
            self._guarded(PATH_ENTITY, self.store.entity_search, query, limit=query.limit_per_path),
            self._guarded(PATH_TIME, self.store.time_search, query, limit=query.limit_per_path),
        )

        # ② RRF 融合 + 去重。
        ok_rankings = [(path.path, path.hits) for path in paths if path.status == "ok"]
        fused = rrf_fuse(ok_rankings)

        # ③ 冲突检测。
        conflicts = detect_conflicts(fused)

        # ④ 信任/时效重排（权限硬过滤 + 无效剔除）。
        ranked, _permission_filtered, _invalid_filtered = rerank(
            fused, query=query, now=now
        )

        # ⑤ 证据不足 abstain（拒答则证据包清空，不允许凭空补齐）。
        decision = should_abstain(
            ranked,
            strict_mode=strict_mode,
            lightweight_mode=lightweight_mode,
            now=now,
            query_text=query.text,
        )
        pack_items = [] if decision.abstain else ranked

        # ⑥ 证据包（token 截断）。
        pack = build_evidence_pack(
            pack_items,
            token_budget=token_budget if token_budget is not None else self.token_budget,
            request_id=request_id,
            count_tokens=self._count_tokens,
            conflicts=conflicts,
            path_stats=[path.stat() for path in paths],
        )
        pack.abstain = decision

        # ⑦ retrieval trace（审计；失败不阻断结果）。
        trace = RetrievalTrace(
            request_id=request_id,
            query=query.text,
            recalled_ids=[item.hit.id for item in ranked],
            evidence_count=pack.count,
            abstained=decision.abstain,
            abstain_reason=decision.reason,
            fused_count=len(fused),
            path_stats=[path.stat() for path in paths],
            latency_ms=(time.monotonic() - started) * 1000,
        )
        if self.trace_sink is not None:
            try:
                await self.trace_sink.write(trace)
            except Exception:
                pass  # trace 写失败不阻断检索结果

        return RetrievalResult(
            request_id=request_id,
            query=query,
            paths=list(paths),
            fused=fused,
            conflicts=conflicts,
            ranked=ranked,
            evidence_pack=pack,
            abstain=decision,
            trace=trace,
            latency_ms=round((time.monotonic() - started) * 1000, 2),
        )

    async def _guarded(
        self,
        path: str,
        fn: Callable[..., Any],
        query: RetrievalQuery,
        *,
        limit: int,
    ) -> PathResult:
        started = time.monotonic()
        try:
            hits = await fn(query, limit=limit)
        except Exception as exc:
            return PathResult(
                path,
                "error",
                f"{type(exc).__name__}: {exc}",
                latency_ms=round((time.monotonic() - started) * 1000, 2),
            )
        return PathResult(
            path,
            "ok",
            None,
            list(hits),
            latency_ms=round((time.monotonic() - started) * 1000, 2),
        )


__all__ = [
    "ABSTAIN_ALL_DISPUTED",
    "ABSTAIN_ALL_EXPIRED",
    "ABSTAIN_INSUFFICIENT_RELEVANCE",
    "ABSTAIN_INSUFFICIENT_TRUST",
    "ABSTAIN_NO_EVIDENCE",
    "ABSTAIN_PERMISSION_DENIED",
    "AbstainDecision",
    "ConflictReport",
    "EvidencePack",
    "EvidenceRecord",
    "FusedHit",
    "InMemoryStore",
    "InMemoryTraceSink",
    "NexoraRetrievalEngine",
    "PATH_ENTITY",
    "PATH_FTS",
    "PATH_TIME",
    "PATH_VECTOR",
    "PathResult",
    "RankedHit",
    "RETRIEVAL_PATHS",
    "RRF_K",
    "RetrievalHit",
    "RetrievalQuery",
    "RetrievalResult",
    "RetrievalStore",
    "RetrievalTrace",
    "TraceSink",
    "build_evidence_pack",
    "detect_conflicts",
    "rerank",
    "rrf_fuse",
    "should_abstain",
]