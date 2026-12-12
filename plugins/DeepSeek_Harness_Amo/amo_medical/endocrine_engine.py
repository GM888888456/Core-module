# -*- coding: utf-8 -*-
"""纯 Python 内分泌引擎 (EndocrineEngine)。

职责与设计约束：
- 纯计算 + 状态，不直接绑定 AstrBot 运行时；
- 维护 14 种激素状态、脉冲 decay、昼夜节律、疾病反馈；
- 严格单向消费 Medical period_info，不自行计算月经周期；
- 导出结构化 physiology_snapshot()。
"""
from __future__ import annotations

import math
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

try:
    from .endocrine_data import (
        DISEASE_ALIASES,
        DISEASES,
        DRUGS,
        ESTRADIOL_CYCLE_POINTS,
        HORMONES,
        PROGESTERONE_CYCLE_POINTS,
    )
except ImportError:
    from endocrine_data import (
        DISEASE_ALIASES,
        DISEASES,
        DRUGS,
        ESTRADIOL_CYCLE_POINTS,
        HORMONES,
        PROGESTERONE_CYCLE_POINTS,
    )
def _interpolate_cycle(day: float, points: list[tuple[int, float]]) -> float:
    """根据周期天数（1~28）进行线性分段插值。"""
    if not points:
        return 30.0
    day = max(1.0, min(28.0, float(day)))
    for i in range(len(points) - 1):
        d1, v1 = points[i]
        d2, v2 = points[i + 1]
        if d1 <= day <= d2:
            ratio = (day - d1) / (d2 - d1)
            return v1 + ratio * (v2 - v1)
    return points[-1][1]


@dataclass
class EndocrineState:
    """内分泌持久化状态。"""
    hormones: dict[str, float] = field(default_factory=dict)
    pulses: dict[str, float] = field(default_factory=dict)
    disease_severities: dict[str, float] = field(default_factory=dict)
    active_drugs: dict[str, float] = field(default_factory=dict)  # drug_id -> expire_ts
    last_tick: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> EndocrineState:
        if not isinstance(data, dict):
            return cls()
        return cls(
            hormones=dict(data.get("hormones") or {}),
            pulses=dict(data.get("pulses") or {}),
            disease_severities=dict(data.get("disease_severities") or {}),
            active_drugs=dict(data.get("active_drugs") or {}),
            last_tick=float(data.get("last_tick") or 0.0),
        )


