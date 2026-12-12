# -*- coding: utf-8 -*-
"""记忆 mining 模块单测：lifecycle / dedupe / backfill / recall_registry / tiers。

这五个模块是从 AstrBot 记忆插件抄功能逻辑进来的（memory_companion /
angel_memory / llmemory / lmem_backfill / recall_cancel），全部纯标准库、
不依赖 astrbot，本机可直接跑：

    python -m pytest tests/test_memory_minings.py -q
"""
from __future__ import annotations

import asyncio
import os
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from amo_core import memory_backfill as mb
from amo_core import memory_dedupe as md
from amo_core import memory_lifecycle as ml
from amo_core import memory_tiers as mt
from amo_core import recall_registry as rr

try:
    from amo_core.memory_ops import MemoryOpsMixin
    HAS_MEMORY_OPS = True
except Exception:  # pragma: no cover  本机没装 astrbot 时跳过 wiring 冒烟
    MemoryOpsMixin = None
    HAS_MEMORY_OPS = False


# ---------------------------------------------------------------------------
# memory_lifecycle：遗忘曲线 / 强化衰减 / open-loop / 退休候选
# ---------------------------------------------------------------------------

class TestMemoryLifecycle(unittest.TestCase):
    def test_reinforcement_halves_per_half_life(self):
        # 过一个半衰期正好乘 0.5（memory_companion 口径）。
        self.assertAlmostEqual(
            ml.compute_decayed_reinforcement(0.8, elapsed_days=30.0), 0.4, places=5)
        self.assertAlmostEqual(
            ml.compute_decayed_reinforcement(0.8, elapsed_days=60.0), 0.2, places=5)

    def test_reinforcement_bad_inputs(self):
        self.assertEqual(ml.compute_decayed_reinforcement("x", elapsed_days=1), 0.0)
        self.assertEqual(ml.compute_decayed_reinforcement(-1, elapsed_days=1), 0.0)
        self.assertEqual(ml.compute_decayed_reinforcement(0.5, elapsed_days=10**9), 0.0)

    def test_decay_factor_by_durability(self):
        # pinned 永不衰减；normal 120 天掉一半；再老也不低于 floor。
        self.assertEqual(ml.decay_factor_for("pinned", 9999), 1.0)
        self.assertAlmostEqual(ml.decay_factor_for("normal", 120.0), 0.5, places=5)
        self.assertAlmostEqual(ml.decay_factor_for("normal", 0.0), 1.0, places=5)
        self.assertGreaterEqual(ml.decay_factor_for("normal", 10**6), ml.DECAY_FLOOR)
        self.assertAlmostEqual(ml.decay_factor_for("short", 14.0), 0.5, places=5)

    def test_evaluate_lifecycle_statuses(self):
        old = time.time() - 200 * 86400
        active = ml.evaluate_lifecycle({"importance": 0.8, "created_at": old})
        self.assertTrue(active.eligible)
        self.assertLess(active.decay_factor, 0.5)  # 200 天 > 120 天半衰期
        dead = ml.evaluate_lifecycle({"importance": 0.8, "status": "superseded"})
        self.assertFalse(dead.eligible)
        pinned = ml.evaluate_lifecycle({"importance": 0.8, "durability": "pinned",
                                        "created_at": old})
        self.assertEqual(pinned.decay_factor, 1.0)

    def test_open_loop_protection_and_expiry(self):
        loop = {"memory_type": "promise", "importance": 0.9,
                "created_at": time.time() - 5 * 86400}
        self.assertTrue(ml.is_open_loop_candidate(loop))
        fresh = ml.evaluate_lifecycle(loop)
        self.assertTrue(fresh.eligible)  # 没到 TTL，不许淡出
        stale = dict(loop, created_at=time.time() - 45 * 86400)
        self.assertTrue(ml.open_loop_expired(stale))
        self.assertFalse(ml.evaluate_lifecycle(stale).eligible)
        resolved = dict(loop, metadata={"resolved_at": "2026-12-01T00:00:00+00:00"})
        self.assertTrue(ml.is_open_loop_resolved(resolved))
        self.assertTrue(ml.evaluate_lifecycle(resolved).eligible)

    def test_apply_lifecycle_score_monotonic(self):
        fresh = ml.LifecycleScore(True, "ok", 1.0, 0.5, 0.0, True)
        aged = ml.LifecycleScore(True, "ok", 0.3, 0.5, 0.0, True)
        self.assertGreater(ml.apply_lifecycle_score(1.0, fresh),
                           ml.apply_lifecycle_score(1.0, aged))
        gone = ml.LifecycleScore(False, "expired", 0.0, 0.0, 0.0)
        self.assertEqual(ml.apply_lifecycle_score(1.0, gone), 0.0)

    def test_apply_decay_to_importance(self):
        # 认不出时间 → 原样透传（fail-open）。
        self.assertEqual(ml.apply_decay_to_importance(0.8, 0), 0.8)
        self.assertEqual(ml.apply_decay_to_importance(0.8, None), 0.8)
        # 老记忆只降不升。
        old = time.time() - 300 * 86400
        decayed = ml.apply_decay_to_importance(0.8, old)
        self.assertLess(decayed, 0.8)
        self.assertGreater(decayed, 0.0)
        fresh = ml.apply_decay_to_importance(0.8, time.time())
        self.assertGreater(fresh, decayed)

    def test_retirement_candidates_flag_only(self):
        old = time.time() - 400 * 86400
        entries = [
            {"importance": 0.9, "created_at": old},                      # 候选
            {"importance": 0.9, "created_at": old, "durability": "pinned"},  # 豁免
            {"importance": 0.9, "created_at": time.time()},              # 太新
        ]
        cands = ml.retirement_candidates(entries, threshold=0.15)
        self.assertEqual(len(cands), 1)
        self.assertEqual(cands[0]["importance"], 0.9)  # 只报候选，不改条目

    def test_protected_from_retention(self):
        self.assertTrue(ml.is_protected_from_retention(durability="pinned"))
        self.assertTrue(ml.is_protected_from_retention(tags=["manual"]))
        self.assertTrue(ml.is_protected_from_retention(metadata={"keep_forever": True}))
        self.assertFalse(ml.is_protected_from_retention(durability="normal"))


