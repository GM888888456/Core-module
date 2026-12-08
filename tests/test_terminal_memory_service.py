# -*- coding: utf-8 -*-
"""memory_service 测试：注入式 Memory Lifecycle——分档/检索权重（承诺保护）/
强化/排序/退休候选巡检。固定 now 保证确定性。

断言基于 src/nucleus/terminal/memory_service.py 真实 API。
"""
import pytest

from nucleus.terminal.memory_lifecycle import DECAY_FLOOR
from nucleus.terminal.memory_service import MemoryLifecycle, RetrievalScore

NOW = 1_700_000_000.0
DAY = 86400.0


@pytest.fixture
def service():
    return MemoryLifecycle(now=lambda: NOW)


class TestClassifyAndTier:
    def test_classify_entry_writes_tier(self, service):
        entry = {"content": "我答应你，我保证"}
        assert service.classify_entry(entry) == "important"
        assert entry["metadata"]["memory_tier"] == "important"

    def test_classify_entry_non_dict(self, service):
        assert service.classify_entry("not-a-dict") == "normal"

    def test_tier_of(self, service):
        assert service.tier_of({"durability": "pinned"}) == "imprint"
        assert service.tier_of({}) == "normal"


class TestRetrievalWeight:
    def test_promise_protected_no_decay(self, service):
        entry = {"id": "m-promise", "memory_type": "promise",
                 "created_at": NOW - DAY, "importance": 0.8}
        score = service.retrieval_weight(entry)
        assert score.promise_protected is True
        assert score.decay_factor == 1.0
        assert score.final_score == pytest.approx(0.8)   # base × 1.0（normal 档）
        assert score.retired_candidate is False
        assert score.memory_id == "m-promise"

    def test_old_normal_entry_decays_and_retires(self, service):
        entry = {"id": "m-old", "created_at": NOW - 300 * DAY,
                 "importance": 0.5}
        score = service.retrieval_weight(entry)
        assert score.promise_protected is False
        assert 0.0 < score.decay_factor < 1.0
        assert score.final_score < score.base_score     # 时间磨掉排名
        assert score.retired_candidate is True          # 只报候选，不删原文

    def test_explicit_base_score(self, service):
        entry = {"id": "m-x", "created_at": NOW, "importance": 0.5}
        score = service.retrieval_weight(entry, base_score=1.0)
        assert score.base_score == 1.0

    def test_rank_orders_desc(self, service):
        promise = {"id": "p", "memory_type": "promise",
                   "created_at": NOW - DAY, "importance": 0.3}
        fresh_strong = {"id": "f", "created_at": NOW, "importance": 0.9}
        old_weak = {"id": "o", "created_at": NOW - 500 * DAY, "importance": 0.2}
        ranked = service.rank([old_weak, promise, fresh_strong])
        assert [s.memory_id for s in ranked] == ["f", "p", "o"]
        assert all(isinstance(s, RetrievalScore) for s in ranked)

    def test_rank_to_dict(self, service):
        entry = {"id": "d", "created_at": NOW, "importance": 0.5}
        d = service.retrieval_weight(entry).to_dict()
        assert d["memory_id"] == "d"
        assert set(d) == {"memory_id", "base_score", "decay_factor", "tier",
                          "final_score", "retired_candidate", "promise_protected"}


class TestReinforce:
    def test_reinforce_raises_heat_and_hits(self, service):
        entry = {"id": "m1", "reinforcement_heat": 0.2, "hits": 3}
        out = service.reinforce(entry, heat=0.3)
        assert out["reinforcement_heat"] == pytest.approx(0.5)
        assert out["hits"] == 4
        assert out["last_hit_at"] == NOW
        assert entry["reinforcement_heat"] == 0.2       # 返回新 dict，原条目不动

    def test_reinforce_caps_at_one(self, service):
        entry = {}
        for _ in range(5):
            entry = service.reinforce(entry, heat=0.3)
        assert entry["reinforcement_heat"] == 1.0
        assert entry["hits"] == 5

    def test_reinforce_bad_initial_values(self, service):
        out = service.reinforce({"reinforcement_heat": "bad", "hits": "bad"})
        assert out["reinforcement_heat"] == pytest.approx(0.3)
        assert out["hits"] == 1


class TestPromiseGuard:
    def test_guard_only_for_unresolved_open_loops(self, service):
        open_loop = {"memory_type": "promise", "created_at": NOW - DAY}
        resolved = {"memory_type": "promise", "created_at": NOW - DAY,
                    "status": "resolved"}
        expired = {"memory_type": "promise", "created_at": NOW - 60 * DAY}
        plain = {"created_at": NOW}
        assert service.promise_guard(open_loop) is True
        assert service.promise_guard(resolved) is False
        assert service.promise_guard(expired) is False   # 超 TTL 放行淡出
        assert service.promise_guard(plain) is False


class TestRetirementAndAudit:
    def test_retirement_candidates_report_only(self, service):
        entries = [
            {"id": "old", "created_at": NOW - 400 * DAY, "importance": 0.1},
            {"id": "pinned", "durability": "pinned",
             "created_at": NOW - 400 * DAY, "importance": 0.1},
        ]
        candidates = service.retirement_candidates(entries)
        assert [c["id"] for c in candidates] == ["old"]

    def test_audit_summary(self, service):
        entries = [
            {"id": "a", "created_at": NOW - 400 * DAY, "importance": 0.1},
            {"id": "b", "memory_type": "promise",
             "created_at": NOW - DAY, "importance": 0.5},
            {"id": "c", "durability": "pinned", "created_at": NOW},
        ]
        audit = service.audit(entries)
        assert audit["total"] == 3
        assert audit["promise_protected"] == 1
        assert audit["retirement_candidates"] == 1
        assert audit["tiers"]["normal"] >= 2
        assert "维护管线" in audit["note"]   # 删除是维护管线的事