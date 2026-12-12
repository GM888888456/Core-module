# -*- coding: utf-8 -*-
"""social_urge 挖矿逻辑单测（念头结算 / 事件记账 / 门槛 / 冲动层）。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from social_urge import (  # noqa: E402
    FIRE_GATE_MAX,
    FIRE_THRESHOLD,
    IMPULSE_TEXTS,
    URGE_CEILING,
    ImpulseLayer,
    after_ignored,
    after_reply,
    after_send,
    after_skip,
    clamp,
    decay_streak,
    effective_gate,
    familiarity,
    forgive_late,
    interest_level,
    mood_multiplier,
    momentum_factor,
    new_fire_gate,
    rhythm_factor,
    settle,
    smooth_interest,
    truthy,
)

import time as _time

# 本地正午：+181 分钟不跨天、+86400 必跨天（日界按宿主时区算）
NOW = _time.mktime(_time.strptime("2026-12-06 12:00:00", "%Y-%m-%d %H:%M:%S"))


def test_clamp_nan_and_garbage():
    # nan/inf 一律退回下界：评分非有限值是「没意义」不是「很大」
    assert clamp(float("nan"), 0.05, 1.0) == 0.05
    assert clamp(float("inf"), 0.05, 1.0) == 0.05
    assert clamp("abc", 0.05, 1.0) == 0.05
    assert clamp(None, 0.0, 4.0) == 0.0


def test_truthy_string_booleans():
    assert truthy("false") is False   # 真值判断会把它判成 True
    assert truthy("0") is False
    assert truthy("是") is True
    assert truthy("开") is True
    assert truthy([], True) is True   # 认不出来退回 default


def test_familiarity_log_scale():
    assert familiarity(0) == 0.0
    assert 0 < familiarity(50) < familiarity(200)
    assert familiarity(10000) == 1.0  # 封顶


def test_interest_level_ingredients():
    user = {"message_count": 100, "proactive_sent": 10, "proactive_replied": 8,
            "no_reply_streak": 0}
    base = interest_level(user, affection=60.0)
    assert 0.05 <= base <= 1.0
    # 回复率高 → 在意度高
    high = interest_level(dict(user, proactive_replied=10), affection=60.0)
    low = interest_level(dict(user, proactive_replied=0, no_reply_streak=5),
                        affection=60.0)
    assert high > base > low


def test_interest_streak_penalty_capped():
    user = {"message_count": 100, "proactive_sent": 10, "proactive_replied": 5}
    mild = interest_level(dict(user, no_reply_streak=2), affection=50.0)
    heavy = interest_level(dict(user, no_reply_streak=50), affection=50.0)
    # 惩罚封顶 8 格：streak=50 与 streak=8 同分，不会把认识两年的人钉死
    capped = interest_level(dict(user, no_reply_streak=8), affection=50.0)
    assert heavy == capped
    assert mild > heavy


def test_smooth_interest_is_slow():
    user = {"interest": 0.5}
    v = smooth_interest(user, 1.0, now=NOW)
    assert 0.5 < v < 0.6  # alpha=0.06，慢变量


def test_rhythm_factor_needs_samples():
    user = {}
    assert rhythm_factor(user, 21) == 1.10  # 样本不足 → 中性
    hours = [0.0] * 24
    hours[20] = hours[21] = hours[22] = 5.0
    user = {"active_hours": hours, "rhythm_samples": 20}
    assert rhythm_factor(user, 21) > 1.2   # 活跃时段
    assert rhythm_factor(user, 4) < 0.6    # 凌晨


def test_momentum_factor():
    user = {"last_spoken": NOW - 3600}  # 1 小时前刚聊过
    assert momentum_factor(user, NOW) > 1.2
    assert momentum_factor({"last_spoken": 0}, NOW) == 1.0
    assert momentum_factor({"last_spoken": NOW - 100 * 3600}, NOW) == 1.0


def test_settle_seeds_without_catchup():
    user = {}  # 没有 urge_at：只播种，不补算过去
    urge = settle(user, NOW, refill_hours=4.0, recent_talk_seconds=600.0)
    assert urge == 0.0
    assert user["urge_at"] == NOW


def test_settle_recent_talk_resets():
    user = {"urge": 3.0, "urge_at": NOW - 3600, "last_seen": NOW - 60}
    urge = settle(user, NOW, refill_hours=4.0, recent_talk_seconds=600.0)
    assert urge == 0.0  # 刚聊过：清零


def test_settle_accumulates_and_caps():
    user = {"urge": 0.0, "urge_at": NOW - 3600, "interest": 1.0}
    urge = settle(user, NOW, refill_hours=1.0, recent_talk_seconds=0.0)
    assert urge > 0.0
    # 停机 100 小时：只挪基准不补算
    user2 = {"urge": 1.0, "urge_at": NOW - 100 * 3600, "interest": 1.0}
    urge2 = settle(user2, NOW, refill_hours=1.0, recent_talk_seconds=0.0)
    assert urge2 == 1.0
    assert user2["urge_at"] == NOW


def test_settle_quiet_slows_growth():
    kwargs = dict(refill_hours=1.0, recent_talk_seconds=0.0)
    a = settle({"urge": 0.0, "urge_at": NOW - 3600, "interest": 0.8}, NOW, **kwargs)
    b = settle({"urge": 0.0, "urge_at": NOW - 3600, "interest": 0.8}, NOW,
               quiet=True, **kwargs)
    assert b < a


def test_fire_gate_range_and_effective():
    for _ in range(50):
        g = new_fire_gate()
        assert FIRE_THRESHOLD <= g <= FIRE_GATE_MAX
    user = {"fire_gate": 2.2, "no_reply_streak": 5}
    gate = effective_gate(user, URGE_CEILING)
    # 冷落抬升封顶 2 格 = +0.1
    assert abs(gate - 2.3) < 1e-9
    # 天花板压住门槛，防自锁
    assert effective_gate(user, 2.15) == 2.15


def test_after_send_reply_ignored_skip():
    user = {}
    after_send(user, NOW)
    assert user["urge"] == 0.0 and user["pending_result"] == "waiting"
    after_send(user, NOW + 10)  # 每次说完重抽门槛
    assert FIRE_THRESHOLD <= user["fire_gate"] <= FIRE_GATE_MAX

    after_reply(user, NOW + 100)
    assert user["no_reply_streak"] == 0 and user["pending_result"] == "replied"

    after_ignored(user, NOW + 200)
    assert user["no_reply_streak"] == 1
    assert user["last_ignored_at"] == NOW + 200
    assert user["interest"] >= 0.12  # 地板，不把人踩死

    # skip：部分保留，不作废积累
    user2 = {"urge": 2.0, "urge_at": NOW}
    after_skip(user2, NOW + 1)
    assert user2["urge"] == 1.7  # ×0.85
    assert "fire_gate" not in user2  # 不抬门槛（不记对方头上）

    # forgive_late：晚回也算回
    after_forgive = {"no_reply_streak": 3, "pending_since": 1.0}
    forgive_late(after_forgive, NOW)
    assert after_forgive["no_reply_streak"] == 0
    assert after_forgive["pending_result"] == "replied"


def test_decay_streak_anchor_is_last_ignored():
    user = {"no_reply_streak": 3, "last_ignored_at": NOW - 7 * 86400,
            "last_sent": NOW}  # last_sent 一直在刷新，不能当锚点
    decay_streak(user, NOW)
    assert user["no_reply_streak"] == 1  # 7 天退 2 格（3 天一格）
    assert user["last_ignored_at"] > NOW - 7 * 86400  # 锚点已推进


def test_mood_multiplier():
    assert mood_multiplier(energy=80, social_energy=80) > 1.0
    assert mood_multiplier(energy=5) == 0.30
    assert mood_multiplier(body={"asleep": "false"}) == 1.0   # 字符串不误判
    assert mood_multiplier(body={"asleep": "true"}) < 0.1
    assert mood_multiplier() == 1.0


def test_impulse_layer_quota_and_cooldown():
    t = [NOW]
    layer = ImpulseLayer(daily_max=2, cooldown_minutes=180, now=lambda: t[0])
    assert layer.quota_left() == 2
    pick = layer.pick()
    assert pick and pick["kind"] in IMPULSE_TEXTS
    assert layer.quota_left() == 1
    assert layer.cooldown_left() > 0
    assert layer.can_pick() is False
    t[0] += 181 * 60
    assert layer.can_pick() is True
    layer.pick()
    assert layer.quota_left() == 0
    assert layer.pick() is None  # 配额用尽：用不掉才是常态
    t[0] += 86400  # 跨天归零
    assert layer.quota_left() == 2


def test_impulse_texts_avoid_banned_phrases():
    # 上游被点名「很傻」的原文不能被请回来
    all_texts = " ".join(t for texts in IMPULSE_TEXTS.values() for t in texts)
    for banned in ("有点想你了", "在干嘛呢", "闲着没事，跟你说句话", "突然想找你聊两句"):
        assert banned not in all_texts