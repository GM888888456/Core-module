# -*- coding: utf-8 -*-
"""memory_tiers 测试：三档判定（词表/人工档护栏/LLM 档护栏/群聊封顶）、
只升不降的写入漏斗、归档豁免、摘要链。

断言基于 src/nucleus/terminal/memory_tiers.py 真实 API。
"""
import time

import pytest

from nucleus.terminal import memory_tiers as mt


class TestMarkerHits:
    def test_counts_distinct_markers_longest_first(self):
        assert mt.marker_hits("我们上床的事", mt.INTIMATE_MARKERS) >= 1
        # 命中过的片段不再重复计分
        assert mt.marker_hits("我答应你", mt.COMMITMENT_MARKERS) == 1
        assert mt.marker_hits("", mt.COMMITMENT_MARKERS) == 0
        assert mt.marker_hits("完全无关的话", mt.INTIMATE_MARKERS) == 0

    def test_compact(self):
        assert mt.compact("  内容  ") == "内容"
        assert mt.compact(None) == ""
        assert mt.compact("abcdefgh", 3) == "abc"


class TestClassifyTier:
    def test_manual_durability_maps_to_tier(self):
        assert mt.classify_tier("任意内容", durability="pinned") == mt.TIER_IMPRINT
        assert mt.classify_tier("任意内容", durability="durable") == mt.TIER_IMPORTANT
        assert mt.classify_tier("任意内容", durability="normal") == mt.TIER_NORMAL

    def test_protected_tags_imprint(self):
        for tag in ("manual", "PROTECTED", " keep ", "no_decay"):
            assert mt.classify_tier("内容", tags=[tag]) == mt.TIER_IMPRINT

    def test_manual_tier_not_overridable(self):
        # 人工标档（S10）：内容再普通也不降档
        content = "今天吃了什么"
        meta = {"memory_tier": "important", "memory_tier_manual": True}
        assert mt.classify_tier(content, metadata=meta) == mt.TIER_IMPORTANT
        meta_panel = {"memory_tier": "imprint", "managed_by": "memory_panel"}
        assert mt.classify_tier(content, metadata=meta_panel) == mt.TIER_IMPRINT
        meta_core = {"memory_tier": "important"}
        assert mt.classify_tier(content, memory_type="core_memory",
                                metadata=meta_core) == mt.TIER_IMPORTANT

    def test_auto_tier_recomputed_when_not_manual(self):
        # 自动档不是人工档：内容变了就重算（不被旧记录钉死）
        meta = {"memory_tier": "imprint"}   # 无 manual 标记
        assert mt.classify_tier("今天吃了什么", metadata=meta) == mt.TIER_NORMAL

    def test_hybrid_regex_demoted_forces_normal(self):
        meta = {"hybrid_regex_demoted": True, "memory_tier": "imprint",
                "memory_tier_manual": False}
        assert mt.classify_tier("我答应你", memory_type="manual_memory",
                                metadata=meta) == mt.TIER_NORMAL

    def test_single_intimate_marker_does_not_imprint(self):
        # S9 护栏：单命中不钉死
        assert mt.classify_tier("我们上床聊了聊天") == mt.TIER_NORMAL

    def test_two_intimate_markers_imprint(self):
        assert mt.classify_tier("我们上床，还有床事") == mt.TIER_IMPRINT

    def test_intimate_plus_commitment_imprints(self):
        assert mt.classify_tier("上床之后我答应你") == mt.TIER_IMPRINT

    def test_commitment_counts(self):
        assert mt.classify_tier("我答应你，我保证") == mt.TIER_IMPORTANT   # 2 个
        assert mt.classify_tier("我答应你，我保证，我发誓") == mt.TIER_IMPRINT  # 3 个

    def test_milestone_with_strong_type_imprints(self):
        assert mt.classify_tier("我们的第一次见面",
                                memory_type="manual_memory") == mt.TIER_IMPRINT
        # 单里程碑不算数
        assert mt.classify_tier("我们的第一次见面") == mt.TIER_NORMAL

    def test_conflict_with_strong_type_imprints(self):
        assert mt.classify_tier("那天吵架，我很委屈，还哭了",
                                memory_type="assertion") == mt.TIER_IMPRINT

    def test_group_summary_capped_at_important(self):
        content = "我答应你，我保证，我发誓"   # 本应 imprint
        capped = mt.classify_tier(content, scope="group",
                                  memory_type="conversation_summary")
        assert capped == mt.TIER_IMPORTANT      # 群聊摘要封顶 important
        uncapped = mt.classify_tier(content, scope="private",
                                    memory_type="conversation_summary")
        assert uncapped == mt.TIER_IMPRINT

    def test_llm_tier_evidence_gate(self):
        base = {"llm_memory_tier": "imprint"}
        assert mt.classify_tier("内容", metadata=base, confidence=0.9) \
            == mt.TIER_IMPRINT
        # 置信度不足 → 封顶 important
        assert mt.classify_tier("内容", metadata=base, confidence=0.5) \
            == mt.TIER_IMPORTANT
        # 群聊 + imprint → important
        assert mt.classify_tier("内容", scope="group", metadata=base,
                                confidence=0.9) == mt.TIER_IMPORTANT
        # 证据门禁未过 / 降级摘要 → normal
        assert mt.classify_tier("内容", metadata=dict(base, degraded_summary=True),
                                confidence=0.9) == mt.TIER_NORMAL
        assert mt.classify_tier("内容",
                                metadata=dict(base, evidence_gate_passed=False),
                                confidence=0.9) == mt.TIER_NORMAL
        assert mt.classify_tier("内容", metadata=base, confidence=0.9,
                                summary_quality="poor") == mt.TIER_NORMAL

    def test_empty_content_normal(self):
        assert mt.classify_tier("") == mt.TIER_NORMAL
        assert mt.classify_tier(None) == mt.TIER_NORMAL


