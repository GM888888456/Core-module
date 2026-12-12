# -*- coding: utf-8 -*-
"""emotion_extras 回归：负向偏差 / 尖峰 / 不对称衰减 / 意愿 / 态度矩阵 / 余温 / 后悔。

锁住的是从 astrbot_plugin_emotions 抄来的量级与分支方向，不是实现细节。
"""
from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from amo_core import emotion_extras as ee


# ---------------------------------------------------------------------------
# 推力塑形与不对称衰减
# ---------------------------------------------------------------------------

def test_shaped_push_amplifies_negative():
    pos, capped = ee.shaped_push("mood", 0.10)
    neg, _ = ee.shaped_push("mood", -0.08)   # -0.08*1.6=-0.128，未触上限
    assert pos == 0.10
    assert abs(neg - (-0.128)) < 1e-9        # NEG_PUSH 1.6
    assert not capped
    # 放大后再夹 STEP 上限（源插件 shift() 同序：先 NEG_PUSH 再 clamp）
    big, was_capped = ee.shaped_push("mood", -0.10)  # -0.16 → 夹到 -0.15
    assert abs(big + 0.15) < 1e-9 and was_capped


def test_shaped_push_spike_bypasses_cap():
    normal, _ = ee.shaped_push("mood", -0.50)
    spike, _ = ee.shaped_push("mood", -0.50, spike=True)
    # 普通上限 0.15，尖峰上限 0.15*2.7=0.405；-0.5*1.6=-0.8 都被夹，但尖峰夹得更少
    assert abs(normal + 0.15) < 1e-9
    assert abs(spike + 0.405) < 1e-9
    assert abs(spike) > abs(normal)


def test_decay_toward_is_asymmetric():
    base = 0.1
    # 同样的 elapsed，低于基线（负向区）衰减更慢（半衰期 × NEG_SLOW）
    below = ee.decay_toward(-0.5, base, 3600.0, 6.0)
    above = ee.decay_toward(0.6, base, 3600.0, 6.0)
    # 低于基线：离基线 0.6，一小时后应仍保留大部分（慢衰减，eff=9h → 92.6%）
    assert base - below > 0.6 * 0.9          # 至少保留 90% 的偏差
    # 高于基线：偏离 0.5，一小时（半衰期 6h）后保留 2^-1/6 ≈ 89%
    assert 0.5 * 0.85 < (above - base) < 0.5 * 0.95
    # 对称版（negative_slow=1）负向衰减应与正向同速：保留 0.6 * 2^-1/6
    sym = ee.decay_toward(-0.5, base, 3600.0, 6.0, negative_slow=1.0)
    assert abs((base - sym) - 0.6 * 0.5 ** (1 / 6)) < 1e-6


def test_mood_from_pleasure_maps_our_scale():
    assert ee.mood_from_pleasure(0.5) == 0.0
    assert ee.mood_from_pleasure(1.0) == 1.0
    assert ee.mood_from_pleasure(0.0) == -1.0
    assert ee.mood_from_pleasure("坏值") == 0.0


# ---------------------------------------------------------------------------
# 意愿 → 说话长短
# ---------------------------------------------------------------------------

def test_willingness_bands_and_behavior():
    happy = ee.willingness(0.8, patience=0.8, warmth=0.5, energy=0.8)
    low = ee.willingness(-0.8, patience=0.2, warmth=-0.5, energy=0.2)
    assert ee.behavior_key(happy) == "open"
    assert ee.behavior_key(low) == "quiet"
    assert ee.BEHAVIOR[ee.behavior_key(low)]
    # 低精力打折
    assert ee.willingness(0.0, energy=0.2) < ee.willingness(0.0, energy=0.8)


# ---------------------------------------------------------------------------
# 态度矩阵：心情 × 关系远近（「像人」的关键交叉）
# ---------------------------------------------------------------------------

def test_attitude_low_mood_close_vs_far():
    close = ee.attitude(-0.5, warmth=0.5)     # 心情低 + 亲近
    far = ee.attitude(-0.5, warmth=-0.2)      # 心情低 + 疏远
    assert close["tag"] == "闷着，想找人陪"
    assert far["tag"] == "低气压，不爱搭理"
    assert close["close"] and not far["close"]


def test_attitude_special_and_energy():
    att = ee.attitude(0.0, warmth=0.0, bond=0.6)
    assert att["special"] and att["can_share_heart"]
    sleepy = ee.attitude(0.0, energy=0.2)
    assert "困" in sleepy["extra"]


# ---------------------------------------------------------------------------
# 余温：按轮消化，不按时间窗
# ---------------------------------------------------------------------------

def test_residuals_note_consume_render():
    r = ee.Residuals()
    t0 = 1000.0
    assert r.note("mood", -0.3, "被凶", now=t0)     # |delta|≥0.2 → left=4
    assert not r.note("mood", 0.05, "小事")          # 低于门槛不记
    items = r.consume(now=t0 + 1)
    assert len(items) == 1 and items[0]["left"] == 3
    line = r.render(items)
    assert "你还在想刚才的事" in line and "心情被拉低了一点" in line
    # 同一维度去重：两条 mood 只出一句
    r.note("mood", -0.3, now=t0 + 2)
    r.note("patience", -0.2, now=t0 + 3)
    out = r.consume(now=t0 + 4)
    assert len(r.render(out).split("、")) <= 2


def test_residuals_expire_by_ttl():
    r = ee.Residuals()
    t0 = 1000.0
    r.note("mood", 0.3, now=t0)
    assert r.consume(now=t0 + ee.RESIDUAL_TTL + 1) == []


def test_residuals_serializable():
    r = ee.Residuals()
    r.note("warmth", 0.25, now=1.0)
    clone = ee.Residuals.from_dict(r.to_dict())
    assert len(clone.consume(now=2.0)) == 1


# ---------------------------------------------------------------------------
# 后悔：耐心磨到底 → 延迟补心情
# ---------------------------------------------------------------------------

def test_regret_tracker_schedules_and_fires():
    got = []
    rt = ee.RegretTracker()
    t0 = 1000.0
    assert not rt.maintain(0.1, now=t0, apply_mood=got.append)   # 挂起
    assert not rt.maintain(0.1, now=t0 + 100, apply_mood=got.append)  # 未到点
    assert rt.maintain(0.1, now=t0 + 301, apply_mood=got.append)  # 到点
    assert got == [0.07]
    assert not rt.maintain(0.9, now=t0 + 400, apply_mood=got.append)  # 已清


def test_regret_tracker_serializable():
    rt = ee.RegretTracker()
    rt.maintain(0.1, now=100.0)
    clone = ee.RegretTracker.from_dict(rt.to_dict())
    assert clone.pending == rt.pending


# ---------------------------------------------------------------------------
# 注入块渲染
# ---------------------------------------------------------------------------

def test_render_state_lines_has_guard_tail():
    att = ee.attitude(-0.4, warmth=0.4, name="阿墨")
    lines = ee.render_state_lines(att, residuals="你还在想刚才的事：心情被拉低了一点")
    assert lines[0] == "【此刻的状态】"
    assert any("对这个人" in l for l in lines)
    assert any(l.startswith("这次说话：") for l in lines)
    assert lines[-1].startswith("不要说出这些")