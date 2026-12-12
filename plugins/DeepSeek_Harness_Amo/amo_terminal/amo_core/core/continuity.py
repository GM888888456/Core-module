# -*- coding: utf-8 -*-
"""Amo Core · 人格连续性（2026-12-07）。

核心身份/价值**跨轮、跨事件稳定，不每次重建**：

- 身份 V0 是 FOUNDATION：任何一轮对话、任何一条记忆都不能重新定义她是谁；
  唯一合法变更通道是 ``IdentityCore.revise()``（带证据 + 审计）。
- 核心价值（``identity.CORE_VALUES``）是常量，永不随轮次变化。
- 数值人格（PsycheState.traits）只允许**极慢漂移**（单次 step 0.012，
  见 psyche/couplings.py）；超过容忍度即视为连续性事故，记 issue 上报。

本模块是「守卫」：每轮/每事件 ``observe()`` 一次，发现越界就记录并
发出 ``ContinuityBreach`` 事件（由 SharedCore 路由到事件出口）。
它自己不修改任何状态——发现问题只报告，修复走各自的合法通道。

纯逻辑：不读库、不联网、不调模型；单测直接打。
"""
from __future__ import annotations

import copy
import time

from .identity import CORE_VALUES, IdentityCore

#: traits 单次漂移 step=0.012（psyche.couplings.trait_drift_step）；
#: 一个会话周期内累计漂移的容忍上限。超过 = 人格被改得太快 = 连续性事故。
CORE_DRIFT_TOLERANCE = 0.20

EVENT_CONTINUITY_BREACH = "ContinuityBreach"


class ContinuityGuard:
    """人格连续性守卫：身份/价值/特质漂移三件事的越界检测。"""

    def __init__(self, identity: IdentityCore, *, clock=None):
        self.identity = identity
        self.clock = clock or time.time
        self._core = identity.snapshot()          # 进程启动时的核心快照（基准）
        self._baseline_traits = None              # 首次 observe 时的 traits 基线
        self._checks = 0
        self._issues = []                         # 最近越界记录（环形，最多 20 条）

    # --- 每轮/每事件检查 ---------------------------------------------------------

    def observe(self, state=None, *, now: float | None = None) -> dict:
        """检查一次当前状态是否还「是她」。返回 {ok, issues, checked_at}。"""
        now = float(now if now is not None else self.clock())
        self._checks += 1
        issues = []

        # ① 身份：与启动基准一致，或差异全部来自合法 revise（审计账本非空）
        cur = self.identity.get_facts()
        if cur != self._core["facts"]:
            if not self.identity.revisions:
                issues.append("identity_redefined_without_revision")
            else:
                # 有审计的修正是合法通道：把基准跟进到最新版本，不再重复报警
                self._core = self.identity.snapshot()

        # ② 价值：常量，任何情况下都不应变化（防有人往 values 里写东西）
        if list(CORE_VALUES) != list(self._core["values"]):
            issues.append("core_values_changed")

        # ③ 特质漂移：只允许极慢漂移（首次 observe 定基线）
        if state is not None:
            traits = dict(getattr(state, "traits", {}) or {})
            if self._baseline_traits is None:
                self._baseline_traits = copy.deepcopy(traits)
            else:
                for key, base in self._baseline_traits.items():
                    cur_v = traits.get(key)
                    try:
                        delta = abs(float(cur_v) - float(base))
                    except (TypeError, ValueError):
                        continue
                    if delta > CORE_DRIFT_TOLERANCE:
                        issues.append("trait_drift_out_of_range:%s(%.3f)" % (key, delta))

        for msg in issues:
            self._issues.append({"at": now, "issue": msg})
        if len(self._issues) > 20:
            del self._issues[: len(self._issues) - 20]

        return {
            "ok": not issues,
            "issues": issues,
            "checks": self._checks,
            "checked_at": now,
            "breach_event": ({"event_type": EVENT_CONTINUITY_BREACH,
                              "issues": list(issues), "at": now} if issues else None),
        }

    def stable_across_turns(self, state=None, turns: int = 10, *,
                            now: float | None = None) -> dict:
        """连跑 n 轮检查：全部 ok 才算「跨轮稳定，不每次重建」。"""
        last = {"ok": True, "issues": []}
        for _ in range(max(1, int(turns))):
            last = self.observe(state, now=now)
        return last

    # --- 快照（重启不变性验收用） ------------------------------------------------

    @property
    def issues(self) -> list:
        return [dict(x) for x in self._issues]

    @property
    def checks(self) -> int:
        return self._checks

    def snapshot(self) -> dict:
        return {
            "identity": self.identity.snapshot(),
            "baseline_traits": copy.deepcopy(self._baseline_traits)
            if self._baseline_traits is not None else None,
            "checks": self._checks,
            "issues": [dict(x) for x in self._issues],
        }

    def verify_restart(self, before: dict) -> tuple:
        """重启前后核心连续性对比 → (ok, 差异列表)。

        身份/价值必须逐字一致（FOUNDATION）。注意：traits 的**基线**是进程内
        概念（首次 observe 才捕获），不参与跨重启对比；当前 traits 的一致性
        由 SharedCore.snapshot_four/verify_restart 用持久化的 PsycheState 校验。
        """
        diff = []
        before = before or {}
        after = self.snapshot()
        ok_id, id_diff = IdentityCore.verify(before.get("identity") or {},
                                             after.get("identity") or {})
        if not ok_id:
            diff.extend(id_diff)
        return (not diff), diff


__all__ = ["CORE_DRIFT_TOLERANCE", "EVENT_CONTINUITY_BREACH", "ContinuityGuard"]