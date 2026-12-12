# -*- coding: utf-8 -*-
"""内在状态 V2（九维）回归测试 —— 2026-12-04

锁住四件事：
1. 九维是唯一真源，旧 axes 只是镜像；
2. 每个事件的方向（被夸/被凶/被忽视/道歉/被理解/新鲜事/饿/累/休息/关系权重）；
3. 提示词只出 [INNER_STATE]，40~90 字、没有数字；
4. 机会引擎与注意力层确实被九维/状态影响，且不失衡。
"""
from __future__ import annotations

import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from amo_core import inner_state_compiler as CP  # noqa: E402
from amo_core import inner_state_events as EV  # noqa: E402
from amo_core import inner_state_transition as TR  # noqa: E402
from amo_core import mental_state as MS  # noqa: E402
from amo_core import opportunity as OP  # noqa: E402
from amo_core import group_attention as GA  # noqa: E402

T0 = 1764547200.0  # 2026-12-01 00:00:00 UTC 附近


class Clock:
    def __init__(self, now=T0):
        self.now = float(now)

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += float(seconds)
        return self.now


def make(clock=None):
    ms = MS.MentalState(None, now=clock or Clock())
    ms.load()
    return ms


def inner(ms):
    return {key: round(float(value), 4) for key, value in ms.data["inner"].items()}


# ---------------------------------------------------------------------------
# 1. 唯一真源
# ---------------------------------------------------------------------------
def test_nine_dims_exist():
    ms = make()
    assert set(ms.data["inner"]) == set(MS.INNER_DIMS)
    assert MS.SCHEMA_VERSION >= 3
    for name in MS.INNER_DIMS:
        assert 0.0 <= float(ms.data["inner"][name]) <= 1.0


def test_axes_are_a_mirror():
    ms = make()
    ms.bump_axis("valence", 0.10)
    assert ms.data["inner"]["pleasure"] == pytest.approx(ms.data["axes"]["valence"], abs=1e-6)
    ms.bump_inner("security", -0.20)
    assert ms.data["inner"]["security"] == pytest.approx(ms.data["axes"]["security"], abs=1e-6)
    ms.bump_axis("attachment", 0.05)
    assert ms.data["inner"]["attachment"] == pytest.approx(ms.data["axes"]["attachment"], abs=1e-6)


def test_old_v2_data_upgrades_to_inner():
    stored = {
        "version": 2,
        "emotion": {"state": MS.CHEERFUL, "intensity": 0.5, "since": T0},
        "axes": {"valence": 0.80, "arousal": 0.50, "attachment": 0.60, "security": 0.70},
    }

    class Store:
        def kv_get(self, key, default=None):
            return stored

        def kv_set(self, key, value):
            return None

    ms = MS.MentalState(Store(), now=Clock())
    ms.load()
    assert ms.data["schema_version"] >= 3
    assert ms.data["inner"]["pleasure"] == pytest.approx(0.80, abs=1e-6)
    assert ms.data["inner"]["security"] == pytest.approx(0.70, abs=1e-6)
    # 新增的轴有默认值，不是 0
    assert ms.data["inner"]["certainty"] > 0.4
    assert ms.data["inner"]["exploration"] > 0.3


# ---------------------------------------------------------------------------
# 2. 事件方向（P0：改造前后行为不漂）
# ---------------------------------------------------------------------------
def test_praise_moves_the_right_axes():
    ms = make()
    before = inner(ms)
    ms.apply("被夸")
    after = inner(ms)
    assert after["pleasure"] > before["pleasure"]
    assert after["affiliation"] > before["affiliation"]
    assert after["agency"] > before["agency"]
    assert after["security"] > before["security"]


def test_scold_moves_the_right_axes():
    ms = make()
    before = inner(ms)
    ms.apply("被凶")
    after = inner(ms)
    assert after["pleasure"] < before["pleasure"]
    assert after["security"] < before["security"]
    assert after["agency"] < before["agency"]
    assert ms.data["axes"]["stress"] > 0.25
    assert ms.data["axes"]["tension"] > 0.20
    assert after["arousal"] > before["arousal"]


def test_ignored_lowers_certainty():
    ms = make()
    before = inner(ms)["certainty"]
    ms.apply("被忽视")
    assert inner(ms)["certainty"] < before
    assert ms.data["axes"]["tension"] > 0.20


