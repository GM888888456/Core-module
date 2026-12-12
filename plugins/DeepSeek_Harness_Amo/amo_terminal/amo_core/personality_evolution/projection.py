# -*- coding: utf-8 -*-
"""三层人格投影（插件侧 · 只读消费侧）。

三层（与数据平台 ``amo_data/personality_evolution/layers.py`` 同构）：

* **CORE 核心人格**（高度稳定：身份认同/核心价值/基本原则/人格边界）
  —— 投影侧**只读**：没有修改入口；变化只能来自平台版本快照
  （且 CORE 变化必须带明确授权，蓝图 ⑥）。
* **LONG_TERM 长期人格**（缓慢演化：性格倾向/思维习惯/表达风格/兴趣/社会行为）
  —— 只随平台 ``apply_version`` 的版本快照更新（append-only 版本，
  旧版不可变；每版带 confidence 与 dissenting_evidence）。
* **IMMEDIATE_STATE 即时状态**（动态：情绪/心境/精力/压力/注意力/当前动机）
  —— 透明传递（``apply_state_delta`` 只更新这里）；**永不写回
  CORE/LONG_TERM**——一次经历不应直接改变长期人格，需重复/证据。

回复层消费 ``to_persona_fragment()``（与 psyche.persona_fragment 同语义：
输出结论不输出状态对象）；真源永远在数据平台，本对象只是投影缓存。
"""

from __future__ import annotations

import copy
from typing import Any, Callable

LAYER_CORE = "CORE"
LAYER_LONG_TERM = "LONG_TERM"
LAYER_IMMEDIATE_STATE = "IMMEDIATE_STATE"

# 即时状态维度（与平台 layers.py LAYER_FIELDS 一致）
IMMEDIATE_FACETS = (
    "emotion", "mood", "energy", "stress", "attention", "current_motivation",
)


class PersonalityProjection:
    """三层人格投影缓存（线程内单例语义；不持真源）。"""

    def __init__(
        self,
        *,
        subject_id: str = "",
        immediate_provider: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self.subject_id = subject_id
        self._core: dict[str, Any] = {}
        self._long_term: dict[str, Any] = {}
        self._immediate: dict[str, Any] = {}
        self._immediate_provider = immediate_provider
        self._current_version = 0
        self._confidence: float | None = None
        self._dissenting_evidence: list[dict[str, Any]] = []
        self._last_reason = ""

    # -- 读取 -----------------------------------------------------------------
    @property
    def current_version(self) -> int:
        return self._current_version

    @property
    def confidence(self) -> float | None:
        """当前长期人格版本的置信度（不确定性保留：永远 <1 或有反方证据）。"""
        return self._confidence

    @property
    def dissenting_evidence(self) -> list[dict[str, Any]]:
        """当前版本保留的反方证据（可查；不因新证据被静默丢弃）。"""
        return list(self._dissenting_evidence)

    def core(self) -> dict[str, Any]:
        """核心人格（只读副本；投影侧永不修改）。"""
        return copy.deepcopy(self._core)

    def long_term(self) -> dict[str, Any]:
        """长期人格（只读副本；只随版本快照变化）。"""
        return copy.deepcopy(self._long_term)

    def immediate(self) -> dict[str, Any]:
        """即时状态（动态；优先取 provider 实时值，否则最近一次 state_delta）。"""
        if self._immediate_provider is not None:
            try:
                live = self._immediate_provider()
                if isinstance(live, dict) and live:
                    return dict(live)
            except Exception:
                pass
        return dict(self._immediate)

    def layers(self) -> dict[str, Any]:
        """三层视图（回复/诊断消费；即时状态为动态投影，不进版本）。"""
        return {
            LAYER_CORE: self.core(),
            LAYER_LONG_TERM: self.long_term(),
            LAYER_IMMEDIATE_STATE: self.immediate(),
        }

    # -- 更新 -----------------------------------------------------------------
    def apply_version(self, version: dict[str, Any]) -> bool:
        """应用平台人格版本快照（append-only：只接受更高版本）。

        返回是否应用。拒绝：版本不递增（旧版不可变/重复版本）、
        缺 layers_snapshot；快照中即时状态相关键一律忽略（动态层不冻结）。
        """
        if not isinstance(version, dict):
            return False
        try:
            new_version = int(version.get("version") or 0)
        except (TypeError, ValueError):
            return False
        if new_version <= self._current_version:
            return False  # 旧版/重复版本：不覆盖当前投影
        snapshot = version.get("layers_snapshot")
        if not isinstance(snapshot, dict):
            return False

        core_section = snapshot.get("core")
        long_section = snapshot.get("long_term")
        next_core = copy.deepcopy(self._core)
        next_long = copy.deepcopy(self._long_term)
        if isinstance(core_section, dict):
            next_core.update(copy.deepcopy(core_section))
        if isinstance(long_section, dict):
            next_long.update(copy.deepcopy(long_section))
        # 防御：快照里混入即时状态维度 → 丢弃（层隔离，不穿透）
        for facet in IMMEDIATE_FACETS:
            next_core.pop(facet, None)
            next_long.pop(facet, None)

        self._core = next_core
        self._long_term = next_long
        self._current_version = new_version
        try:
            self._confidence = float(version.get("confidence"))
        except (TypeError, ValueError):
            self._confidence = None
        dissenting = version.get("dissenting_evidence")
        self._dissenting_evidence = (
            copy.deepcopy(dissenting) if isinstance(dissenting, list) else []
        )
        self._last_reason = str(version.get("reason") or "")
        return True

    def apply_state_delta(self, state_delta: dict[str, Any]) -> None:
        """即时状态变化：只更新即时层；**永不**触碰 CORE/LONG_TERM。

        （蓝图 ⑦：状态变化 ≠ 人格变化；单次经历不直接改长期人格。）
        """
        if not isinstance(state_delta, dict) or not state_delta:
            return
        for facet, value in state_delta.items():
            if facet in IMMEDIATE_FACETS:
                self._immediate[facet] = value

    def to_persona_fragment(self) -> dict[str, Any]:
        """回复层消费的人格片段（输出结论，不输出状态对象；内外分离由
        平台 expression_hint 负责，这里只给内部投影）。"""
        long_term = self.long_term()
        immediate = self.immediate()
        fragment: dict[str, Any] = {
            "subject_id": self.subject_id,
            "persona_version": self._current_version,
            "core": self.core(),
            "long_term": long_term,
            "immediate_facets": {
                facet: immediate.get(facet)
                for facet in IMMEDIATE_FACETS
                if facet in immediate
            },
        }
        if self._confidence is not None:
            fragment["confidence"] = self._confidence
        if self._dissenting_evidence:
            fragment["dissenting_evidence_count"] = len(self._dissenting_evidence)
        if self._last_reason:
            fragment["last_evolution_reason"] = self._last_reason
        return fragment

    def load_latest_version(self, versions: list[dict[str, Any]]) -> bool:
        """从平台版本列表（新→旧）取最新版应用；空列表返回 False。"""
        if not isinstance(versions, list):
            return False
        for version in versions:
            if isinstance(version, dict) and int(version.get("version") or 0) > self._current_version:
                return self.apply_version(version)
        return False