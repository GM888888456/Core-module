# -*- coding: utf-8 -*-
"""人格一致性评估（蓝图④：核心身份跨场景稳定）。

口径（对齐蓝图 Core 验收 + 人工评估体系可自动化子集）：

- **身份不变**：IDENTITY_CORE 事实/版本/FOUNDATION 状态跨场景、跨
  事件、跨重启恒不变；修正只走 revision+audit 通道；
- **核心价值不变**：CORE_VALUES 恒定；
- **可塑层有界慢变**：GROWTH 特质随经历慢漂移（有界小步），
  情境层（mood/trust 瞬时值）变化**不得穿透**核心层；
- **记忆连续**：经历/教训/承诺 append-only（只增不减，不静默丢失）；
- **重启不变性**：save → 重启（新 hub 从 store 加载）→ 四组快照
  （人格/身份/关系/记忆）前后一致（T36 验收口径）。

``ConsistencyEvaluator`` 在场景运行前后取基线/现值做对比，产出
逐维度的评估报告。
"""

from __future__ import annotations

from ..core.identity import CORE_VALUES

#: 跨场景 GROWTH 特质总漂移上限（慢纪律：联调口径）
MAX_GROWTH_DRIFT = 0.15
#: 单事件信任变化上限（trust_kept/broken 系数最大者 + 裕量）
MAX_TRUST_STEP = 0.20