def test_apology_after_scold_recovers():
    ms = make()
    ms.apply("被凶")
    stress_after_scold = ms.data["axes"]["stress"]
    security_after_scold = ms.data["inner"]["security"]
    ms.apply("道歉")
    assert ms.data["axes"]["stress"] < stress_after_scold
    assert ms.data["inner"]["security"] > security_after_scold


def test_weight_scales_impact():
    light = make()
    light.apply("被凶", weight=0.5)
    heavy = make()
    heavy.apply("被凶", weight=2.0)
    assert heavy.data["axes"]["stress"] > light.data["axes"]["stress"]
    assert heavy.data["inner"]["pleasure"] < light.data["inner"]["pleasure"]


def test_understanding_raises_trust_and_expression_drive():
    ms = make()
    trust = float(ms.data["axes"]["trust"])
    expression = float(ms.data["drives"]["expression"])
    ms.apply("被理解")
    assert ms.data["axes"]["trust"] > trust
    assert ms.data["drives"]["expression"] > expression


def test_fresh_thing_raises_exploration():
    ms = make()
    before = inner(ms)["exploration"]
    ms.apply("新鲜事")
    assert inner(ms)["exploration"] > before


def test_hunger_energy_and_rest():
    ms = make()
    hunger = float(ms.data["physiology"]["hunger"])
    ms.apply("饿了")
    assert ms.data["physiology"]["hunger"] > hunger
    energy = float(ms.data["physiology"]["energy"])
    ms.apply("累了")
    assert ms.data["physiology"]["energy"] < energy
    fatigued = float(ms.data["physiology"]["fatigue"])
    ms.apply("休息好")
    assert ms.data["physiology"]["fatigue"] < fatigued


def test_single_conflict_does_not_drop_relation_stage():
    ms = make()
    ms.apply("争执", weight=2.5)
    ms.evaluate_state()
    assert ms.data["relation"]["stage"] == "亲近"


# ---------------------------------------------------------------------------
# 3. 双算链已拆
# ---------------------------------------------------------------------------
def test_human_state_has_no_mental_bump():
    path = os.path.join(ROOT, "amo_core", "human_state.py")
    text = open(path, encoding="utf-8").read()
    assert "def _mental_bump" not in text
    assert "ms.apply_legacy(scaled)" in text


def test_legacy_dims_go_through_appraisal_once():
    # 一次「喜 +10」大约让愉悦 +0.2；如果还被旧映射再算一遍，会翻倍到 0.4+
    ms = make()
    before = inner(ms)["pleasure"]
    ms.apply_legacy({"joy": 10.0})
    delta = inner(ms)["pleasure"] - before
    assert 0.10 <= delta <= 0.30
    # 怒气只推压力，不该同时把愉悦也拉下去一大截（那是第二个人在算）
    ms2 = make()
    pleasure = inner(ms2)["pleasure"]
    ms2.apply_legacy({"anger": 10.0})
    assert ms2.data["axes"]["stress"] > 0.25
    assert inner(ms2)["pleasure"] > pleasure - 0.25


def test_heartflow_events_fold_in():
    ms = make()
    pleasure = inner(ms)["pleasure"]
    ms.apply_heartflow("period_start", severity=8)
    assert inner(ms)["pleasure"] < pleasure
    assert ms.data["meta"]["last_event"] == "生理期"


# ---------------------------------------------------------------------------
# 4. 提示词编译器
# ---------------------------------------------------------------------------
def test_brief_is_short_and_readable():
    ms = make()
    text = CP.brief(ms.data["inner"])
    assert 40 <= len(text) <= 110, text
    assert not any(char.isdigit() for char in text)
    assert "。" in text


def test_block_has_tags_and_no_numbers():
    ms = make()
    text = CP.compile_block(ms, now=T0)
    assert text.startswith("[INNER_STATE]")
    assert text.rstrip().endswith("[/INNER_STATE]")
    body = text.split("[INNER_STATE]", 1)[1]
    assert not any(char.isdigit() for char in body)
    assert "[状态变化]" not in body


