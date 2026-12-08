# -*- coding: utf-8 -*-
"""retrieval_engine 测试：RRF 融合/去重、冲突检测、信任/时效重排、
证据包 token 截断、abstain 决策、引擎门面（四路召回 + trace）。

断言基于 src/nucleus/terminal/retrieval_engine.py 真实 API。
"""
from datetime import datetime, timedelta, timezone

import pytest

from nucleus.terminal.retrieval_engine import (
    ABSTAIN_ALL_DISPUTED, ABSTAIN_ALL_EXPIRED, ABSTAIN_INSUFFICIENT_RELEVANCE,
    ABSTAIN_INSUFFICIENT_TRUST, ABSTAIN_NO_EVIDENCE, InMemoryStore,
    InMemoryTraceSink, NexoraRetrievalEngine, PATH_ENTITY, PATH_FTS, PATH_TIME,
    PATH_VECTOR, RRF_K, RankedHit, RetrievalHit, RetrievalQuery, build_evidence_pack,
    detect_conflicts, rrf_fuse, rerank, should_abstain,
)

NOW = datetime(2026, 12, 8, 12, 0, 0, tzinfo=timezone.utc)


def _hit(id, **kwargs):
    kwargs.setdefault("occurred_at", NOW)
    return RetrievalHit(id=id, **kwargs)


def _ranked(hit, score=0.5, expired=False):
    return RankedHit(hit=hit, score=score, expired=expired)


# ---------------------------------------------------------------------------
# RRF 融合
# ---------------------------------------------------------------------------

class TestRrfFuse:
    def test_single_path_scores(self):
        h1, h2 = _hit("h1"), _hit("h2")
        fused = rrf_fuse([(PATH_FTS, [h1, h2])])
        by_id = {f.hit.id: f for f in fused}
        assert by_id["h1"].rrf_score == pytest.approx(1.0 / (RRF_K + 1))
        assert by_id["h2"].rrf_score == pytest.approx(1.0 / (RRF_K + 2))
        assert fused[0].hit.id == "h1"                    # 降序

    def test_multi_path_hit_scores_higher(self):
        h1, h2, h3 = _hit("h1"), _hit("h2"), _hit("h3")
        fused = rrf_fuse([(PATH_FTS, [h1, h2]), (PATH_VECTOR, [h2, h3])])
        by_id = {f.hit.id: f for f in fused}
        assert by_id["h2"].rrf_score == pytest.approx(
            1.0 / (RRF_K + 2) + 1.0 / (RRF_K + 1))
        assert fused[0].hit.id == "h2"                    # 多路命中排最前
        assert set(by_id["h2"].hit.paths) == {PATH_FTS, PATH_VECTOR}

    def test_same_id_deduped_across_paths(self):
        h1 = _hit("h1")
        fused = rrf_fuse([(PATH_FTS, [h1]), (PATH_TIME, [h1])])
        assert len(fused) == 1
        assert set(fused[0].hit.paths) == {PATH_FTS, PATH_TIME}

    def test_dedup_key_merges_different_ids(self):
        a = _hit("src-a", dedup_key="dup-1")
        b = _hit("src-b", dedup_key="dup-1")
        fused = rrf_fuse([(PATH_FTS, [a]), (PATH_VECTOR, [b])])
        assert len(fused) == 1                            # 同 dedup_key 合并
        assert fused[0].rrf_score == pytest.approx(
            1.0 / (RRF_K + 1) + 1.0 / (RRF_K + 1))

    def test_accepts_path_result_objects(self):
        from nucleus.terminal.retrieval_engine import PathResult
        h1 = _hit("h1")
        ranking = PathResult(path=PATH_FTS, status="ok", hits=[h1])
        fused = rrf_fuse([ranking])
        assert fused and fused[0].hit.id == "h1"


# ---------------------------------------------------------------------------
# 冲突检测
# ---------------------------------------------------------------------------

