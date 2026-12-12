# -*- coding: utf-8 -*-
"""Memory State v2 测试。

事实 → Resolver → 当前状态 → 历史；计划/模糊/事件/弱证据各有明确落点。
历史记忆不再用关键词过滤，superseded 仍然可以按相关性召回。
"""
import asyncio
import os
import sqlite3
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "mem"))

from amo_core import memory_state as ms  # noqa: E402
from amo_core.memory_fact_resolver import (  # noqa: E402
    CONFLICT, EVIDENCE, NEW_EVENT, NOOP, UPDATE, resolve,
)


class FakeDB:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        self.kv = {}
        ms.ensure_state_schema(self.conn)

    def kv_get(self, key, default=None):
        return self.kv.get(key, default)

    def kv_set(self, key, value):
        self.kv[key] = value

    def get_profile(self, uid):
        relation = "普通" if uid == "u2" else "相恋"
        return {"uid": uid, "name": "他", "relation": relation,
                "private_umo": "private:1"}

    def active_profiles(self, since, limit=5):
        return []


class FakeLLM:
    def __init__(self, replies=None):
        self.replies = list(replies or [])
        self.calls = []

    async def extract_state_changes(self, umo, current_state, lines, today=""):
        self.calls.append({"current": list(current_state or []),
                           "lines": list(lines or []), "today": today})
        return self.replies.pop(0) if self.replies else []


class FakeEvent:
    def __init__(self, private=True, umo="private:1"):
        self._private = private
        self.unified_msg_origin = umo

    def is_private_chat(self):
        return self._private


class FakePlugin(ms.MemoryStateMixin):
    def __init__(self, replies=None, memories=None):
        self.db = FakeDB()
        self.llm = FakeLLM(replies)
        self.memories = list(memories or [])
        self.data_calls = []
        self.scheduled = []
        self.events = []

    def cfg_bool(self, key, default=None):
        return True

    def _spawn(self, coro):
        self.scheduled.append(coro)

    async def _recent_by_uid(self, uid, limit=20, umo=""):
        return []

    async def _data_call(self, name, *args, **kwargs):
        self.data_calls.append((name, args))
        if name == "list_memories":
            return self.memories
        if name == "mark_superseded":
            return True
        return None

    async def _write_memory_checked(self, uid, content, kind="fact", tier=1,
                                    scope="private", group_id=""):
        self.events.append({"uid": uid, "content": content, "kind": kind, "tier": tier})
        return True

    def _data_bot_id(self):
        return "bot"

    def _is_admin(self, event):
        return False


def run(coro):
    return asyncio.run(coro)


def fact(value, label="", decision="update", strength=0.9, temporal=0.95,
         confidence=0.9, topic="employment", slot="status", **extra):
    item = {
        "topic": topic, "slot": slot, "value": value,
        "label": label or value, "confidence": confidence,
        "decision": decision, "strength": strength,
        "temporal_certainty": temporal, "evidence": "test",
    }
    item.update(extra)
    return item


def apply(plugin, facts, now=1_800_000_000, uid="u1"):
    return run(plugin._state_apply(uid, facts, now=now))


def store(plugin):
    return plugin._state_store()


# ---------------------------------------------------------------- Resolver

def test_resolver_four_actions():
    current = {"value": "employed", "status": "employed"}
    assert resolve({"decision": "update", "value": "employed"}, current) == NOOP
    assert resolve({"decision": "update", "value": "unemployed", "strength": 0.9,
                    "temporal_certainty": 0.95}, current) == UPDATE
    assert resolve({"decision": "event", "value": "面试"}, current) == NEW_EVENT
    assert resolve({"decision": "conflict", "value": "unemployed"}, current) == CONFLICT
    assert resolve({"decision": "evidence", "value": "employed"}, current) == EVIDENCE


def test_superseded_recall_policy_is_relevance_not_deletion():
    from mem_store_util import _historical_intent, _superseded_weight
    assert _historical_intent("我之前找工作的经历怎么样")
    assert _historical_intent("上次面试是什么时候")
    assert not _historical_intent("今天上班好累")
    assert _superseded_weight("之前找工作") == 0.85
    assert _superseded_weight("今天上班") == 0.35


def test_no_filter_api_exists():
    assert not hasattr(ms, "filter_memories")


# ---------------------------------------------------------------- 状态覆盖

def test_update_creates_current_and_history():
    plugin = FakePlugin()
    apply(plugin, [fact("interviewing", "面试中", evidence="我准备去面试")])
    apply(plugin, [fact("employed", "已入职", evidence="我已经进公司了")])
    row = store(plugin).get("u1", "employment", "status")
    assert row["value"] == "employed"
    assert row["previous_value"] == "interviewing"
    hist = store(plugin).history("u1")
    assert hist and hist[0]["old_value"] == "interviewing"
    assert hist[0]["new_value"] == "employed"
    assert hist[0]["valid_to"] > 0


