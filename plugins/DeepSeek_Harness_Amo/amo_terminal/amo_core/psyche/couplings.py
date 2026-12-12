# -*- coding: utf-8 -*-
"""模块间影响关系（闭环骨架，2026-12-07）。

    记忆 ──→ 情绪 ──→ 判断 ──→ 行动
     ↑                          │
     └──── 认知/人格 ←── 新经历 ←─┘

全部是纯函数：输入状态切片 + 事件参数，输出新的状态切片/提案。
不碰 IO、不碰时钟以外的全局，便于单测「模块影响闭环」。

系数集中在 COUPLING 里，后续调参不改逻辑。
"""

from __future__ import annotations

import math
import time

from .state import DRIVE_RISE_PER_MIN, clamp

COUPLING = {
    # 记忆→情绪：想起某事影响心情
    "memory_mood_valence": 0.30,     # 满强度记忆的 valence 冲击上限
    "memory_mood_arousal": 0.18,
    "memory_half_life_sec": 6 * 3600.0,
    # 情绪→判断：心情影响判断倾向（偏置，不覆盖既有立场）
    "mood_stance_bias": 0.25,
    "mood_confidence_bias": 0.10,
    # 判断→行动：立场强烈度转化为主动性的系数
    "stance_action_gain": 0.35,
    # 行动→经历→人格：特质漂移步长（长期演化，单次极小）
    "trait_drift_step": 0.012,
    # 信任随承诺兑现/失信的变化
    "trust_kept": 0.08,
    "trust_broken": 0.15,
    "trust_interaction": 0.02,
    # 情绪衰减时间常数（向基线回归）
    "mood_tau_sec": 2 * 3600.0,
}


# ---------------------------------------------------------------------------
# ① 记忆 → 情绪
# ---------------------------------------------------------------------------

def memory_to_mood(state, mem: dict, *, now: float = 0.0) -> dict:
    """想起一段带情绪色彩的记忆 → mood 偏移。mem: {valence, intensity, at, tag}"""
    now = float(now or time.time())
    valence = clamp(mem.get("valence", 0.0))
    intensity = clamp(mem.get("intensity", 0.5), 0.0, 1.0)
    at = float(mem.get("at") or now)
    age = max(0.0, now - at)
    decay = 0.5 ** (age / COUPLING["memory_half_life_sec"])
    strength = intensity * decay
    dv = COUPLING["memory_mood_valence"] * strength * valence
    da = COUPLING["memory_mood_arousal"] * strength * abs(valence)
    before = (state.mood["valence"], state.mood["arousal"])
    state.shift_mood(dv, da, dominant=str(mem.get("tag") or ""), now=now)
    return {
        "delta_valence": state.mood["valence"] - before[0],
        "delta_arousal": state.mood["arousal"] - before[1],
        "strength": strength,
    }


# ---------------------------------------------------------------------------
# ② 情绪 → 判断
# ---------------------------------------------------------------------------

def mood_to_judgment(state, judgment: dict, *, mood: dict | None = None) -> dict:
    """当前心情对某判断的**倾向偏置**（不写回 judgments，立场仍是她自己的）。

    心情差 → 更挑剔（stance 下偏、confidence 升）；心情好 → 更宽容。
    返回 {stance, confidence, agree_with_user?} 供判断→行动使用。
    """
    mood = mood or state.mood
    base_stance = clamp(judgment.get("stance", 0.0))
    base_conf = clamp(judgment.get("confidence", 0.5), 0.0, 1.0)
    val = clamp(mood.get("valence", 0.0))
    stance = clamp(base_stance + COUPLING["mood_stance_bias"] * val)
    # 心情差 → 更笃定（也更挑剔）；心情好 → 判断松动一点
    conf = clamp(base_conf - COUPLING["mood_confidence_bias"] * val, 0.0, 1.0)
    return {"stance": stance, "confidence": conf,
            "base_stance": base_stance, "base_confidence": base_conf}


def lesson_effect(state, topic: str) -> float:
    """教训对某话题判断置信度的折损（从后果学习，目标⑧）。"""
    topic = str(topic or "")
    eff = 0.0
    for x in state.lessons:
        if x.get("topic") == topic:
            eff += 0.10 * float(x.get("weight") or 1.0)
    return min(0.5, eff)


# ---------------------------------------------------------------------------
# ③ 判断 → 行动（主动性提案）
# ---------------------------------------------------------------------------

def drive_pressure(state, *, now: float = 0.0) -> dict:
    """动机压力：超过 0.6 的动机产生行动冲动。"""
    out = {}
    for k, v in state.drives.items():
        out[k] = {"level": v, "pressure": max(0.0, v - 0.6) / 0.4}
    return out


def judgment_to_action(state, *, now: float = 0.0, umo: str = "") -> list:
    """状态 → 主动行动提案列表（目标⑦：不只等输入）。

    提案来源：未兑现承诺 > 高动机+信任的主动联络 > 强判断的表达冲动。
    """
    now = float(now or time.time())
    proposals = []

    # a) 承诺追踪：到期未兑现 → 最高优先
    for c in state.open_commitments():
        due = c.get("due")
        overdue = due is not None and float(due) <= now
        proposals.append({
            "kind": "fulfill_commitment",
            "target": c.get("to") or umo,
            "commitment_id": c.get("id"),
            "urgency": 1.0 if overdue else 0.5,
            "why": "承诺到期未兑现" if overdue else "承诺待兑现",
        })

    # b) 动机压力 + 关系信任 → 主动联络
    pres = drive_pressure(state, now=now)
    conn = pres.get("connection", {}).get("pressure", 0.0)
    if umo:
        trust = clamp(state.trust_of(umo).get("level", 0.5), 0.0, 1.0)
        if conn > 0.25 and trust >= 0.4:
            proposals.append({
                "kind": "reach_out",
                "target": umo,
                "urgency": round(conn * trust, 3),
                "why": "联络动机高且信任足够",
            })

    # c) 强烈判断 + 心情偏置 → 表达不同意见（目标②③）
    for topic, j in list(state.judgments.items()):
        eff = mood_to_judgment(state, j)
        strength = abs(eff["stance"]) * eff["confidence"]
        if strength >= 0.55:
            proposals.append({
                "kind": "voice_stance",
                "target": topic,
                "urgency": round(strength * COUPLING["stance_action_gain"] * 2, 3),
                "why": "判断强烈，值得主动表达",
            })

    proposals.sort(key=lambda p: -float(p.get("urgency") or 0.0))
    return proposals


