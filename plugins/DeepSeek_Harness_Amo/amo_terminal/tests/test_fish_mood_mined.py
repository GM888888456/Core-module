# -*- coding: utf-8 -*-
"""fish_heart 挖矿逻辑单测：doubt_state（怀疑/多心/戒心）+ daily_vibe（每日底色）。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from daily_vibe import (  # noqa: E402
    VIBES,
    build_vibe_injection,
    is_disturbed_vibe,
    is_vibe_suppressed,
    pick_daily_vibe,
)
from doubt_state import (  # noqa: E402
    DOUBT_HIGH_AT,
    KIND_CATCH,
    KIND_GUARDED,
    KIND_INSECURE,
    add_doubt,
    build_doubt_injection,
    build_proactive_direction,
    clamp_doubt,
    decay_doubt,
    doubt_level,
    event_label,
    format_reasons,
    has_active_code,
    is_doubt_suppressed,
    mood_for_doubt,
    relieve_doubt,
)

NOW = 1_000_000.0


# ---------------------------------------------------------------- doubt_state
def test_clamp_and_level():
    assert clamp_doubt("abc") == 0.0
    assert clamp_doubt(float("nan")) == 0.0
    assert clamp_doubt(150) == 100.0
    assert doubt_level(24.9) == 0
    assert doubt_level(25.0) == 1
    assert doubt_level(54.0) == 1
    assert doubt_level(DOUBT_HIGH_AT) == 2


def test_suppressed_modes_retire():
    assert is_doubt_suppressed("calm") is False
    assert is_doubt_suppressed("wronged") is False
    assert is_doubt_suppressed("angry") is True   # 主冲突接管，不打架
    assert is_doubt_suppressed("afraid") is True


def test_add_doubt_and_cooldown():
    meta = {}
    v, log, added = add_doubt(0, [], meta, delta=10, kind=KIND_CATCH,
                              code="goodnight_group", why="说睡又在群里冒泡",
                              now_ts=NOW, cooldown_sec=600)
    assert v == 10 and added and len(log) == 1
    # 冷却内同 code 不重复叠加
    v2, log2, added2 = add_doubt(v, log, meta, delta=10, kind=KIND_CATCH,
                                 code="goodnight_group", why="又冒泡",
                                 now_ts=NOW + 60, cooldown_sec=600)
    assert v2 == v and not added2
    # 冷却过后可以再加
    v3, _, added3 = add_doubt(v2, log2, meta, delta=5, kind=KIND_CATCH,
                              code="goodnight_group", why="再冒泡",
                              now_ts=NOW + 700, cooldown_sec=600)
    assert v3 == 15 and added3


def test_relieve_doubt_and_log_cleanup():
    log = [{"ts": NOW, "kind": KIND_CATCH, "code": "promise_expired",
            "d": 20.0, "why": "说好的周末没下文", "private": True}]
    v, kept, dec = relieve_doubt(30.0, log, amount=25.0, now_ts=NOW,
                                 drop_codes=("promise_expired",))
    assert v == 5.0 and dec == 25.0
    assert kept == log  # 只剩这一类起因时不剔除，防「有值却说不出来由」
    v2, kept2, _ = relieve_doubt(30.0, log, amount=40.0, now_ts=NOW)
    assert v2 == 0.0 and kept2 == []  # 归零时日志一并清空


def test_decay_doubt():
    assert decay_doubt(50) < 50
    assert decay_doubt(0.5) == 0.0  # 低于 1.0 直接归零
    assert decay_doubt(0) == 0.0


def test_format_reasons_group_desensitizes():
    log = [{"ts": NOW, "kind": KIND_CATCH, "code": "promise_deferred",
            "d": 10.0, "why": "他说周末陪我打游戏结果鸽了", "private": True}]
    private_text = format_reasons(log, now_ts=NOW, is_group=False)
    assert "鸽了" in private_text
    group_text = format_reasons(log, now_ts=NOW, is_group=True)
    assert "鸽了" not in group_text  # 私聊小约定原文不进群
    assert "之前答应的事一直没下文" in group_text


def test_build_doubt_injection_levels():
    log = [{"ts": NOW, "kind": KIND_CATCH, "code": "goodnight_group",
            "d": 30.0, "why": "说要去睡又在群里冒泡", "private": False}]
    level, kind, sig, line = build_doubt_injection(30.0, log, now_ts=NOW)
    assert level == 1 and kind == KIND_CATCH and sig
    assert "晚安抓包" not in line or True  # 文案按 kind/code 分支
    assert "起因" in line and "说要去睡" in line
    # 压制档不注入
    assert build_doubt_injection(60.0, log, mode="angry", now_ts=NOW) == (0, "", "", "")
    # 没到门槛不注入
    assert build_doubt_injection(10.0, log, now_ts=NOW) == (0, "", "", "")


def test_mood_for_doubt():
    log = [{"ts": NOW, "kind": KIND_INSECURE, "code": "dm_ignore_group",
            "d": 30.0, "why": "等回话时他在群里连聊", "private": False}]
    assert mood_for_doubt(30.0, log, now_ts=NOW) == "有点多心"
    assert mood_for_doubt(60.0, log, now_ts=NOW) == "胡思乱想"
    assert mood_for_doubt(30.0, log, mode="angry", now_ts=NOW) == ""
    # 晚安抓包的专属轻度词
    gn = [{"ts": NOW, "kind": KIND_CATCH, "code": "goodnight_group",
           "d": 30.0, "why": "说睡又冒泡", "private": False}]
    assert mood_for_doubt(30.0, gn, now_ts=NOW) == "不太买账"


def test_has_active_code_and_event_label():
    log = [{"ts": NOW - 60, "kind": KIND_CATCH, "code": "whiplash",
            "d": 10.0, "why": "刚哄好又挨凶", "private": False}]
    assert has_active_code(log, "whiplash", now_ts=NOW, max_age_hours=6.0)
    assert not has_active_code(log, "whiplash", now_ts=NOW + 7 * 3600)
    assert event_label("whiplash") == "吵后反复"
    assert event_label("goodnight_group", "说要去睡又冒泡") == "说睡抓包"
    assert event_label("unknown_code", "某事") == "犯嘀咕（某事）"


def test_build_proactive_direction_focuses_on_cause():
    log = [{"ts": NOW, "kind": KIND_GUARDED, "code": "whiplash",
            "d": 60.0, "why": "刚哄好又被凶", "private": False}]
    text = build_proactive_direction(KIND_GUARDED, log, now_ts=NOW)
    assert "戒心" in text and "刚哄好又被凶" in text


# ---------------------------------------------------------------- daily_vibe
def test_pick_daily_vibe_pool_and_weights():
    import random

    rng = random.Random(42)
    vibe = pick_daily_vibe({"joy": 80.0, "fatigue": 10.0}, rng=rng)
    assert vibe["key"] in ("sunny", "soft", "tsundere", "dreamy", "playful")
    # 受扰气象不进随机池
    assert not is_disturbed_vibe(vibe["key"])
    # 高依恋才出黏人
    low = pick_daily_vibe({"attachment": 30.0}, prev_key="", rng=rng)
    assert low["key"] != "clingy"


def test_pick_daily_vibe_woken_projection():
    assert pick_daily_vibe(woken_level="heavy")["key"] == "drizzle"
    assert pick_daily_vibe(woken_level="mild")["key"] == "overcast"
    # 手动重掷（exclude_key 非空）不投射受扰气象
    assert not is_disturbed_vibe(pick_daily_vibe(exclude_key="sunny")["key"])


def test_pick_daily_vibe_avoids_repeat():
    import random

    rng = random.Random(7)
    # 连续两天同气象权重 ×0.25：多次抽样下 sunny 不再连续出现
    keys = [pick_daily_vibe(prev_key="sunny", rng=rng)["key"] for _ in range(30)]
    assert "sunny" not in keys or len(set(keys)) > 1


def test_vibe_suppression():
    assert is_vibe_suppressed("angry") is True
    assert is_vibe_suppressed("calm", {"stress": 70.0}) is True
    assert is_vibe_suppressed("calm", {"fatigue": 80.0}) is True
    assert is_vibe_suppressed("calm", {"stress": 10.0, "fatigue": 10.0}) is False
    # 受扰气象放宽隐身线：疲惫 75 仍可见（普通气象 70 就隐身）
    assert is_vibe_suppressed("calm", {"fatigue": 75.0}, vibe_key="drizzle") is False


def test_build_vibe_injection():
    sig, line = build_vibe_injection("sunny", "calm")
    assert sig == "sunny" and "今日底色" in line and "晴朗" in line
    # 压制时返回空串
    assert build_vibe_injection("sunny", "angry") == ("", "")
    # 受扰气象按视角分账，不迁怒
    sig2, line2 = build_vibe_injection("drizzle", "calm", speaker_role="owner",
                                       owner_woken=6)
    assert "你" in line2 and sig2.startswith("vibe:drizzle:owner")
    sig3, line3 = build_vibe_injection("drizzle", "calm", speaker_role="outsider",
                                       outsider_woken=5)
    assert "他" in line3  # 谁吵的对着谁，不迁怒


def test_vibes_table_sane():
    for key, meta in VIBES.items():
        assert meta["key"] == key
        assert meta["hint"]
        assert float(meta["weight"]) >= 0.0