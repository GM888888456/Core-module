# -*- coding: utf-8 -*-
"""context_budget_policy 测试：Provider 画像/预留、十路动态分配、
去重→压缩→调整检索→按优先级取舍四级升级阶梯、用量记录、策略注册表。

断言基于 src/nucleus/terminal/context_budget_policy.py 真实 API。
"""
from dataclasses import dataclass

import pytest

from nucleus.terminal import context_budget_policy as cbp


@dataclass(frozen=True)
class _Item:
    """BudgetItem 协议的最小鸭子实现（字段与 ContextItem 对齐）。"""
    lane: str
    content: str
    tokens: int = 0
    score: float = 0.0
    priority: int = 5
    source_id: str = ""


class TestProviderProfile:
    def test_usable_input_tokens(self):
        profile = cbp.ProviderProfile(context_window=8192, output_reserve=1024,
                                      tool_reserve=512, system_reserve=256)
        assert profile.usable_input_tokens == 6400

    def test_usable_never_negative(self):
        profile = cbp.ProviderProfile(context_window=100, output_reserve=1024)
        assert profile.usable_input_tokens == 0

    def test_to_dict(self):
        d = cbp.ProviderProfile(provider_id="p", model_id="m").to_dict()
        assert d["usable_input_tokens"] > 0
        assert d["provider_id"] == "p"


class TestDynamicTokenBudgetAllocation:
    def test_allocate_within_usable_all_lanes(self):
        budget = cbp.DynamicTokenBudget()
        alloc = budget.allocate(task_type="chat")
        assert set(alloc) == set(cbp.CONTEXT_LANES)
        assert len(alloc) == 10
        assert sum(alloc.values()) <= budget.default_profile.usable_input_tokens
        # chat：最近消息窗口最大
        assert max(alloc, key=alloc.get) == cbp.LANE_RECENT_MESSAGES

    def test_allocate_task_type_changes_weights(self):
        budget = cbp.DynamicTokenBudget()
        chat = budget.allocate(task_type="chat")
        task = budget.allocate(task_type="task")
        retrieval = budget.allocate(task_type="retrieval")
        summary = budget.allocate(task_type="summary")
        assert max(chat, key=chat.get) == cbp.LANE_RECENT_MESSAGES
        assert max(retrieval, key=retrieval.get) == cbp.LANE_TOPIC_HISTORY
        assert max(summary, key=summary.get) == cbp.LANE_SUMMARIES
        assert task[cbp.LANE_TASK_HISTORY] > chat[cbp.LANE_TASK_HISTORY]

    def test_unknown_task_type_falls_back_to_even_split(self):
        budget = cbp.DynamicTokenBudget()
        weights = budget.resolve_task_weights("没听过的任务")
        assert set(weights) == set(cbp.CONTEXT_LANES)
        assert len(set(weights.values())) == 1          # 均分兜底
        assert weights[cbp.LANE_SYSTEM_RULES] == pytest.approx(0.1)

    def test_registered_strategy_overrides(self):
        strategies = cbp.StrategyRegistry()
        big = cbp.ProviderProfile(context_window=32768, output_reserve=2048)
        strategies.register("m-big", profile=big)
        strategies.register("weird_task", task_profile=cbp.TaskBudgetProfile(
            task_type="weird_task", lane_weights={cbp.LANE_TOPIC_HISTORY: 0.9}))
        budget = cbp.DynamicTokenBudget(strategies=strategies)
        assert budget.resolve_profile("prov", "m-big") is big
        assert budget.resolve_profile("prov", "m-none") is budget.default_profile
        weights = budget.resolve_task_weights("weird_task")
        assert weights[cbp.LANE_TOPIC_HISTORY] == 0.9
        alloc = budget.allocate(budget.resolve_profile("prov", "m-big"))
        assert sum(alloc.values()) <= big.usable_input_tokens


class TestDedupe:
    def test_near_duplicate_keeps_higher_priority(self):
        budget = cbp.DynamicTokenBudget()
        items = [
            _Item(lane="a", content="今天 天气 不错。", priority=5, source_id="x1"),
            _Item(lane="a", content="今天天气不错", priority=2, source_id="x2"),
        ]
        kept, dropped = budget.dedupe(items)
        assert [i.source_id for i in kept] == ["x2"]    # 优先级数值小者留
        # 现状行为（见交付报告）：被替换掉的一方不进 dropped，
        # 既不在 kept 也不在 dropped——manifest 会漏记这条省略。
        assert dropped == []

    def test_same_priority_keeps_higher_score(self):
        budget = cbp.DynamicTokenBudget()
        items = [
            _Item(lane="a", content="同一句话", priority=3, score=0.2, source_id="lo"),
            _Item(lane="a", content="同一句话！", priority=3, score=0.9, source_id="hi"),
        ]
        kept, _dropped = budget.dedupe(items)
        assert [i.source_id for i in kept] == ["hi"]

    def test_empty_content_dropped(self):
        budget = cbp.DynamicTokenBudget()
        kept, dropped = budget.dedupe([_Item(lane="a", content="   ")])
        assert kept == [] and len(dropped) == 1