# ---------------------------------------------------------------------------
# memory_dedupe：近似重复 / 跨来源去重 / 合并计划 / 召回强化
# ---------------------------------------------------------------------------

class TestMemoryDedupe(unittest.TestCase):
    def test_similarity_and_near_duplicate(self):
        self.assertEqual(md.similarity("我去吃饭了", "我去吃饭了"), 1.0)
        self.assertGreater(md.similarity("我今天去了北京", "我今天去了北京阿"), 0.8)
        self.assertTrue(md.is_near_duplicate("我今天去了北京", "我今天去了北京阿"))
        self.assertFalse(md.is_near_duplicate("我今天去了北京", "他明天坐飞机去上海"))
        # 超短文本只认全等。
        self.assertFalse(md.is_near_duplicate("嗯", "好"))
        self.assertTrue(md.is_near_duplicate("嗯", "嗯"))

    def test_fingerprint_stable(self):
        self.assertEqual(md.content_fingerprint("我去吃饭！"), md.content_fingerprint("我去吃饭"))

    def test_dedupe_messages_cross_source(self):
        base = 1000000
        src_a = [{"time": base, "sender": "u1", "text": "今天聊了回填"}]
        src_b = [{"time": base + 7, "sender": "u1", "text": "今天聊了回填"},
                 {"time": base + 60, "sender": "u2", "text": "今天聊了回填"}]
        merged = md.dedupe_messages(src_a + src_b)
        self.assertEqual(len(merged), 2)  # 同键去重，不同发送人保留
        self.assertEqual(merged[0]["sender"], "u1")

    def test_merge_action(self):
        old = {"content": "他二月回去参加相亲节目", "created_at": base_ts(1)}
        newer = {"content": "他二月回去参加相亲节目", "created_at": base_ts(2)}
        self.assertEqual(md.merge_action(old, newer), md.DUPLICATE)
        changed = {"content": "他三月回去参加相亲节目", "created_at": base_ts(2)}
        self.assertEqual(md.merge_action(old, changed), md.SUPERSEDE)
        older_again = {"content": "他三月回去参加相亲节目", "created_at": base_ts(0)}
        self.assertEqual(md.merge_action(old, older_again), md.KEEP)  # 判不清新旧不合并
        unrelated = {"content": "今天晚饭吃了火锅", "created_at": base_ts(2)}
        self.assertEqual(md.merge_action(old, unrelated), md.KEEP)

    def test_reinforce_pure_and_capped(self):
        entry = {"content": "x", "hits": 2, "importance": 0.97}
        out = md.reinforce(entry)
        self.assertEqual(out["hits"], 3)
        self.assertEqual(out["importance"], 1.0)  # 封顶
        self.assertEqual(entry["hits"], 2)  # 原条目未动
        self.assertGreater(out["last_hit_at"], 0)

    def test_dedupe_entries_merges_near_duplicates(self):
        rows = [
            {"content": "他喜欢喝冰美式咖啡", "importance": 0.5, "created_at": 100, "hits": 1},
            {"content": "他喜欢喝冰美式咖啡啊", "importance": 0.5, "created_at": 200},
            {"content": "他讨厌吃香菜", "importance": 0.5, "created_at": 300},
        ]
        out = md.dedupe_entries(rows)
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0]["hits"], 2)  # 近似重复被强化（1+1）