class EndocrineEngine:
    """内分泌引擎核心。"""

    def __init__(self, state: EndocrineState | None = None) -> None:
        self.state = state or EndocrineState()
        self._ensure_baseline()

    def _ensure_baseline(self) -> None:
        """确保所有已知激素都有初始底数。"""
        for hid, meta in HORMONES.items():
            if hid not in self.state.hormones:
                self.state.hormones[hid] = float(meta.get("baseline", 35.0))
            if hid not in self.state.pulses:
                self.state.pulses[hid] = 0.0
        if self.state.last_tick <= 0.0:
            self.state.last_tick = time.time()

    def get_canonical_disease_slug(self, name_or_slug: str) -> str:
        """解析疾病的标准 slug。"""
        clean = str(name_or_slug or "").strip()
        return DISEASE_ALIASES.get(clean, clean)

    def tick(self, now: float | None = None, period_info: dict | None = None) -> None:
        """时间步进推进：脉冲衰减、昼夜节律重算、月经周期映射与疾病反馈。"""
        now_ts = time.time() if now is None else float(now)
        dt = max(0.0, now_ts - self.state.last_tick)
        self.state.last_tick = now_ts

        dt_min = dt / 60.0

        # 1. 脉冲半衰衰减 (指数衰减)
        for hid, pulse_val in list(self.state.pulses.items()):
            if abs(pulse_val) < 0.01:
                self.state.pulses[hid] = 0.0
                continue
            half_life = float(HORMONES.get(hid, {}).get("half_life_min", 60.0))
            decay_factor = math.exp(-math.log(2.0) * (dt_min / half_life))
            self.state.pulses[hid] = pulse_val * decay_factor

        # 2. 清理过期的活跃药物
        for drug_id, expire_ts in list(self.state.active_drugs.items()):
            if now_ts >= expire_ts:
                self.state.active_drugs.pop(drug_id, None)

        # 3. 昼夜节律与周期基准计算
        dt_obj = datetime.fromtimestamp(now_ts)
        hour_fraction = dt_obj.hour + dt_obj.minute / 60.0

        cycle_day = 14.0
        if isinstance(period_info, dict) and period_info.get("day"):
            cycle_day = float(period_info["day"])

        for hid, meta in HORMONES.items():
            base = float(meta.get("baseline", 35.0))
            # 周期耦合：E2 与 P4 从 period_info 曲线插值取基准
            if meta.get("cycle_coupled"):
                if hid == "estradiol":
                    base = _interpolate_cycle(cycle_day, ESTRADIOL_CYCLE_POINTS)
                elif hid == "progesterone":
                    base = _interpolate_cycle(cycle_day, PROGESTERONE_CYCLE_POINTS)

            # 昼夜波动: sin 正弦波 (峰值与低谷)
            peak_hour = float(meta.get("diurnal_peak", 12.0))
            amp = float(meta.get("diurnal_amp", 0.0))
            # 24小时周期: (hour - peak + 6) / 24 * 2pi 令 peak 时为 +1
            phase_rad = (hour_fraction - peak_hour + 6.0) * (2.0 * math.pi / 24.0)
            diurnal_offset = amp * math.sin(phase_rad)

            # 疾病持续对激素的拉扯作用
            disease_offset = 0.0
            for dslug, severity in self.state.disease_severities.items():
                if severity <= 0.0:
                    continue
                dmeta = DISEASES.get(dslug, {})
                effects = dmeta.get("hormone_effects", {})
                if hid in effects:
                    # 严重度比例 0~100 -> 0.0~1.0
                    disease_offset += float(effects[hid]) * (severity / 100.0)

            # 合成当前激素水平 = 基准 + 昼夜 + 疾病偏移 + 脉冲
            current = base + diurnal_offset + disease_offset + self.state.pulses.get(hid, 0.0)
            # 钳位
            min_v = float(meta.get("min", 0.0))
            max_v = float(meta.get("max", 100.0))
            self.state.hormones[hid] = round(max(min_v, min(max_v, current)), 2)

    def push_pulse(self, hormone_id: str, delta: float) -> None:
        """向某个激素注入脉冲刺激（如剧烈情绪、惊吓、急症）。"""
        hid = hormone_id.lower()
        if hid in HORMONES:
            self.state.pulses[hid] = round(self.state.pulses.get(hid, 0.0) + float(delta), 2)

    def apply_drug(self, drug_id: str, duration_hours: float | None = None) -> bool:
        """应用一种药物干预。"""
        drug_id = drug_id.strip()
        meta = DRUGS.get(drug_id)
        if not meta:
            return False
        effects = meta.get("effects", {})
        for hid, delta in effects.items():
            self.push_pulse(hid, delta)
        dur = float(duration_hours or meta.get("duration_hours", 4.0))
        self.state.active_drugs[drug_id] = time.time() + dur * 3600.0
        return True

    def set_disease_severity(self, disease_slug: str, severity: float) -> None:
        """设置某种疾病的严重度 (0~100)。"""
        slug = self.get_canonical_disease_slug(disease_slug)
        sev = max(0.0, min(100.0, float(severity)))
        if sev <= 0.0:
            self.state.disease_severities.pop(slug, None)
        else:
            self.state.disease_severities[slug] = round(sev, 1)

    def active_diseases(self) -> list[dict[str, Any]]:
        """获取当前活跃的内分泌疾病列表。"""
        results = []
        for slug, sev in self.state.disease_severities.items():
            if sev > 0:
                meta = DISEASES.get(slug, {})
                results.append({
                    "slug": slug,
                    "name": meta.get("name", slug),
                    "severity": sev,
                    "symptoms": meta.get("symptoms", []),
                    "description": meta.get("description", ""),
                })
        return results

    def physiology_snapshot(self, period_info: dict | None = None, health_state: dict | None = None) -> dict[str, Any]:
        """生成统一的生理快照数据。"""
        h = self.state.hormones

        # 派生计算综合指标
        # 疲劳度 (0~100): 褪黑素偏高、甲减、皮质醇耗竭均加重疲劳
        fatigue = 25.0
        fatigue += max(0.0, (h.get("melatonin", 15.0) - 25.0) * 0.8)
        fatigue += max(0.0, (45.0 - h.get("t4", 50.0)) * 0.9)
        fatigue += max(0.0, (h.get("cortisol", 35.0) - 60.0) * 0.5)

        # 压力感 (0~100): 皮质醇与肾上腺素主导
        stress = (h.get("cortisol", 35.0) * 0.6) + (h.get("epinephrine", 20.0) * 0.4)

        # 精力水平 (0~100): T4 与 睾酮 提升精力，疲劳与极高压力扣减精力
        energy = 60.0 + (h.get("t4", 50.0) - 50.0) * 0.5 + (h.get("testosterone", 30.0) - 30.0) * 0.4 - fatigue * 0.4

        # 饥饿/食欲敏感度 (0~100): 瘦素抑制食欲，胰岛素波动拉高食欲
        hunger_drive = max(0.0, min(100.0, 50.0 + (h.get("insulin", 35.0) - 35.0) * 0.8 - (h.get("leptin", 40.0) - 40.0) * 0.9))

        p_info = period_info or {}
        h_info = health_state or {}

        # 收集当前主要症状
        symptoms = []
        for d in self.active_diseases():
            symptoms.extend(d.get("symptoms", []))
        if p_info.get("pain", 0) >= 4:
            symptoms.append("轻微经期腹坠痛")

        return {
            "health": h_info.get("status", "健康"),
            "period": {
                "day": p_info.get("day", 0),
                "phase": p_info.get("phase", "非生理期"),
                "pain": p_info.get("pain", 0),
            },
            "hormones": {k: round(v, 1) for k, v in h.items()},
            "active_diseases": self.active_diseases(),
            "symptoms": list(set(symptoms)),
            "energy": round(max(0.0, min(100.0, energy)), 1),
            "fatigue": round(max(0.0, min(100.0, fatigue)), 1),
            "stress": round(max(0.0, min(100.0, stress)), 1),
            "hunger_drive": round(hunger_drive, 1),
            "active_drugs": list(self.state.active_drugs.keys()),
        }
