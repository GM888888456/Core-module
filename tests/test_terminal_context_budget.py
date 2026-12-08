# -*- coding: utf-8 -*-
"""context_budget 测试：token 估算插件、六层配额、fit/trim/audit、行边界截断。

断言基于 src/nucleus/terminal/context_budget.py 真实 API。
"""
import pytest

from nucleus.terminal import context_budget as cb


class _FixedEstimator:
    name = "fixed"

    def count(self, text):
        return len(text or "")


class _BrokenEstimator:
    name = "broken"

    def count(self, text):
        raise RuntimeError("tokenizer down")


class TestCharHeuristic:
    def test_counts(self):
        est = cb.CharHeuristicEstimator()
        assert est.count("") == 0
        assert est.count("你好") == 4            # 2 汉字 × 1.5 = 3 → +1
        assert est.count("abc") == 1             # 3 × 0.3 = 0.9 → int + 1
        assert est.count("你好abc") == 4         # 3 + 0.9 = 3.9 → int + 1

    def test_mixed_script_heavier_than_ascii(self):
        est = cb.CharHeuristicEstimator()
        assert est.count("汉字汉字") > est.count("abcd")


class TestEstimatorRegistry:
    def test_register_and_use(self):
        registry = cb.TokenEstimatorRegistry()
        assert isinstance(registry.estimator, cb.CharHeuristicEstimator)
        fixed = _FixedEstimator()
        assert registry.register(fixed) == "fixed"
        assert registry.estimator is fixed
        assert cb.count_tokens("abcd", registry.estimator) == 4

    def test_register_invalid_keeps_current(self):
        registry = cb.TokenEstimatorRegistry()
        assert registry.register(None) == "char_heuristic"
        assert isinstance(registry.estimator, cb.CharHeuristicEstimator)

    def test_reset_restores_heuristic(self):
        registry = cb.TokenEstimatorRegistry(fallback=_FixedEstimator())
        registry.reset()
        assert isinstance(registry.estimator, cb.CharHeuristicEstimator)

    def test_broken_estimator_falls_back(self):
        # 插件炸了回落启发式，绝不阻断注入
        got = cb.count_tokens("你好", _BrokenEstimator())
        assert got == cb.CharHeuristicEstimator().count("你好")

    def test_default_registry_is_registry_instance(self):
        assert isinstance(cb.DEFAULT_ESTIMATOR_REGISTRY, cb.TokenEstimatorRegistry)


class TestContextBudgetAllocations:
    def test_layer_allocations_sum_within_total(self):
        budget = cb.ContextBudget(4000)
        assert budget.total == 4000
        assert sum(budget.allocations.values()) <= 4000
        assert budget.check() is True
        # 六层齐全
        assert set(budget.allocations) == set(cb.LAYER_ORDER)
        assert budget.allocations["core"] == 1200      # 0.30
        assert budget.allocations["dialogue"] == 880   # 0.22

    def test_check_raises_when_allocations_exceed(self):
        budget = cb.ContextBudget(1000)
        budget.allocations["core"] = 99999
        with pytest.raises(cb.BudgetExceeded):
            budget.check()

    def test_adjust_budget_memory_intent_boosts_memory(self):
        budget = cb.ContextBudget(1000)
        before_memory = budget.allocations["memory"]
        alloc = budget.adjust_budget("你还记得我们以前的事吗")
        assert alloc["memory"] > before_memory          # 记忆意图加码
        assert sum(alloc.values()) <= budget.total      # 加码后仍守总预算

    def test_adjust_budget_howto_intent(self):
        budget = cb.ContextBudget(1000)
        alloc = budget.adjust_budget("怎么部署")
        assert alloc["memory"] == int(budget.total * 0.08)

    def test_adjust_budget_other_intent_restores_default(self):
        budget = cb.ContextBudget(1000)
        alloc = budget.adjust_budget("随便聊聊")
        assert alloc["memory"] == int(budget.total * cb.LAYER_RATIOS["memory"])


class TestLayerOf:
    @pytest.mark.parametrize("text,expected", [
        ("", "drop"),
        ("【后台日志】xxx", "drop"),
        ("【调试】xxx", "drop"),
        ("【世界状态】在线", "state"),
        ("【此刻状态】安静", "state"),
        ("【关于小王的记忆】", "memory"),
        ("【记忆】日常", "memory"),
        ("【工具结果】ok", "task"),
        ("【最近对话】", "task"),
        ("【设定】人格", "core"),
        ("【钱的事】", "core"),
        ("【无前缀的块】", "task"),        # 【开头未识别 → task
        ("普通文本", "core"),               # 无前缀 → core
    ])
    def test_layer_mapping(self, text, expected):
        assert cb.ContextBudget.layer_of(text) == expected


class TestFitAndTrim:
    def test_fit_keeps_within_layer_quota(self):
        budget = cb.ContextBudget(600)
        parts = [
            "【设定】人格基线",
            "【世界状态】在线",
            "普通消息",
        ]
        kept, audit = budget.fit(parts)
        assert len(kept) == 3
        assert budget.total_spent() <= budget.total
        assert "context=" in audit

    def test_fit_dedupes_and_skips_empty(self):
        budget = cb.ContextBudget(600)
        kept, _ = budget.fit(["【设定】同一块", "", "  ", "【设定】同一块"])
        assert kept == ["【设定】同一块"]

    def test_fit_allow_layers_filters(self):
        budget = cb.ContextBudget(600)
        kept, _ = budget.fit(
            ["【设定】人格", "【关于测试】记忆", "【后台日志】噪音"],
            allow_layers=("core",),
        )
        assert kept == ["【设定】人格"]
        assert budget.dropped == 2                 # 非 core 层 + drop 层都算丢弃
        assert "memory" in budget.trimmed and "drop" in budget.trimmed

    def test_fit_truncates_oversized_item(self):
        budget = cb.ContextBudget(600)             # memory 配额 = 78
        huge = "【关于长记忆】" + "记" * 300        # 远超 78 token
        kept, _ = budget.fit([huge])
        assert len(kept) == 1
        assert kept[0].endswith("…")
        assert budget._count(kept[0]) <= budget.allocations["memory"]
        assert budget.dropped == 1                 # 截断后原块仍记丢弃

    def test_trim_text_respects_layer(self):
        budget = cb.ContextBudget(600)             # dialogue = 132
        text = "话" * 500
        cut = budget.trim_text(text, layer="dialogue")
        assert cut.endswith("…")
        assert budget._count(cut) <= budget.allocations["dialogue"]
        assert "dialogue" in budget.trimmed

    def test_trim_text_passes_small_input(self):
        budget = cb.ContextBudget(600)
        assert budget.trim_text("短消息", layer="dialogue") == "短消息"

    def test_audit_tokens_shape(self):
        budget = cb.ContextBudget(600)
        budget.fit(["【设定】x"])
        audit = budget.audit_tokens()
        assert audit["total"] == 600
        assert audit["estimator"] == "char_heuristic"
        assert set(audit["allocations"]) == set(cb.LAYER_ORDER)
        assert set(audit["spent"]) == set(cb.LAYER_ORDER)
        assert audit["trimmed"] == []