def test_noop_refreshes_time_without_history():
    plugin = FakePlugin()
    apply(plugin, [fact("employed")], now=1000)
    first = store(plugin).get("u1", "employment", "status")["last_seen_at"]
    out = apply(plugin, [fact("employed")], now=2000)
    assert out["actions"].get("noop") == 1
    assert store(plugin).get("u1", "employment", "status")["last_seen_at"] == 2000
    assert first == 1000
    assert store(plugin).history("u1") == []


def test_explicit_update_overrides():
    plugin = FakePlugin()
    apply(plugin, [fact("employed", evidence="在职")], now=1000)
    out = apply(plugin, [fact("unemployed", "离职", strength=0.85,
                              evidence="我辞职了")], now=2000)
    assert out["changes"]
    assert store(plugin).get("u1", "employment", "status")["value"] == "unemployed"
    assert store(plugin).history("u1")[0]["old_value"] == "employed"


def test_low_score_is_conflict_not_override():
    plugin = FakePlugin()
    apply(plugin, [fact("employed", evidence="在职")], now=1000)
    out = apply(plugin, [fact("unemployed", "可能离职", decision="update",
                              strength=0.25, temporal=0.4,
                              evidence="我可能不干了")], now=2000)
    assert out["actions"].get("conflict") == 1
    assert store(plugin).get("u1", "employment", "status")["value"] == "employed"
    possible = store(plugin).get("u1", "employment", "possible_change")
    assert possible and possible["value"] == "unemployed"
    assert possible["status"] == "possible"


def test_explicit_update_clears_possible_change():
    plugin = FakePlugin()
    apply(plugin, [fact("employed", evidence="在职")], now=1000)
    apply(plugin, [fact("unemployed", "可能离职", decision="conflict",
                        evidence="我可能不干了")], now=2000)
    assert store(plugin).get("u1", "employment", "possible_change")
    apply(plugin, [fact("unemployed", "已离职", strength=0.9,
                        evidence="我已经辞职了")], now=3000)
    assert store(plugin).get("u1", "employment", "status")["value"] == "unemployed"
    assert store(plugin).get("u1", "employment", "possible_change") is None


def test_future_employment_fact_is_conflict_not_current():
    plugin = FakePlugin()
    apply(plugin, [fact("employed", evidence="在职")], now=1000)
    apply(plugin, [fact("unemployed", "下个月离职", evidence="下个月准备离职",
                        valid_from="2026-12-20")], now=1000)
    assert store(plugin).get("u1", "employment", "status")["value"] == "employed"


# ---------------------------------------------------------------- 计划/事件

def test_plan_goes_to_schedule_not_employment():
    plugin = FakePlugin()
    apply(plugin, [fact("employed", evidence="在职")], now=1000)
    apply(plugin, [fact("interview", "明天面试", topic="schedule", slot="today",
                        validity="temporary", expires_in_hours=48,
                        evidence="明天去面试", valid_from="2026-12-02",
                        valid_to="2026-12-02")], now=1000)
    assert store(plugin).get("u1", "employment", "status")["value"] == "employed"
    schedule = store(plugin).get("u1", "schedule", "today")
    assert schedule and schedule["value"] == "interview"


def test_event_does_not_touch_current_state():
    plugin = FakePlugin()
    apply(plugin, [fact("employed", evidence="在职")], now=1000)
    out = apply(plugin, [fact("参加A公司面试", "参加A公司面试", topic="event",
                              slot="interview", decision="event",
                              valid_from="2026-11-20", evidence="上周参加面试")],
                now=2000)
    assert out["actions"].get("new_event") == 1
    assert store(plugin).get("u1", "employment", "status")["value"] == "employed"
    assert plugin.events and "2026-11-20" in plugin.events[-1]["content"]
    assert plugin.events[-1]["kind"] == "history_event"


def test_history_is_not_keyword_filtered_or_marked_superseded():
    plugin = FakePlugin(memories=[{"id": 1, "content": "他正在面试",
                                   "kind": "event", "status": "active"}])
    apply(plugin, [fact("employed", evidence="我已经进公司了")], now=2000)
    assert not [args for name, args in plugin.data_calls if name == "mark_superseded"]


# ---------------------------------------------------------------- 弱证据

def test_weak_evidence_accumulates_to_update():
    plugin = FakePlugin()
    weak = [fact("employed", "上班", decision="evidence", strength=0.6,
                 temporal=0.6, evidence_count=1)]
    apply(plugin, weak, now=1000)
    apply(plugin, weak, now=1100)
    assert store(plugin).get("u1", "employment", "status") is None
    out = apply(plugin, weak, now=1200)
    assert out["changes"]
    assert store(plugin).get("u1", "employment", "status")["value"] == "employed"
    assert store(plugin).get("u1", "employment", "status")["source"] == "accumulated"


