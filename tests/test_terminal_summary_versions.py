# -*- coding: utf-8 -*-
"""summary_versions 测试：覆盖校验（无来源拒覆盖/原文保留/版本单调）、
内存摘要存储的版本链、状态迁移、回滚。

断言基于 src/nucleus/terminal/summary_versions.py 真实 API。
"""
import pytest

from nucleus.terminal.summary_versions import (
    STATE_ACTIVE, STATE_RETRACTED, STATE_STALE, STATE_SUPERSEDED,
    SUMMARY_STATES, InMemorySummaryStore, SummaryRecord, validate_supersede,
)


def _rec(summary_id="", version=1, **kwargs):
    kwargs.setdefault("source_message_ids", ("m1", "m2"))
    return SummaryRecord(id=summary_id, session_id="s1",
                         summary_text="摘要正文", summary_version=version,
                         **kwargs)


class TestValidateSupersede:
    def test_new_without_source_rejected(self):
        old = _rec("old")
        new = _rec("new", version=2, source_message_ids=(),
                   start_turn=None, end_turn=None)
        check = validate_supersede(old, new)
        assert check.ok is False
        assert check.reason == "new_summary_without_source_cannot_supersede"

    def test_turn_range_counts_as_source(self):
        old = _rec("old")
        new = _rec("new", version=2, source_message_ids=(),
                   start_turn=0, end_turn=10)
        assert validate_supersede(old, new).ok is True

    def test_old_sources_must_be_preserved(self):
        old = _rec("old", source_message_ids=("m1", "m2"))
        new = _rec("new", version=2, source_message_ids=("m3",))
        check = validate_supersede(old, new, preserved_source_ids=("m1",))
        assert check.ok is False
        assert check.reason == "old_summary_sources_not_preserved"
        assert check.missing_source_ids == ("m2",)
        # 全部保留 → 放行
        assert validate_supersede(
            old, new, preserved_source_ids=("m1", "m2", "m3")).ok is True

    def test_version_must_increase(self):
        old = _rec("old", version=3)
        same = _rec("new", version=3)
        assert validate_supersede(old, same).reason == "version_not_increasing"
        lower = _rec("new", version=1)
        assert validate_supersede(old, lower).ok is False
        higher = _rec("new", version=4)
        assert validate_supersede(old, higher).ok is True

    def test_no_preserved_info_conservative_pass(self):
        # 未提供原文层集合时保守放行（部署方应接入校验）
        old = _rec("old", source_message_ids=("m1",))
        new = _rec("new", version=2)
        assert validate_supersede(old, new).ok is True


class TestInMemorySummaryStore:
    def test_add_and_get(self, run_async):
        store = InMemorySummaryStore()
        summary_id = run_async(store.add_summary(_rec()))
        assert summary_id.startswith("sum-")
        got = run_async(store.get_summary(summary_id))
        assert got.session_id == "s1" and got.state == STATE_ACTIVE
        assert run_async(store.get_summary("nope")) is None

    def test_active_summaries_scoped(self, run_async):
        store = InMemorySummaryStore()
        run_async(store.add_summary(_rec("a1")))
        run_async(store.add_summary(
            SummaryRecord(id="a2", session_id="s2", summary_text="别的会话")))
        actives = run_async(store.active_summaries("s1"))
        assert [r.id for r in actives] == ["a1"]

    def test_supersede_links_version_chain(self, run_async):
        store = InMemorySummaryStore()
        run_async(store.add_summary(_rec("old", version=1)))
        check = run_async(store.supersede("old", _rec("", version=2,
                                                     source_message_ids=("m1", "m2", "m3", "m4"))))
        assert check.ok is True
        old = run_async(store.get_summary("old"))
        assert old.state == STATE_SUPERSEDED          # 状态迁移而非删除
        actives = run_async(store.active_summaries("s1"))
        assert len(actives) == 1
        new = actives[0]
        assert new.supersedes_summary_id == "old"
        assert new.summary_version == 2
        assert new.id != "old"

    def test_supersede_rejected_keeps_old_active(self, run_async):
        store = InMemorySummaryStore()
        run_async(store.add_summary(_rec("old", version=1)))
        bad = _rec("", version=2, source_message_ids=(),
                   start_turn=None, end_turn=None)
        check = run_async(store.supersede("old", bad))
        assert check.ok is False
        assert run_async(store.get_summary("old")).state == STATE_ACTIVE
        assert run_async(store.active_summaries("s1"))

    def test_supersede_unknown_old(self, run_async):
        store = InMemorySummaryStore()
        check = run_async(store.supersede("ghost", _rec("", version=2)))
        assert check.ok is False and check.reason == "old_summary_not_found"

    def test_rollback_restores_target(self, run_async):
        store = InMemorySummaryStore()
        run_async(store.add_summary(_rec("v1", version=1)))
        run_async(store.supersede("v1", _rec("v2", version=2,
                                             source_message_ids=("m1", "m2", "m3", "m4"))))
        restored = run_async(store.rollback("s1", "v1"))
        assert restored.state == STATE_ACTIVE
        v2 = run_async(store.get_summary("v2"))
        assert v2.state == STATE_SUPERSEDED
        assert [r.id for r in run_async(store.active_summaries("s1"))] == ["v1"]

    def test_rollback_wrong_session(self, run_async):
        store = InMemorySummaryStore()
        run_async(store.add_summary(_rec("v1", version=1)))
        assert run_async(store.rollback("other-session", "v1")) is None

    def test_mark_stale(self, run_async):
        store = InMemorySummaryStore()
        run_async(store.add_summary(_rec("s")))
        run_async(store.mark_stale("s"))
        assert run_async(store.get_summary("s")).state == STATE_STALE
        run_async(store.mark_stale("missing"))        # 不存在 → 静默

    def test_versions_of_sorted(self, run_async):
        store = InMemorySummaryStore()
        run_async(store.add_summary(_rec("v2", version=2,
                                         source_message_ids=("m1", "m2", "m3", "m4"))))
        run_async(store.add_summary(_rec("v1", version=1)))
        versions = store.versions_of("s1")
        assert [v.summary_version for v in versions] == [1, 2]
        assert store.versions_of("empty") == []

    def test_states_vocabulary(self):
        assert SUMMARY_STATES == (STATE_ACTIVE, STATE_STALE,
                                  STATE_SUPERSEDED, STATE_RETRACTED)

    def test_record_to_dict_and_covers_turn(self):
        record = _rec("r1", start_turn=3, end_turn=10)
        d = record.to_dict()
        assert d["id"] == "r1" and d["source_message_ids"] == ["m1", "m2"]
        assert record.covers_turn(3) and record.covers_turn(10)
        assert not record.covers_turn(2) and not record.covers_turn(11)
        open_ended = _rec("r2", start_turn=None, end_turn=None)
        assert open_ended.covers_turn(999)