def base_ts(day_offset):
    return 1700000000 + day_offset * 86400


# ---------------------------------------------------------------------------
# memory_backfill：段摊平 / 时间解析 / 合并 / 分块 / 状态 / 主流程
# ---------------------------------------------------------------------------

class TestMemoryBackfill(unittest.TestCase):
    def test_segment_text(self):
        segs = [
            {"type": "text", "data": {"text": "你好"}},
            {"type": "at", "data": {"name": "多多"}},
            {"type": "image", "data": {"summary": "[图片]"}},
            {"type": "reply", "data": {}},
            {"type": "unknown_kind", "data": {"text": "不该出现"}},
        ]
        self.assertEqual(mb.segment_text(segs), "你好 @多多 [图片]")
        self.assertEqual(mb.segment_text("纯文本"), "纯文本")
        self.assertEqual(mb.segment_text(None), "")

    def test_parse_since(self):
        self.assertGreater(mb.parse_since("2026-07-01"), 0)
        self.assertEqual(mb.parse_since("2026-07-01 08:30") > 0, True)
        with self.assertRaises(ValueError):
            mb.parse_since("不是时间")

    def test_merge_sources_flattens_and_dedupes(self):
        sources = [
            [{"time": 100, "sender": "u1", "message": [{"type": "text", "data": {"text": "甲"}}]}],
            [{"time": 103, "sender": "u1", "message": [{"type": "text", "data": {"text": "甲"}}]}],
            [{"time": 200, "sender_id": "u2", "message": [{"type": "text", "data": {"text": "乙"}}]}],
        ]
        merged = mb.merge_sources(*sources)
        self.assertEqual(len(merged), 2)
        self.assertEqual(merged[0]["text"], "甲")

    def test_chunk_messages(self):
        rows = [{"i": i} for i in range(45)]
        chunks = mb.chunk_messages(rows, chunk_size=20)
        self.assertEqual([len(c) for c in chunks], [20, 20, 5])

    def test_backfill_state_kv_roundtrip(self):
        store = {}
        state = mb.BackfillState(kv_get=lambda k, d=None: store.get(k, d),
                                 kv_set=lambda k, v: store.__setitem__(k, v))
        self.assertFalse(state.is_done("g123"))
        state.mark_done("g123", {"total": 10, "ok": 9, "failed": 1, "since_text": "2026-07-01"})
        self.assertTrue(state.is_done("g123"))
        state.set_progress("g123", "写入 5/10 块")
        self.assertEqual(state.get_progress("g123"), "写入 5/10 块")
        self.assertIn(mb.BACKFILL_STATE_KEY, store)

    def test_run_backfill_flow(self):
        seen = []

        async def writer(chunk, metadata):
            seen.append((len(chunk), metadata))
            if len(seen) == 2:
                raise RuntimeError("单块失败不中断")
            return {"ok": True}

        messages = [{"time": 1700000000 + i, "sender": "u1", "text": "消息%d" % i}
                    for i in range(25)]
        store = {}
        state = mb.BackfillState(kv_get=lambda k, d=None: store.get(k, d),
                                 kv_set=lambda k, v: store.__setitem__(k, v))
        report = asyncio.run(mb.run_backfill(
            messages, writer, chunk_size=10, since_text="2026-07-01",
            source="auto", scope_id="g1", state=state))
        self.assertEqual(report["total"], 25)
        self.assertEqual(report["chunks"], 3)
        self.assertEqual(report["ok"], 2)
        self.assertEqual(report["failed"], 1)
        self.assertTrue(state.is_done("g1"))
        # 来源标记：每块都带 origin。
        self.assertTrue(all(m.get("memory_origin") == "history_backfill" for _, m in seen))
        self.assertTrue(all(m.get("backfill_scope") == "g1" for _, m in seen))

    def test_run_backfill_empty(self):
        async def writer(chunk, metadata):
            return True
        report = asyncio.run(mb.run_backfill([], writer, scope_id="g9"))
        self.assertEqual(report["total"], 0)
        self.assertEqual(report["chunks"], 0)