class TestDetectConflicts:
    def test_conflict_group(self):
        fused = rrf_fuse([(PATH_FTS, [
            _hit("a", conflict_group="g1"), _hit("b", conflict_group="g1"),
        ])])
        reports = detect_conflicts(fused)
        assert any(r.reason == "conflict_group" and r.item_ids == ["a", "b"]
                   for r in reports)

    def test_divergent_bodies_same_title(self):
        fused = rrf_fuse([(PATH_FTS, [
            _hit("a", title="约定", body="每周五见面"),
            _hit("b", title="约定", body="每周六见面"),
        ])])
        reports = detect_conflicts(fused)
        assert any(r.reason == "divergent_bodies_same_title"
                   for r in reports)

    def test_trust_conflict_on_shared_entity(self):
        fused = rrf_fuse([(PATH_FTS, [
            _hit("a", entity_ids=("E-1",), verification="CONFIRMED_BY_USER"),
            _hit("b", entity_ids=("E-1",), verification="DISPUTED"),
        ])])
        reports = detect_conflicts(fused)
        assert any(r.reason == "trust_conflict_on_shared_entity"
                   for r in reports)

    def test_no_conflict_when_clean(self):
        fused = rrf_fuse([(PATH_FTS, [_hit("a"), _hit("b", title="别题")])])
        assert detect_conflicts(fused) == []


# ---------------------------------------------------------------------------
# 重排：信任/时效/权限/无效剔除
# ---------------------------------------------------------------------------

class TestRerank:
    def test_invalid_statuses_hard_filtered(self):
        fused = rrf_fuse([(PATH_FTS, [
            _hit("ok", verification="CONFIRMED_BY_USER"),
            _hit("rejected", verification="REJECTED"),
            _hit("superseded", verification="SUPERSEDED"),
        ])])
        ranked, _perm, invalid = rerank(fused, query=RetrievalQuery(text="x"),
                                        now=NOW)
        assert [h.id for h in (r.hit for r in ranked)] == ["ok"]
        assert sorted(h.id for h in invalid) == ["rejected", "superseded"]

    def test_permission_hard_filter(self):
        fused = rrf_fuse([(PATH_FTS, [
            _hit("private", visibility="PRIVATE"),
            _hit("secret", visibility="GROUP"),
        ])])
        query = RetrievalQuery(text="x", allowed_visibility=("PRIVATE",))
        ranked, perm, _invalid = rerank(fused, query=query, now=NOW)
        assert [r.hit.id for r in ranked] == ["private"]
        assert [h.id for h in perm] == ["secret"]

    def test_trust_ordering(self):
        fused = rrf_fuse([(PATH_FTS, [
            _hit("low", verification="DISPUTED"),
            _hit("high", verification="CONFIRMED_BY_USER"),
        ])])
        ranked, _p, _i = rerank(fused, query=RetrievalQuery(text="x"), now=NOW)
        assert ranked[0].hit.id == "high"
        assert ranked[0].trust == 1.0 and ranked[1].trust == pytest.approx(0.1)

    def test_expired_flag_and_freshness_decay(self):
        old = _hit("old", occurred_at=NOW - timedelta(days=365),
                   valid_to=NOW - timedelta(days=10))
        fused = rrf_fuse([(PATH_FTS, [old])])
        ranked, _p, _i = rerank(fused, query=RetrievalQuery(text="x"), now=NOW)
        assert ranked[0].expired is True
        assert ranked[0].freshness < 1.0

    def test_multipath_component(self):
        h = _hit("multi")
        single = rrf_fuse([(PATH_FTS, [h])])[0]
        multi = rrf_fuse([(PATH_FTS, [h]), (PATH_VECTOR, [h])])[0]
        assert single.hit.paths == (PATH_FTS,) or set(single.hit.paths) == {PATH_FTS}
        assert len(set(multi.hit.paths)) == 2


# ---------------------------------------------------------------------------
# 证据包与 abstain
# ---------------------------------------------------------------------------