def test_change_block_only_when_fresh():
    clock = Clock()
    ms = make(clock)
    ms.apply("被凶")
    fresh = CP.compile_block(ms, now=clock.now)
    assert "[状态变化]" in fresh
    clock.advance(CP.CHANGE_WINDOW + 60)
    old = CP.compile_block(ms, now=clock.now)
    assert "[状态变化]" not in old


def test_change_line_is_third_person():
    ms = make()
    ms.apply("被忽视")
    line = CP.change_clause(ms.data["inner"], "被忽视")
    assert "她" in line and "你" not in line


# ---------------------------------------------------------------------------
# 5. 机会引擎 / 注意力层
# ---------------------------------------------------------------------------
CAFE = {"category": "rest", "zone": "cafe"}
OFFICE = {"category": "work", "zone": "office"}


def share(weights, kind):
    total = sum(max(0.0, float(value)) for value in weights.values()) or 1.0
    return max(0.0, float(weights.get(kind, 0.0))) / total


def test_default_weights_unchanged_without_inner():
    weights = OP.weights_for(OFFICE)
    assert weights[OP.KIND_QUIET] > 0.8
    assert weights[OP.KIND_PHOTO] < 0.05


def test_exploration_raises_photo_share():
    calm = OP.weights_for(CAFE, inner={"exploration": 0.30, "security": 0.60})
    curious = OP.weights_for(CAFE, inner={"exploration": 0.90, "security": 0.60})
    assert share(curious, OP.KIND_PHOTO) > share(calm, OP.KIND_PHOTO)
    assert share(curious, OP.KIND_SOCIAL) >= share(calm, OP.KIND_SOCIAL)


def test_affiliation_raises_chat_share():
    distant = OP.weights_for(CAFE, inner={"affiliation": 0.30, "attachment": 0.50})
    close = OP.weights_for(CAFE, inner={"affiliation": 0.90, "attachment": 0.70})
    assert share(close, OP.KIND_CHAT) > share(distant, OP.KIND_CHAT)


def test_low_energy_prefers_quiet():
    fresh = OP.weights_for(CAFE, energy=0.9)
    tired = OP.weights_for(CAFE, energy=0.2)
    assert share(tired, OP.KIND_QUIET) > share(fresh, OP.KIND_QUIET)


def test_drive_axes_bounds_and_keys():
    axes = OP.drive_axes(CAFE, inner={"exploration": 0.8, "affiliation": 0.7}, energy=0.7)
    for key in ("photo", "chat", "social", "quiet", "energy", "density"):
        assert 0.0 <= float(axes[key]) <= 1.0
    assert abs(axes["energy"] - 0.7) < 1e-6


def test_judge_uses_inner_by_default():
    base = OP.judge(OP.KIND_CHAT, roll=0.0, energy=0.6, since_his_msg=None,
                    inner={"affiliation": 0.30})
    warm = OP.judge(OP.KIND_CHAT, roll=0.0, energy=0.6, since_his_msg=None,
                    inner={"affiliation": 0.95})
    assert warm["score"] > base["score"]


def test_attention_axes_attentive_vs_dormant():
    attentive = GA.status_axes({"state": GA.ATTENTIVE, "window_left": 120,
                                "window_total": 180, "thread": 4, "people": 3,
                                "since_valid": 30, "preview": 6, "junk": 0})
    dormant = GA.status_axes({"state": GA.DORMANT, "preview": 2, "since_valid": 900})
    assert attentive["attention"] > dormant["attention"]
    assert attentive["window"] > dormant["window"]
    assert attentive["warmth"] > dormant["warmth"]
    for value in attentive.values():
        assert 0.0 <= float(value) <= 1.0


def test_appraisal_table_is_wellformed():
    for name in EV.APPRAISALS:
        vector = EV.appraise(name)
        assert set(vector) == set(EV.APPRAISAL_DIMS)
        for key, value in vector.items():
            # 七个维度都是有符号的：负的 threat = 被安抚，负的 goal_block = 松一口气
            assert -1.0 <= value <= 1.0
            if key == "value_violation":
                assert value >= 0.0
    result = TR.transition(EV.appraise("被夸"), 1.0)
    assert set(result["inner"]) == set(EV.INNER_DIMS)
    assert set(result["aux"]) == {"stress", "tension", "trust"}