class TestTierHelpers:
    def test_durability_for_tier(self):
        assert mt.durability_for_tier("imprint") == "pinned"
        assert mt.durability_for_tier("important") == "durable"
        assert mt.durability_for_tier("normal") == "normal"
        assert mt.durability_for_tier("乱写") == "normal"

    def test_tier_rank_order(self):
        assert mt.tier_rank("normal") < mt.tier_rank("important") < mt.tier_rank("imprint")
        assert mt.tier_rank("unknown") == mt.tier_rank("normal")

    def test_tier_of_reads_metadata_or_durability(self):
        assert mt.tier_of({"metadata": {"memory_tier": "imprint"}}) == "imprint"
        # metadata 是 JSON 字符串也认
        assert mt.tier_of({"metadata": '{"memory_tier": "important"}'}) == "important"
        assert mt.tier_of({"durability": "pinned"}) == "imprint"
        assert mt.tier_of({"durability": "durable"}) == "important"
        assert mt.tier_of({"durability": "short"}) == "normal"
        assert mt.tier_of({}) == "normal"
        assert mt.tier_of("not-a-mapping") == "normal"

    def test_is_protected_from_retention(self):
        assert mt.is_protected_from_retention(durability="pinned")
        assert mt.is_protected_from_retention(durability="durable")
        assert mt.is_protected_from_retention(tags=["manual"])
        assert mt.is_protected_from_retention(metadata={"memory_tier": "imprint"})
        assert mt.is_protected_from_retention(metadata={"keep_forever": True})
        assert not mt.is_protected_from_retention()
        assert not mt.is_protected_from_retention(durability="normal",
                                                  tags=["daily"])


class TestApplyTierToEntry:
    def test_classifies_and_writes_back(self):
        entry = {"content": "我答应你，我保证"}
        tier = mt.apply_tier_to_entry(entry)
        assert tier == "important"
        assert entry["metadata"]["memory_tier"] == "important"
        assert entry["durability"] == "durable"

    def test_only_upgrades_never_downgrades(self):
        entry = {"content": "普通聊天",
                 "metadata": {"memory_tier": "imprint",
                              "memory_tier_manual": True}}
        tier = mt.apply_tier_to_entry(entry)
        assert tier == "imprint"                     # 人工高档不被拉下来
        assert entry["durability"] == "pinned"

    def test_non_dict_entry_normal(self):
        assert mt.apply_tier_to_entry("not-a-dict") == "normal"


class TestSummaryChain:
    def test_append_and_chain_lookup(self):
        chain = mt.SummaryChain()
        rec = chain.append("今天的摘要", ["m-1", "m-2"], summary_id="s-1")
        assert rec["id"] == "s-1"
        assert rec["parents"] == ["m-1", "m-2"]
        assert rec["kind"] == "daily_digest"
        assert chain.chain_for("m-1") == [rec]
        assert chain.chain_for("m-unknown") == []
        assert chain.chain_for("") == []
        assert [r["id"] for r in chain.recent(10)] == ["s-1"]

    def test_empty_text_returns_empty(self):
        assert mt.SummaryChain().append("   ", ["m-1"]) == {}

    def test_kv_injection_roundtrip(self):
        store = {}
        chain = mt.SummaryChain(
            kv_get=lambda key, default: store.get(key, default),
            kv_set=lambda key, rows: store.__setitem__(key, rows),
        )
        chain.append("摘要甲", ["m-1"], summary_id="s-kv")
        assert "mem_summary_chain" in store
        assert chain.chain_for("m-1")[0]["id"] == "s-kv"
        # 另一个实例经同一 kv 也能回查
        other = mt.SummaryChain(
            kv_get=lambda key, default: store.get(key, default),
            kv_set=lambda key, rows: store.__setitem__(key, rows),
        )
        assert other.chain_for("m-1")[0]["id"] == "s-kv"

    def test_chain_cap_fifo(self):
        chain = mt.SummaryChain()
        for i in range(mt.SUMMARY_CHAIN_CAP + 5):
            chain.append("摘要%d" % i, ["m-%d" % i], summary_id="s-%d" % i)
        rows = chain.recent(1000)
        assert len(rows) == mt.SUMMARY_CHAIN_CAP      # 最老的被挤掉
        kept_ids = {r["id"] for r in rows}
        assert "s-0" not in kept_ids and "s-4" not in kept_ids
        assert "s-%d" % (mt.SUMMARY_CHAIN_CAP + 4) in kept_ids

    def test_interval_elapsed(self):
        now = time.time()
        assert mt.SummaryChain.interval_elapsed(now - 3600, 30, now=now) is True
        assert mt.SummaryChain.interval_elapsed(now - 60, 30, now=now) is False
        assert mt.SummaryChain.interval_elapsed(None, 30, now=now) is False
        assert mt.SummaryChain.interval_elapsed(now + 3600, 30,
                                                now=now) is False  # 未来时间
        # ISO 字符串也认
        iso = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now - 7200))
        assert mt.SummaryChain.interval_elapsed(iso, 30, now=now) is True