# ---------------------------------------------------------------------------
# ④ 行动 → 新经历 → 认知/人格调整（闭环回边）
# ---------------------------------------------------------------------------

def outcome_to_experience(state, outcome: dict, *, now: float = 0.0) -> dict:
    """一次行动的结果写回状态：信任、经历、教训、特质漂移。

    outcome: {kind, ok, umo?, topic?, note?, lesson?}
    返回本次调整摘要（供测试断言闭环发生）。
    """
    now = float(now or time.time())
    ok = bool(outcome.get("ok"))
    umo = str(outcome.get("umo") or "")
    topic = str(outcome.get("topic") or "")
    kind = str(outcome.get("kind") or "")
    summary = {
        "trust_delta": 0.0, "lesson_added": None, "opinion_changed": None,
        "trait_delta": 0.0,
    }

    # 信任随结果变化（目标⑥：关系产生不同信任）
    if umo:
        row = state.trust.setdefault(umo, {"level": 0.5, "events": 0})
        if kind == "commitment":
            d = COUPLING["trust_kept"] if ok else -COUPLING["trust_broken"]
        else:
            d = COUPLING["trust_interaction"] * (1.0 if ok else -1.0)
        row["level"] = clamp(float(row.get("level", 0.5)) + d, 0.0, 1.0)
        row["events"] = int(row.get("events") or 0) + 1
        row["updated_at"] = now
        summary["trust_delta"] = d

    # 经历入环形缓冲
    ep = state.add_episode(
        kind or "action",
        str(outcome.get("note") or ("完成了 " + kind if ok else "搞砸了 " + kind)),
        at=now, valence=0.6 if ok else -0.6,
        payload={"umo": umo, "topic": topic},
    )
    summary["episode"] = ep

    # 失败 → 教训（目标⑧：允许犯错并从后果学习）
    if not ok and outcome.get("lesson"):
        summary["lesson_added"] = state.add_lesson(
            str(outcome.get("note") or kind), str(outcome.get("lesson")),
            at=now, topic=topic)

    # 强负面经历 → 观点微调 + 特质漂移（长期演化）
    if not ok:
        if topic:
            j = state.judgment(topic)
            new_stance = clamp(j.get("stance", 0.0) - 0.10)
            changed = state.record_opinion(topic, new_stance, at=now,
                                           note="受负面经历影响")
            if changed:
                summary["opinion_changed"] = changed
        step = COUPLING["trait_drift_step"]
        state.traits["caution"] = clamp(state.traits["caution"] + step, 0.0, 1.0)
        state.traits["warmth"] = clamp(state.traits["warmth"] - step * 0.5, 0.0, 1.0)
        summary["trait_delta"] = step

    # 持续正面经历 → 信任外溢为温度（warmth 缓慢上漂）
    if ok and state.traits["warmth"] < 0.95:
        state.traits["warmth"] = clamp(
            state.traits["warmth"] + COUPLING["trait_drift_step"] * 0.5, 0.0, 1.0)
        summary["trait_delta"] = COUPLING["trait_drift_step"] * 0.5

    return summary


# ---------------------------------------------------------------------------
# 自然演化：情绪衰减 + 动机积压（每次 tick 调用）
# ---------------------------------------------------------------------------

def evolve(state, *, now: float = 0.0) -> dict:
    """把状态向「现在」推进一步：情绪回归基线、未满足动机上升。"""
    now = float(now or time.time())
    dt = max(0.0, now - float(state.tick_at or now))
    if dt <= 0:
        return {"dt": 0.0}
    summary = {"dt": dt, "mood_decay": 0.0, "drive_rise": {}}

    # 情绪指数衰减回基线
    tau = COUPLING["mood_tau_sec"]
    k = math.exp(-dt / tau)
    base_v, base_a = 0.0, 0.25
    old_v = state.mood["valence"]
    state.mood["valence"] = clamp(base_v + (old_v - base_v) * k)
    state.mood["arousal"] = clamp(
        base_a + (state.mood["arousal"] - base_a) * k, 0.0, 1.0)
    summary["mood_decay"] = state.mood["valence"] - old_v

    # 动机随时间积压（未被满足的代价）
    minutes = dt / 60.0
    for kname, rate in DRIVE_RISE_PER_MIN.items():
        before = state.drives.get(kname, 0.0)
        state.drives[kname] = clamp(before + rate * minutes, 0.0, 1.0)
        summary["drive_rise"][kname] = state.drives[kname] - before

    state.touch(now)
    return summary


def satisfy_drive(state, name: str, amount: float = 0.3) -> None:
    """动机被满足（如聊过了、休息了）→ 压力下降。"""
    name = str(name or "")
    if name in state.drives:
        state.drives[name] = clamp(state.drives[name] - abs(float(amount)), 0.0, 1.0)


__all__ = [
    "COUPLING", "memory_to_mood", "mood_to_judgment", "lesson_effect",
    "drive_pressure", "judgment_to_action", "outcome_to_experience",
    "evolve", "satisfy_drive",
]