# ---------------------------------------------------------------------------
# recall_registry：撤回登记 / 撤销 / 过期 / 序号 / 策略
# ---------------------------------------------------------------------------

class TestRecallRegistry(unittest.TestCase):
    def setUp(self):
        self.reg = rr.RecallRegistry()

    def test_recall_gate(self):
        self.reg.note_recall("msg-1", "umo-1", operator_id="u9")
        self.assertTrue(self.reg.is_recalled("msg-1", "umo-1"))
        # 不带 umo 也能按消息 id 拦（口径不一致时宁可多拦）。
        self.assertTrue(self.reg.is_recalled("msg-1"))
        self.assertFalse(self.reg.is_recalled("msg-2", "umo-1"))
        self.assertFalse(self.reg.is_recalled(""))

    def test_undo_recall(self):
        self.reg.note_recall("msg-1", "umo-1")
        self.assertTrue(self.reg.undo_recall("msg-1", "umo-1"))
        self.assertFalse(self.reg.is_recalled("msg-1", "umo-1"))
        self.assertFalse(self.reg.undo_recall("msg-1", "umo-1"))

    def test_pending_and_response_sequence(self):
        self.reg.note_pending("m1", "umo-1", sender_id="u1")
        self.assertIsNotNone(self.reg.peek_pending("m1", "umo-1"))
        seq = self.reg.mark_response_seen("m1", "umo-1", "回复预览",
                                          response_started_at=time.time())
        self.assertEqual(seq, 1)
        self.assertTrue(self.reg.is_latest_response("umo-1", 1))
        # 同会话下一条消息的响应 → 序号推进，旧序号不再是最新（safe 策略依据）。
        self.reg.note_pending("m2", "umo-1", sender_id="u1")
        seq2 = self.reg.mark_response_seen("m2", "umo-1", "第二条",
                                           response_started_at=time.time())
        self.assertEqual(seq2, 2)
        self.assertFalse(self.reg.is_latest_response("umo-1", 1))
        self.assertTrue(self.reg.is_latest_response("umo-1", 2))
        self.assertIsNotNone(self.reg.take_pending("m1", "umo-1"))
        self.assertIsNone(self.reg.peek_pending("m1", "umo-1"))

    def test_cleanup_expired(self):
        self.reg.note_recall("old", "umo-1")
        self.reg.note_pending("old2", "umo-1")
        past = time.monotonic() - 10**6
        with self.reg._lock:
            self.reg._recalled[self.reg.compose_key("umo-1", "old")].timestamp = past
            self.reg._pending[self.reg.compose_key("umo-1", "old2")].timestamp = past
        self.assertEqual(self.reg.cleanup_expired(300.0), 2)
        self.assertEqual(self.reg.counts(), (0, 0))

    def test_stats_and_policy(self):
        self.reg.note_recall("m", "umo-1")
        stats = self.reg.stats()
        self.assertEqual(stats["recalls_detected"], 1)
        self.assertEqual(stats["recalled"], 1)
        self.assertEqual(rr.normalize_policy("safe"), "safe")
        self.assertEqual(rr.normalize_policy("乱写", "off"), "off")
        self.assertTrue(rr.is_uuid_like("d41d8cd98f00b204e9800998ecf8427e"))
        self.assertFalse(rr.is_uuid_like("12345"))

    def test_module_singleton(self):
        reg = rr.get_registry()
        self.assertIs(reg, rr.get_registry())
        fresh = rr.reset_registry()
        self.assertIsNot(fresh, reg)
        self.assertEqual(fresh.counts(), (0, 0))


# ---------------------------------------------------------------------------
# memory_tiers：分层定档 / 归档豁免 / 摘要链
# ---------------------------------------------------------------------------