def test_weak_evidence_window_resets():
    plugin = FakePlugin()
    weak = [fact("employed", "上班", decision="evidence", strength=0.6,
                 temporal=0.6, evidence_count=1)]
    apply(plugin, weak, now=1000)
    apply(plugin, weak, now=1100)
    apply(plugin, weak, now=1000 + 25 * 3600)
    assert store(plugin).get("u1", "employment", "status") is None


# ---------------------------------------------------------------- 时间/渲染

def test_absolute_time_conversion():
    f = ms.normalize_update(fact("interview", "面试", topic="schedule",
                                 slot="today", valid_from="2026-12-02",
                                 valid_to="2026-12-02"))
    assert f["valid_from"] > 0
    assert f["valid_to"] >= f["valid_from"]
    from datetime import datetime, timedelta, timezone
    assert datetime.fromtimestamp(
        f["valid_from"], timezone(timedelta(hours=8))).strftime("%Y-%m-%d") == "2026-12-02"


def test_schedule_plan_expires_after_its_date():
    plugin = FakePlugin()
    apply(plugin, [fact("interview", "面试", topic="schedule", slot="today",
                        valid_from="2026-12-02", valid_to="2026-12-02")],
          now=1796140800)
    row = store(plugin).get("u1", "schedule", "today")
    assert row["validity"] == "temporary"
    assert row["expires_at"] > 1796140800


def test_current_state_renders_structured_and_short():
    plugin = FakePlugin()
    apply(plugin, [fact("employed", evidence="在职"),
                   fact("金华", "金华", topic="location", slot="current")], now=1000)
    text = ms.render_state(store(plugin), "u1", now=1000)
    assert text.startswith("[CURRENT_STATE]")
    assert "工作状态：employed" in text
    assert "位置：金华" in text
    assert "当前状态优先于已失效状态" in text
    assert "不要问" not in text
    assert len(text) < 320


def test_possible_change_renders_as_pending():
    plugin = FakePlugin()
    apply(plugin, [fact("employed", evidence="在职")], now=1000)
    apply(plugin, [fact("unemployed", "可能离职", decision="conflict",
                        evidence="我可能不干了")], now=1000)
    text = ms.render_state(store(plugin), "u1", now=1000)
    assert "待确认" in text


# ---------------------------------------------------------------- 消息门控

def test_sync_gate_only_for_explicit_change():
    plugin = FakePlugin()
    assert plugin._state_note("u1", "我已经辞职了", FakeEvent(private=True)) is True
    assert plugin._state_note("u1", "我已经进公司了", FakeEvent(private=True)) is True
    assert plugin._state_note("u1", "我今天在公司食堂吃饭",
                              FakeEvent(private=True)) is False
    assert plugin._state_note("u1", "面试有消息了吗",
                              FakeEvent(private=True)) is None
    for coro in plugin.scheduled:
        coro.close()


def test_state_note_strong_signal_backgrounds_not_sync():
    plugin = FakePlugin()
    assert plugin._state_note("u1", "我明天去面试", FakeEvent(private=True)) is False
    assert plugin.scheduled                 # 强信号也走后台，不同步
    for coro in plugin.scheduled:
        coro.close()


def test_state_note_skips_group_stranger():
    plugin = FakePlugin()
    assert plugin._state_note("u2", "我今天入职了",
                              FakeEvent(private=False)) is None
    assert not plugin.scheduled


# ---------------------------------------------------------------- 多消息指代

def test_refresh_sees_recent_four_user_lines_and_today():
    plugin = FakePlugin(replies=[[fact("employed", "已入职",
                                       evidence="我已经进去了")]])
    lines = ["[他] 今天正式入职了", "[他] 第一顿饭就在公司食堂",
             "[他] 感觉还不错", "[他] 我已经进去了"]
    out = run(plugin._state_refresh("u1", "private:1", lines=lines,
                                    reason="test", force=True))
    assert out["changes"] == 1
    call = plugin.llm.calls[0]
    assert len(call["lines"]) == 4
    assert call["today"]
    assert store(plugin).get("u1", "employment", "status")["value"] == "employed"


def test_state_refresh_failure_does_not_raise():
    class BrokenLLM(FakeLLM):
        async def extract_state_changes(self, *args, **kwargs):
            raise RuntimeError("429")

    plugin = FakePlugin()
    plugin.llm = BrokenLLM()
    out = run(plugin._state_refresh("u1", "private:1",
                                    lines=["[他] 我已经入职了"],
                                    reason="test", force=True))
    assert out == {}
    assert store(plugin).get("u1", "employment", "status") is None