class TestEvidencePack:
    def test_fits_budget(self):
        ranked = [_ranked(_hit("h1", title="题", body="正" * 40), score=0.9)]
        pack = build_evidence_pack(
            ranked, token_budget=1000, request_id="r1",
            count_tokens=lambda t: len(t or ""))
        assert pack.count == 1
        assert pack.items[0].body == "正" * 40
        assert pack.items[0].truncated_body is False
        assert pack.dropped_count == 0
        assert pack.items[0].scores["total"] == pytest.approx(0.9)

    def test_truncates_then_drops(self):
        h1 = _hit("h1", title="t", body="a" * 50)
        h2 = _hit("h2", title="t", body="b" * 50)
        h3 = _hit("h3", title="t", body="c" * 50)
        ranked = [_ranked(h1, 0.9), _ranked(h2, 0.5), _ranked(h3, 0.1)]
        # count_tokens = len；每条开销 24；预算只够第一条完整 + 第二条截断
        pack = build_evidence_pack(
            ranked, token_budget=74 + 24 + 10, request_id="r2",
            count_tokens=lambda t: len(t or ""))
        assert pack.items[0].body == "a" * 50
        assert pack.truncated_count >= 1
        assert pack.dropped_count == len(ranked) - pack.count
        assert pack.tokens_used <= pack.token_budget

    def test_source_uri_and_epistemic_status(self):
        ranked = [_ranked(_hit("h1", source_table="messages", source_id="row9",
                               verification="OBSERVED"), 0.8)]
        pack = build_evidence_pack(
            ranked, token_budget=1000, request_id="r3",
            count_tokens=lambda t: len(t or ""))
        record = pack.items[0]
        assert record.source_uri == "nexora://messages/row9"
        assert record.epistemic_status == "OBSERVED"
        assert record.retrieval_paths == sorted(set(record.retrieval_paths))


class TestShouldAbstain:
    def test_no_evidence(self):
        decision = should_abstain([], now=NOW)
        assert decision.abstain is True and decision.reason == ABSTAIN_NO_EVIDENCE

    def test_lightweight_mode_never_abstains(self):
        decision = should_abstain([], lightweight_mode=True, now=NOW)
        assert decision.abstain is False
        ranked = [_ranked(_hit("h1"), 0.5)]
        assert should_abstain(ranked, lightweight_mode=True, now=NOW).abstain is False

    def test_all_expired(self):
        decision = should_abstain(
            [_ranked(_hit("h1"), 0.5, expired=True)], now=NOW)
        assert decision.abstain and decision.reason == ABSTAIN_ALL_EXPIRED

    def test_all_disputed(self):
        decision = should_abstain(
            [_ranked(_hit("h1", verification="DISPUTED"), 0.5)], now=NOW)
        assert decision.abstain and decision.reason == ABSTAIN_ALL_DISPUTED

    def test_strict_mode_requires_trusted_evidence(self):
        weak = _ranked(_hit("h1", verification="UNCONFIRMED"), 0.9)
        decision = should_abstain([weak], strict_mode=True, now=NOW)
        assert decision.abstain and decision.reason == ABSTAIN_INSUFFICIENT_TRUST
        trusted = _ranked(_hit("h2", verification="CONFIRMED_BY_USER"), 0.9)
        assert should_abstain([trusted], strict_mode=True,
                              now=NOW).abstain is False

    def test_relaxed_low_score(self):
        decision = should_abstain([_ranked(_hit("h1"), 0.01)],
                                  now=NOW, query_text="")
        assert decision.abstain and decision.reason == ABSTAIN_INSUFFICIENT_RELEVANCE

    def test_relaxed_lexical_relevance_gate(self):
        # 分数够但与问题零词面重叠 → 照样 abstain（防时间/实体路弱命中装相关）
        off_topic = _ranked(_hit("h1", title="天气", body="今天天气很好"), 0.5)
        decision = should_abstain([off_topic], now=NOW, query_text="量子力学")
        assert decision.abstain
        assert decision.reason == ABSTAIN_INSUFFICIENT_RELEVANCE
        assert "lexical" in decision.detail

    def test_relaxed_happy_path(self):
        on_topic = _ranked(
            _hit("h1", title="方案", body="讨论那个方案的细节"), 0.5)
        decision = should_abstain([on_topic], now=NOW, query_text="方案")
        assert decision.abstain is False
        assert decision.evidence_count == 1


