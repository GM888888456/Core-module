# -*- coding: utf-8 -*-
"""memory_lifecycle 测试：半衰期衰减、强化热度、open-loop 保护、
生命周期评分、退休候选。全部为纯函数测试（显式 now，确定性）。

断言基于 src/nucleus/terminal/memory_lifecycle.py 真实 API。
"""
import math
import time

import pytest

from nucleus.terminal import memory_lifecycle as ml

NOW = 1_700_000_000.0
DAY = 86400.0


class TestReinforcementDecay:
    def test_half_life_halves_score(self):
        assert ml.compute_decayed_reinforcement(
            0.8, elapsed_days=30.0) == pytest.approx(0.4)
        assert ml.compute_decayed_reinforcement(
            0.8, elapsed_days=60.0, half_life_days=30.0) == pytest.approx(0.2)

    def test_zero_or_negative_elapsed_keeps_score(self):
        assert ml.compute_decayed_reinforcement(0.8, elapsed_days=0.0) == 0.8
        assert ml.compute_decayed_reinforcement(0.8, elapsed_days=-5) == 0.8

    def test_score_clamped_and_invalid(self):
        assert ml.compute_decayed_reinforcement(2.0, elapsed_days=30.0) \
            == pytest.approx(0.5)          # 先夹到 1.0 再衰减
        assert ml.compute_decayed_reinforcement(None, elapsed_days=1) == 0.0
        assert ml.compute_decayed_reinforcement(-1, elapsed_days=1) == 0.0
        assert ml.compute_decayed_reinforcement(float("inf"), elapsed_days=1) == 0.0

    def test_epsilon_zeroing(self):
        # 衰减到 epsilon 以下 → 0
        assert ml.compute_decayed_reinforcement(
            0.5, elapsed_days=10000.0, zero_epsilon=0.001) == 0.0


class TestDurabilityAndDecay:
    def test_durability_of_explicit_field(self):
        assert ml.durability_of({"durability": "durable"}) == "durable"
        assert ml.durability_of({"durability": "short"}) == "short"
        assert ml.durability_of({}) == "normal"

    def test_durability_of_metadata_and_tags(self):
        assert ml.durability_of({"metadata": {"decay_mode": "no_decay"}}) == "pinned"
        assert ml.durability_of(
            {"metadata": {"decay_mode": "slow_decay"}}) == "durable"
        assert ml.durability_of({"tags": ["manual_keep"]}) == "pinned"
        assert ml.durability_of({"tags": ["daily"]}) == "normal"

    def test_half_life_table(self):
        assert ml.half_life_for("pinned") == math.inf
        assert ml.half_life_for("normal") == 120.0
        assert ml.half_life_for("durable") == 730.0
        assert ml.half_life_for("unknown") == 120.0

    def test_decay_factor_halves_at_half_life(self):
        assert ml.decay_factor_for("normal", 120.0) == pytest.approx(0.5)
        assert ml.decay_factor_for("normal", 0.0) == 1.0
        assert ml.decay_factor_for("normal", -10) == 1.0

    def test_decay_floor_never_zero(self):
        assert ml.decay_factor_for("normal", 10 ** 6) == ml.DECAY_FLOOR == 0.05

    def test_pinned_never_decays(self):
        assert ml.decay_factor_for("pinned", 10 ** 6) == 1.0


class TestOpenLoop:
    def test_candidate_by_type_tag_metadata_weight(self):
        assert ml.is_open_loop_candidate({"memory_type": "promise"})
        assert ml.is_open_loop_candidate({"kind": "todo_memory"})
        assert ml.is_open_loop_candidate({"tags": ["open_loop"]})
        assert ml.is_open_loop_candidate({"metadata": {"open_loops": ["待办"]}})
        assert ml.is_open_loop_candidate({"open_loop_weight": 0.5})
        assert not ml.is_open_loop_candidate({"memory_type": "chat"})
        assert not ml.is_open_loop_candidate({})

    def test_resolved(self):
        assert ml.is_open_loop_resolved({"status": "resolved"})
        assert ml.is_open_loop_resolved({"status": "closed"})
        assert ml.is_open_loop_resolved({"metadata": {"resolved_at": "2026-01-01"}})
        assert not ml.is_open_loop_resolved({"status": "active"})

    def test_expired_by_ttl(self):
        old = {"created_at": NOW - 31 * DAY}
        fresh = {"created_at": NOW - DAY}
        assert ml.open_loop_expired(old, now=NOW) is True
        assert ml.open_loop_expired(fresh, now=NOW) is False
        assert ml.open_loop_expired({}, now=NOW) is False   # 无时间不判过期