class TestMemoryTiers(unittest.TestCase):
    def test_commitment_imprint(self):
        tier = mt.classify_tier("我保证不会离开你，永远陪着你，说好了就不忘")
        self.assertEqual(tier, mt.TIER_IMPRINT)

    def test_single_marker_not_imprint(self):
        # S 系列教训：单命中不钉死。
        self.assertNotEqual(mt.classify_tier("今晚抱我睡"), mt.TIER_IMPRINT)

    def test_milestone_with_strong_type(self):
        tier = mt.classify_tier("第一次一起看日出", memory_type="manual_memory")
        self.assertEqual(tier, mt.TIER_IMPRINT)

    def test_group_summary_capped(self):
        tier = mt.classify_tier("我保证永远陪着你", memory_type="conversation_summary",
                                scope="group")
        self.assertEqual(tier, mt.TIER_IMPORTANT)

    def test_llm_tier_guards(self):
        meta = {"llm_memory_tier": "imprint", "evidence_gate_passed": False}
        self.assertEqual(mt.classify_tier("随便什么", metadata=meta), mt.TIER_NORMAL)
        meta = {"llm_memory_tier": "imprint"}
        self.assertEqual(mt.classify_tier("随便什么", metadata=meta, confidence=0.5),
                         mt.TIER_IMPORTANT)

    def test_manual_tier_not_downgraded(self):
        meta = {"memory_tier": "imprint", "memory_tier_manual": True}
        self.assertEqual(mt.classify_tier("今天吃了什么", metadata=meta), mt.TIER_IMPRINT)

    def test_daily_text_normal(self):
        self.assertEqual(mt.classify_tier("今天午饭吃了番茄鸡蛋面"), mt.TIER_NORMAL)

    def test_durability_and_rank(self):
        self.assertEqual(mt.durability_for_tier("imprint"), "pinned")
        self.assertEqual(mt.durability_for_tier("important"), "durable")
        self.assertGreater(mt.tier_rank("imprint"), mt.tier_rank("normal"))
        self.assertEqual(mt.tier_of({"metadata": {"memory_tier": "important"}}), "important")
        self.assertEqual(mt.tier_of({"durability": "pinned"}), "imprint")

    def test_protected_from_retention(self):
        self.assertTrue(mt.is_protected_from_retention(tags=["keep"]))
        self.assertTrue(mt.is_protected_from_retention(metadata={"memory_tier": "imprint"}))
        self.assertFalse(mt.is_protected_from_retention(durability="normal"))

    def test_apply_tier_to_entry_only_upgrades(self):
        entry = {"content": "今天天气不错", "metadata": {"memory_tier": "important"}}
        final = mt.apply_tier_to_entry(entry)
        self.assertEqual(final, "important")  # 自动判定更低也不拉下来
        self.assertEqual(entry["durability"], "durable")
        entry2 = {"content": "我保证永远陪着你"}
        self.assertEqual(mt.apply_tier_to_entry(entry2), "imprint")
        self.assertEqual(entry2["metadata"]["memory_tier"], "imprint")

    def test_summary_chain(self):
        store = {}
        chain = mt.SummaryChain(kv_get=lambda k, d=None: store.get(k, d),
                                kv_set=lambda k, v: store.__setitem__(k, v))
        rec = chain.append("今天聊了很多", ["mem-1", "mem-2"], kind="daily_digest")
        self.assertTrue(rec["id"])
        self.assertEqual(chain.chain_for("mem-1")[0]["text"], "今天聊了很多")
        self.assertEqual(chain.chain_for("mem-3"), [])
        self.assertEqual(len(chain.recent(5)), 1)
        # interval_elapsed：首条发生时间到点没有。
        self.assertFalse(mt.SummaryChain.interval_elapsed(time.time(), 30))
        self.assertTrue(mt.SummaryChain.interval_elapsed(time.time() - 3600, 30))
        self.assertFalse(mt.SummaryChain.interval_elapsed(None, 30))


# ---------------------------------------------------------------------------
# wiring 冒烟：memory_ops 的三处钩子（有 astrbot 才跑得动真实导入）
# ---------------------------------------------------------------------------

class TestWiringSmoke(unittest.TestCase):
    def test_normalize_memories_applies_decay(self):
        if not HAS_MEMORY_OPS:
            self.skipTest("astrbot 未安装，跳过 memory_ops 真实导入")
        old = time.time() - 300 * 86400
        rows = [
            {"content": "老记忆", "importance": 0.9, "created_at": old},
            {"content": "新记忆", "importance": 0.9, "created_at": time.time()},
            {"content": "没时间", "importance": 0.9},
        ]
        items = MemoryOpsMixin._normalize_memories(object(), rows)
        self.assertLess(items[0]["importance"], items[1]["importance"])
        self.assertEqual(items[2]["importance"], 0.9)  # 认不出时间原样透传

    def test_hooks_present_in_source(self):
        # 不依赖 astrbot：直接查源码，钩子被误删时报警。
        path = os.path.join(ROOT, "amo_core", "memory_ops.py")
        with open(path, "r", encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn("recall_registry", src)
        self.assertIn("apply_decay_to_importance", src)
        self.assertIn('return {"ok": False, "reason": "recalled"}', src)


if __name__ == "__main__":
    unittest.main(verbosity=2)