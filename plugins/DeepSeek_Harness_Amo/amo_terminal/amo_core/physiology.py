# -*- coding: utf-8 -*-
"""Terminal 生理适配器 (PhysiologyAdapter)。

职责：
- 连接 Medical 插件获取统一的 physiology_snapshot；
- 提供安全的无感降级 (fallback physiology)，若 Medical 插件未加载或异常绝不阻断 Terminal；
- 输出紧凑、不泄露原始激素数字、符合拟人设定的身体状态摘要 (prompt_summary)。
"""
from __future__ import annotations

import time
from typing import Any

try:
    from astrbot.api import logger
except Exception:
    import logging
    logger = logging.getLogger("amo.physiology")


def default_snapshot() -> dict[str, Any]:
    """Medical 不可用时的默认降级身体状态。"""
    return {
        "health": "健康",
        "period": {
            "day": 0,
            "phase": "非生理期",
            "pain": 0,
        },
        "hormones": {},
        "active_diseases": [],
        "symptoms": [],
        "energy": 60.0,
        "fatigue": 25.0,
        "stress": 25.0,
        "hunger_drive": 50.0,
        "active_drugs": [],
    }


def _local_period_fallback() -> dict[str, Any]:
    """Medical 不在时的本地生理期推算（menstrual_cycle 模块）。

    没记录/模块缺失时返回空 dict，调用方继续走 default_snapshot 的
    「非生理期」降级——这条线只加数据，绝不阻断。
    """
    try:
        import importlib.util as _ilu
        import os as _os

        root = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
        path = _os.path.join(root, "menstrual_cycle.py")
        if not _os.path.isfile(path):
            return {}
        spec = _ilu.spec_from_file_location("amo_menstrual_cycle", path)
        mod = _ilu.module_from_spec(spec)
        import sys as _sys
        _sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
        store = mod.CycleStore()
        if not store.starts():
            return {}
        snap = mod.period_snapshot(store)
        snap.pop("emotion", None)
        snap.pop("behaviors", None)
        return snap if isinstance(snap, dict) and snap else {}
    except Exception as exc:
        logger.debug("[amo_physio] 本地生理期推算降级: %s" % exc)
        return {}


class PhysiologyAdapter:
    def __init__(self, plugin) -> None:
        self.p = plugin
        self._cached_snapshot: dict[str, Any] | None = None
        self._cache_time: float = 0.0
        self._cache_ttl: float = 15.0  # 15 秒缓存，避免每句话重复跨插件调用

    def snapshot(self, force_refresh: bool = False) -> dict[str, Any]:
        """读取 Medical 的 physiology_snapshot，自带安全降级与短时缓存。"""
        now = time.time()
        if not force_refresh and self._cached_snapshot is not None and (now - self._cache_time < self._cache_ttl):
            return self._cached_snapshot

        snap = None
        try:
            med_getter = getattr(self.p, "_medical", None)
            medical = med_getter() if callable(med_getter) else None
            if medical is not None:
                getter = getattr(medical, "physiology_snapshot", None)
                if callable(getter):
                    data = getter()
                    if isinstance(data, dict) and data:
                        snap = data
        except Exception as exc:
            logger.debug("[amo_physio] 读取 Medical 生理快照失败: %s" % exc)

        if not snap:
            snap = default_snapshot()
            # Medical 不在：有本地经期记录就用本地推算补 period 这一格
            local = _local_period_fallback()
            if local:
                snap = dict(snap)
                snap["period"] = local

        self._cached_snapshot = snap
        self._cache_time = now
        return snap

    def prompt_summary(self, snap: dict[str, Any] | None = None) -> str:
        """生成提示词专用的身体状态摘要（严格限制在 2~4 行，绝对不包含原始激素名与数值）。"""
        snap = snap or self.snapshot()
        lines = []

        # 1. 身体基础精力与疲劳感
        fatigue = float(snap.get("fatigue", 25.0))
        energy = float(snap.get("energy", 60.0))
        stress = float(snap.get("stress", 25.0))

        if fatigue >= 60.0 or energy <= 35.0:
            lines.append("今天身体有一点疲惫，精力不足，恢复速度比平常慢。")
        elif fatigue >= 40.0:
            lines.append("今天身体微有倦意，恢复稍慢。")
        else:
            lines.append("身体状态良好，精力充沛。")

        # 2. 周期状态
        period = snap.get("period", {})
        phase = period.get("phase", "非生理期")
        day = period.get("day", 0)
        pain = period.get("pain", 0)
        if phase and phase != "非生理期":
            p_desc = f"目前处于{phase}（第{day}天）"
            if pain >= 4:
                p_desc += "，腹部隐隐坠痛、身体较为敏感"
            p_desc += "。"
            lines.append(p_desc)

        # 3. 疾病与症状
        diseases = snap.get("active_diseases", [])
        symptoms = snap.get("symptoms", [])
        if diseases:
            d_names = [d.get("name", d.get("slug", "")) for d in diseases if isinstance(d, dict)]
            lines.append("当前身体状况：" + "、".join(d_names) + "。")
        elif symptoms:
            lines.append("轻微症状：" + "、".join(symptoms[:3]) + "。")
        else:
            lines.append("无明显疾病。")

        # 4. 生理对心理倾向的弱影响
        if stress >= 55.0 and fatigue >= 40.0:
            lines.append("受身体疲倦和隐形压力影响，比平常更容易心烦敏感，但并非真想发火。")
        elif stress >= 50.0:
            lines.append("最近压力略高，对细微刺激稍微敏感。")

        return "\n".join(lines)