class TestCompress:
    def test_compress_truncates_at_line_boundary(self):
        budget = cbp.DynamicTokenBudget()
        lines = "\n".join("line%02d %s" % (i, "x" * 30) for i in range(10))
        item = _Item(lane="recent_messages", content=lines, tokens=1000,
                     priority=3, source_id="big")
        kept, actions = budget.compress([item], {"recent_messages": 80})
        assert actions == ["compressed:recent_messages"]
        assert len(kept) == 1
        compressed = kept[0]
        assert compressed.content.endswith("…")
        assert compressed.tokens <= 80
        assert "line00" in compressed.content
        assert "line09" not in compressed.content       # 切在行边界，不留半条

    def test_compress_drops_item_when_remainder_too_small(self):
        budget = cbp.DynamicTokenBudget()
        item = _Item(lane="a", content="一段很长的内容" * 20, tokens=500,
                     priority=1, source_id="x")
        kept, actions = budget.compress([item], {"a": 10})   # 剩余 < 24 → 整条放弃
        assert kept == [] and actions == []

    def test_compress_leaves_within_budget_untouched(self):
        budget = cbp.DynamicTokenBudget()
        item = _Item(lane="a", content="短内容", tokens=5, priority=1,
                     source_id="x")
        kept, actions = budget.compress([item], {"a": 100})
        assert kept == [item] and actions == []


class TestRetrievalAdjust:
    def test_no_shortfall_keeps_limit(self):
        budget = cbp.DynamicTokenBudget()
        assert budget.retrieval_adjust(0, 20) == 20
        assert budget.retrieval_adjust(-5, 20) == 20

    def test_large_shortfall_floors(self):
        budget = cbp.DynamicTokenBudget()
        assert budget.retrieval_adjust(10 ** 6, 20) == 4    # 保底 floor=4，不归零

    def test_moderate_shortfall_scales(self):
        budget = cbp.DynamicTokenBudget()
        # ratio = 320 / (20*64) = 0.25 → 20 * 0.75 = 15
        assert budget.retrieval_adjust(320, 20) == 15


class TestTruncateByPriority:
    def test_keeps_priority_items_and_omits_rest(self):
        budget = cbp.DynamicTokenBudget()
        items = [
            _Item(lane="recent_messages", content="新消息", tokens=60,
                  priority=1, source_id="keep"),
            _Item(lane="recent_messages", content="旧消息", tokens=60,
                  priority=8, score=0.9, source_id="drop"),
            _Item(lane="tool_results", content="工具", tokens=50,
                  priority=1, source_id="no_budget"),
        ]
        alloc = {"recent_messages": 100, "tool_results": 0}
        kept, omitted = budget.truncate_by_priority(items, alloc)
        assert [i.source_id for i in kept] == ["keep"]     # 原顺序恢复
        # omitted 按优先级排序序返回（同优先级按 source_id）
        assert [i.source_id for i in omitted] == ["no_budget", "drop"]

    def test_within_budget_all_kept(self):
        budget = cbp.DynamicTokenBudget()
        items = [_Item(lane="a", content="x", tokens=10, source_id="1"),
                 _Item(lane="a", content="y", tokens=10, source_id="2")]
        kept, omitted = budget.truncate_by_priority(items, {"a": 100})
        assert len(kept) == 2 and omitted == []


class TestUsageRecording:
    def test_record_usage_overrun_and_history(self):
        budget = cbp.DynamicTokenBudget()
        alloc = {"a": 60, "b": 40}
        usage = budget.record_usage(alloc, 150, actual_prompt_tokens=120,
                                    actual_completion_tokens=30)
        assert usage.overrun == 50                    # 150 - 100
        assert usage.estimator == "char_heuristic"
        assert usage.allocation == alloc
        assert budget.usage_history == [usage]

    def test_no_overrun_when_within(self):
        budget = cbp.DynamicTokenBudget()
        usage = budget.record_usage({"a": 100}, 80)
        assert usage.overrun == 0
        assert budget.usage_history[-1] is usage