# ---------------------------------------------------------------------------
# 引擎门面
# ---------------------------------------------------------------------------

class TestNexoraRetrievalEngine:
    def _store(self):
        store = InMemoryStore()
        store.add(RetrievalHit(
            id="m1", title="方案讨论", body="上周他说了那个方案的细节",
            occurred_at=NOW, verification="CONFIRMED_BY_USER", relevance=0.9,
            entity_ids=("E-1",), metadata={"conversation_id": "s1"}))
        return store

    def test_retrieve_happy_path_with_trace(self, run_async):
        sink = InMemoryTraceSink()
        engine = NexoraRetrievalEngine(self._store(), trace_sink=sink)
        result = run_async(engine.retrieve(RetrievalQuery(
            text="那个方案", conversation_id="s1", known_entities=("E-1",))))
        assert result.abstain.abstain is False
        assert result.evidence_pack.count >= 1
        assert result.evidence_pack.items[0].id == "m1"
        # 四路召回全跑，状态记录在案
        stats = {p["path"]: p["status"] for p in result.path_stats}
        assert stats == {PATH_FTS: "ok", PATH_VECTOR: "ok",
                         PATH_ENTITY: "ok", PATH_TIME: "ok"}
        # trace 落 sink
        assert len(sink.records) == 1
        trace = sink.records[0]
        assert trace.request_id == result.request_id
        assert "m1" in trace.recalled_ids
        assert trace.abstained is False

    def test_empty_store_abstains(self, run_async):
        engine = NexoraRetrievalEngine(InMemoryStore())
        result = run_async(engine.retrieve(RetrievalQuery(text="随便问问")))
        assert result.abstain.abstain is True
        assert result.abstain.reason == ABSTAIN_NO_EVIDENCE
        assert result.evidence_pack.count == 0       # 拒答则证据包清空

    def test_store_path_failure_degrades_gracefully(self, run_async):
        class BrokenStore(InMemoryStore):
            async def vector_search(self, query, *, limit):
                raise RuntimeError("vector down")

        engine = NexoraRetrievalEngine(BrokenStore())
        result = run_async(engine.retrieve(RetrievalQuery(text="x")))
        stats = {p.path: p for p in result.paths}
        assert stats[PATH_VECTOR].status == "error"
        assert "vector down" in stats[PATH_VECTOR].reason
        assert stats[PATH_FTS].status == "ok"        # 其他路不受拖累

    def test_token_budget_override_and_strict(self, run_async):
        engine = NexoraRetrievalEngine(self._store())
        tiny = run_async(engine.retrieve(
            RetrievalQuery(text="那个方案"), token_budget=1))
        # 预算小到放不下任何证据 → 全丢但计数在案
        assert tiny.evidence_pack.count == 0
        assert tiny.evidence_pack.dropped_count >= 1
        strict = run_async(engine.retrieve(
            RetrievalQuery(text="那个方案"), strict_mode=True))
        assert strict.abstain.abstain is False       # CONFIRMED_BY_USER 是可信证据

    def test_in_memory_store_path_semantics(self, run_async):
        store = self._store()
        store.add(RetrievalHit(id="m2", title="无关", body="聊了别的",
                               occurred_at=NOW - timedelta(days=1),
                               relevance=0.0))
        # FTS：词面重叠才有
        result_fts = run_async(store.fts_search(
            RetrievalQuery(text="那个方案"), limit=10))
        assert [h.id for h in result_fts] == ["m1"]
        # vector：relevance > 0 才进
        vec = run_async(store.vector_search(RetrievalQuery(text="x"), limit=10))
        assert [h.id for h in vec] == ["m1"]
        # entity：known_entities 命中
        ent = run_async(store.entity_search(
            RetrievalQuery(text="x", known_entities=("E-1",)), limit=10))
        assert [h.id for h in ent] == ["m1"]
        # time：有 occurred_at 才进，且按新→旧（m2 更早）
        t = run_async(store.time_search(RetrievalQuery(text="x"), limit=10))
        assert [h.id for h in t] == ["m1", "m2"]