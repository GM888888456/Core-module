# -*- coding: utf-8 -*-
"""behavior_policy 测试：信号×策略纯函数裁决、硬闸、信息量门槛、
自定义权重策略、离线评测。

断言基于 src/nucleus/terminal/behavior_policy.py 真实 API。
"""
import pytest

from nucleus.terminal import behavior_policy as bp


class TestArbitrateBasics:
    def test_named_message_replies(self):
        result = bp.arbitrate(bp.BehaviorSignals(
            named=True, info_length=30, relation="好友"))
        assert result.should_reply is True
        assert result.action == "reply"
        assert any(r.startswith("named:") for r in result.reasons)
        assert result.policy_version == bp.POLICY_VERSION

    def test_unnamed_informative_message_defers(self):
        # 未点名但有实质内容：分数过 0.6×min_score 线 → defer
        result = bp.arbitrate(bp.BehaviorSignals(info_length=30))
        assert result.action == "defer"
        assert result.score >= bp.BehaviorPolicy().min_score * 0.6

    def test_short_message_info_gate(self):
        result = bp.arbitrate(bp.BehaviorSignals(info_length=0))
        assert result.action == "silent"
        assert "info_gate:blocked" in result.reasons

    def test_short_message_named_still_replies(self):
        # 点名豁免信息量门槛
        result = bp.arbitrate(bp.BehaviorSignals(named=True, info_length=0))
        assert result.action == "reply"

    def test_timing_hard_gate(self):
        result = bp.arbitrate(bp.BehaviorSignals(
            named=True, info_length=30, timing_ok=False))
        assert result.action == "silent"
        assert result.score == 0.0
        assert result.reasons == ["timing_gate:blocked"]

    def test_state_blocker(self):
        result = bp.arbitrate(bp.BehaviorSignals(
            named=True, info_length=30, activity="sleep"))
        assert result.action == "silent"
        assert result.reasons == ["state_blocker:sleep"]

    def test_relation_blocker_configurable(self):
        policy = bp.BehaviorPolicy(relation_blockers=("仇恨",))
        result = bp.arbitrate(
            bp.BehaviorSignals(named=True, info_length=30, relation="仇恨"),
            policy)
        assert result.action == "silent"
        assert "relation_blocker:仇恨" in result.reasons

    def test_negative_signals_suppress(self):
        # 他在跟我说话 → interruption 减分压掉主动行为
        result = bp.arbitrate(bp.BehaviorSignals(
            info_length=30, interruption=True))
        assert result.action == "silent"
        assert any(r.startswith("interruption:") for r in result.reasons)

    def test_info_volume_saturates(self):
        short = bp.arbitrate(bp.BehaviorSignals(info_length=5))
        long_ = bp.arbitrate(bp.BehaviorSignals(info_length=5000))
        # 对数饱和：5000 字不比 30 字高多少，但都 ≥ 30 字口径
        assert long_.score > short.score


class TestCustomPolicy:
    def test_with_weights_and_thresholds(self):
        policy = bp.BehaviorPolicy.with_weights(
            {"named": 1.0, "timing": 0.0}, version="test-v2")
        result = bp.arbitrate(
            bp.BehaviorSignals(named=True, info_length=1), policy)
        # named 权重 1.0 + 默认 named_boost 0.2 → 1.2 ≥ 0.45 → reply
        assert result.action == "reply"
        assert result.policy_version == "test-v2"

    def test_high_threshold_silences(self):
        policy = bp.BehaviorPolicy(min_score=0.99)
        result = bp.arbitrate(bp.BehaviorSignals(
            named=True, info_length=30), policy)
        assert result.action != "reply"

    def test_result_to_dict(self):
        result = bp.arbitrate(bp.BehaviorSignals(named=True, info_length=5))
        d = result.to_dict()
        assert set(d) == {"action", "score", "reasons", "policy_version"}
        assert isinstance(d["reasons"], list)


class TestOfflineEvaluation:
    DATASET = [
        {"signals": {"named": True, "info_length": 20}, "expected": "reply"},
        {"signals": {"info_length": 0}, "expected": "silent"},
        {"signals": {"activity": "sleep", "info_length": 30}, "expected": "silent"},
        {"signals": {"named": True, "info_length": 10}, "expected": "reply"},
    ]

    def test_accuracy_and_contributions(self):
        report = bp.evaluate_offline(self.DATASET)
        assert report["policy_version"] == bp.POLICY_VERSION
        assert report["samples"] == 4
        assert report["accuracy"] == 1.0
        assert report["false_replies"] == 0
        assert report["missed_replies"] == 0
        assert "named" in report["signal_contributions"]

    def test_mismatch_counted(self):
        dataset = [{"signals": {"named": True, "info_length": 20},
                    "expected": "silent"}]     # 实际会回 → 误报
        report = bp.evaluate_offline(dataset)
        assert report["false_replies"] == 1
        assert report["accuracy"] == 0.0

    def test_empty_dataset(self):
        report = bp.evaluate_offline([])
        assert report["samples"] == 0
        assert report["accuracy"] == 0.0        # 除 max(1, n) 兜底，不崩
        assert report["signal_contributions"] == {}