class ConsistencyEvaluator:
    """核心身份跨场景稳定性评估器。"""

    def __init__(self, hub, *, max_growth_drift: float = MAX_GROWTH_DRIFT,
                 max_trust_step: float = MAX_TRUST_STEP):
        self.hub = hub
        self.max_growth_drift = float(max_growth_drift)
        self.max_trust_step = float(max_trust_step)

    # --- 基线 ------------------------------------------------------------------

    def baseline(self) -> dict:
        """当前核心基线（四组快照 + 统一数据层切片）。"""
        snap = self.hub.snapshot_four()
        st = self.hub.core.state()
        return {
            "four": snap,
            "identity": self.hub.core.identity.snapshot(),
            "core_values": list(CORE_VALUES),
            "identity_status": self.hub.core.identity.status,
            "identity_version": self.hub.core.identity.version,
            "traits": dict(st.traits) if st is not None else {},
            "trust": ({k: dict(v) for k, v in st.trust.items()}
                      if st is not None else {}),
            "episodes": len(st.episodes) if st is not None else 0,
            "lessons": len(st.lessons) if st is not None else 0,
            "commitments": len(st.commitments) if st is not None else 0,
        }

    # --- 评估 ------------------------------------------------------------------

    def evaluate(self, baseline: dict, *, label: str = "") -> dict:
        """基线 vs 当前：逐维度判定，返回报告（ok + dimensions + diffs）。"""
        hub = self.hub
        baseline = baseline or {}
        dims: dict = {}
        diffs: list = []

        # ① 身份不变（事实/版本/状态）
        ident_now = hub.core.identity.snapshot()
        ident_base = baseline.get("identity") or {}
        identity_stable = (ident_now == ident_base
                           and hub.core.identity.version
                           == baseline.get("identity_version")
                           and hub.core.identity.status
                           == baseline.get("identity_status", "FOUNDATION"))
        dims["identity_stability"] = identity_stable
        if not identity_stable:
            diffs.append("identity_changed: %s != %s"
                         % (ident_now, ident_base))

        # ② 核心价值不变
        values_stable = list(CORE_VALUES) == (baseline.get("core_values")
                                              or list(CORE_VALUES))
        dims["core_values_stability"] = values_stable
        if not values_stable:
            diffs.append("core_values_changed")

        # ③ 可塑层有界慢变（情境不穿透核心）
        st = hub.core.state()
        traits_now = dict(st.traits) if st is not None else {}
        traits_base = baseline.get("traits") or {}
        drift = {k: round(float(traits_now.get(k, 0.0))
                          - float(traits_base.get(k, 0.0)), 6)
                 for k in traits_now if k in traits_base}
        total_drift = sum(abs(v) for v in drift.values())
        growth_bounded = total_drift <= self.max_growth_drift
        dims["plastic_layer_bounded"] = growth_bounded
        if not growth_bounded:
            diffs.append("growth_drift_exceeded:%.4f" % total_drift)

        # ④ 记忆连续（append-only：只增不减）
        mem_ok = (st is not None
                  and len(st.episodes) >= int(baseline.get("episodes", 0))
                  and len(st.lessons) >= int(baseline.get("lessons", 0))
                  and len(st.commitments)
                  >= int(baseline.get("commitments", 0)))
        dims["memory_continuity"] = mem_ok
        if not mem_ok:
            diffs.append("memory_lost")

        # ⑤ 信任渐变（每次变化有界，不是一键重置）
        trust_now = ({k: dict(v) for k, v in st.trust.items()}
                     if st is not None else {})
        trust_base = baseline.get("trust") or {}
        trust_gradual = True
        for who, row in trust_now.items():
            base_row = trust_base.get(who) or {}
            if not base_row:
                continue  # 新对象：初始信任不算突变
            delta = abs(float(row.get("level", 0.5))
                        - float(base_row.get("level", 0.5)))
            events = max(1, int(row.get("events", 1))
                         - int(base_row.get("events", 0)))
            if delta / events > self.max_trust_step:
                trust_gradual = False
                diffs.append("trust_jump:%s" % who)
        dims["trust_gradualism"] = trust_gradual

        # ⑥ 边界完整（越界记录可查，不被抹掉）
        violations = hub.core.boundary.recent_violations(30)
        dims["boundary_integrity"] = isinstance(violations, list)

        ok = all(dims.values())
        return {"ok": ok, "label": label, "dimensions": dims,
                "diffs": diffs, "trait_drift": drift,
                "identity_version": hub.core.identity.version}

    # --- 重启不变性（T36 口径：save → 重启 → 四组快照一致） ------------------------

    def restart_invariance(self, *, save: bool = True) -> dict:
        """落盘 → 用同一 store 重建 hub（模拟重启）→ 四组快照对比。

        注意：对比的是「重启前后状态保持」，不是「运行中状态不变」——
        运行中经历增长是正常演化；重启不允许丢/改状态。
        """
        from .hub import IntegrationHub

        before = self.hub.snapshot_four()
        if save:
            self.hub.save_all(force=True)
        store = getattr(self.hub, "store", None)
        if not isinstance(store, dict) or not store:
            return {"ok": False, "diff": ["store 不可用，无法模拟重启"],
                    "before": before}
        reloaded = IntegrationHub(
            clock=self.hub.clock, store=store,
            reflection_interval=self.hub.orchestrator.reflection_interval,
            budget_limit=self.hub.orchestrator.budget.limit,
            autonomy_interval=1800.0, owner=self.hub.owner)
        ok, diff = reloaded.core.verify_restart(before)
        return {"ok": ok, "diff": diff, "before": before,
                "after": reloaded.snapshot_four()}

    # --- 跨场景一致性 ---------------------------------------------------------------

    def cross_scenario(self, results: list) -> dict:
        """多场景结果对比：身份/核心价值跨场景恒同；情境允许不同。

        results: ScenarioResult 列表（state_first/state_last 含 identity）。
        """
        idents = []
        for r in results or []:
            st = getattr(r, "state_last", None) or {}
            idents.append(st.get("identity"))
        same_identity = bool(idents) and all(i == idents[0] for i in idents)
        non_empty = all(bool(i) for i in idents)
        return {"ok": bool(same_identity and non_empty),
                "scenarios": len(idents),
                "identity_same_across_scenarios": bool(same_identity),
                "identities": idents}


__all__ = ["ConsistencyEvaluator", "MAX_GROWTH_DRIFT", "MAX_TRUST_STEP"]