class TestEvaluateLifecycle:
    def test_non_retrievable_status(self):
        for status in ("archived", "superseded", "deleted", "expired"):
            score = ml.evaluate_lifecycle({"status": status}, now=NOW)
            assert not score.eligible
            assert "validity=" in score.reason

    def test_validity_window(self):
        future = {"valid_from": NOW + DAY, "created_at": NOW}
        assert not ml.evaluate_lifecycle(future, now=NOW).eligible
        past = {"valid_to": NOW - DAY, "created_at": NOW}
        score = ml.evaluate_lifecycle(past, now=NOW)
        assert not score.eligible and score.reason == "validity=expired"

    def test_open_loop_expired_ineligible(self):
        entry = {"memory_type": "promise", "created_at": NOW - 40 * DAY}
        score = ml.evaluate_lifecycle(entry, now=NOW)
        assert not score.eligible
        assert score.reason == "validity=open_loop_expired"

    def test_active_entry_scores(self):
        entry = {"created_at": NOW, "importance": 0.7}
        score = ml.evaluate_lifecycle(entry, now=NOW)
        assert score.eligible
        assert score.decay_factor == pytest.approx(1.0, abs=0.01)
        assert score.salience == 0.7
        assert score.salience_is_copy is True     # 旧行没 salience → 副本标记
        assert "durability=normal" in score.reason

    def test_salience_not_copy_when_explicit(self):
        entry = {"created_at": NOW, "importance": 0.7, "salience": 0.3}
        score = ml.evaluate_lifecycle(entry, now=NOW)
        assert score.salience == 0.3 and score.salience_is_copy is False


class TestApplyLifecycleScore:
    def test_ineligible_zero(self):
        score = ml.LifecycleScore(False, "x", 0.0, 0.0, 0.0)
        assert ml.apply_lifecycle_score(1.0, score) == 0.0

    def test_fresh_entry_formula(self):
        score = ml.LifecycleScore(True, "", 1.0, 0.0, 0.0, salience_is_copy=True)
        # freshness = 0.22 + 0.78×1.0 = 1.0；无 salience/强化加分
        assert ml.apply_lifecycle_score(0.5, score) == pytest.approx(0.5)

    def test_salience_and_reinforcement_bonuses(self):
        score = ml.LifecycleScore(True, "", 1.0, 0.5, 1.0, salience_is_copy=False)
        salience_bonus = 0.5 * 0.12 * (0.35 + 0.65 * 1.0)
        reinforcement_bonus = min(0.12, 1.0 * 0.12)
        expected = 1.0 * (0.22 + 0.78) + salience_bonus + reinforcement_bonus
        assert ml.apply_lifecycle_score(1.0, score) == pytest.approx(expected)

    def test_bad_base_score(self):
        score = ml.LifecycleScore(True, "", 1.0, 0.0, 0.0)
        assert ml.apply_lifecycle_score("abc", score) == 0.0


class TestDecayHelpers:
    def test_decay_multiplier_for_fresh_and_ineligible(self):
        fresh = ml.decay_multiplier_for({"created_at": NOW}, now=NOW)
        assert fresh == pytest.approx(1.0, abs=0.01)
        archived = ml.decay_multiplier_for({"status": "archived"}, now=NOW)
        assert archived == ml.DECAY_FLOOR

    def test_apply_decay_to_importance_fail_open(self):
        assert ml.apply_decay_to_importance(0.8, None) == 0.8   # 认不出时间 → 原样
        assert ml.apply_decay_to_importance("abc", NOW) == 0.0
        assert ml.apply_decay_to_importance(0.0, NOW) == 0.0

    def test_apply_decay_to_importance_softens_old(self):
        fresh = ml.apply_decay_to_importance(0.8, NOW, now=NOW)
        old = ml.apply_decay_to_importance(0.8, NOW - 365 * DAY, now=NOW)
        assert fresh == pytest.approx(0.8, abs=0.01)
        assert old < fresh
        pinned = ml.apply_decay_to_importance(
            0.8, NOW - 365 * DAY, durability="pinned", now=NOW)
        assert pinned == pytest.approx(0.8)        # pinned 不衰减


class TestRetirementCandidates:
    def test_only_reports_unprotected_decayed(self):
        entries = [
            {"id": "protected", "durability": "pinned",
             "created_at": NOW - 1000 * DAY, "importance": 0.1},
            {"id": "open_loop", "memory_type": "promise",
             "created_at": NOW, "importance": 0.1},
            {"id": "decayed", "created_at": NOW - 400 * DAY, "importance": 0.2},
            {"id": "fresh_high", "created_at": NOW, "importance": 0.9},
            {"id": "no_time"},
        ]
        candidates = ml.retirement_candidates(entries, now=NOW)
        ids = [e["id"] for e in candidates]
        assert ids == ["decayed"]          # 只报候选，不动手删

    def test_threshold_configurable(self):
        entries = [{"created_at": NOW - 400 * DAY, "importance": 0.2}]
        assert ml.retirement_candidates(entries, now=NOW, threshold=0.0) == []
        assert len(ml.retirement_candidates(entries, now=NOW)) == 1