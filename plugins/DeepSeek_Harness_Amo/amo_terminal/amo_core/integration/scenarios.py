# -*- coding: utf-8 -*-
"""多场景连续运行（蓝图②：实时/自主/深度反思三模式交织跑通）。

``ScenarioRunner`` 按脚本推进一个**可注入时钟**上的连续时间线：

- ``realtime``    事件驱动（USER_MESSAGE 等）→ 实时优先，自主循环让位；
- ``autonomous``  心跳 tick（调度器纯规则；到期跑自主循环）；
- ``reflection``  深度反思（低频闸：间隔未到/不空闲 → skipped）。

运行中持续记录：循环记录（模式/状态/模型调用）、状态快照序列、
异常与一致性检查结果。验收口径：

- 三模式都能连续跑（不是各跑一次就完）；
- 实时优先：实时触发到达时自主循环让位（interrupted）；
- 反思低频：不是每轮都反思（间隔闸生效）；
- 状态连续：跨周期演进、不重置（经历只增不减、身份不变）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..autonomy.cycle import (
    MODE_AUTONOMOUS,
    MODE_REALTIME,
    MODE_REFLECTION,
    STATUS_COMPLETED,
    STATUS_INTERRUPTED,
    STATUS_SKIPPED,
)


@dataclass
class ScenarioStep:
    """脚本一步：mode + 相对起点偏移（秒）+ 事件参数。"""

    mode: str                       # realtime / autonomous / reflection
    at: float = 0.0                 # 相对时间线起点的偏移（秒）
    kind: str = "USER_MESSAGE"      # realtime 事件类别
    payload: dict = field(default_factory=dict)
    label: str = ""
    ticks: int = 1                  # autonomous：tick 次数（每次 1 秒推进）

    def to_dict(self) -> dict:
        return {"mode": self.mode, "at": self.at, "kind": self.kind,
                "payload": dict(self.payload), "label": self.label,
                "ticks": self.ticks}


@dataclass
class ScenarioResult:
    """一次连续运行的完整结果。"""

    steps_run: int = 0
    cycles: list = field(default_factory=list)      # 循环记录（hub.cycles 副本）
    mode_counts: dict = field(default_factory=dict)
    status_counts: dict = field(default_factory=dict)
    model_calls_total: int = 0
    state_first: dict = field(default_factory=dict)
    state_last: dict = field(default_factory=dict)
    anomalies: list = field(default_factory=list)
    consistency: dict = field(default_factory=dict)
    ok: bool = False
    problems: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "steps_run": self.steps_run,
            "cycles": len(self.cycles),
            "mode_counts": dict(self.mode_counts),
            "status_counts": dict(self.status_counts),
            "model_calls_total": self.model_calls_total,
            "anomalies": [a.to_dict() if hasattr(a, "to_dict") else dict(a)
                          for a in self.anomalies],
            "consistency": self.consistency,
            "ok": self.ok,
            "problems": list(self.problems),
        }


class ScenarioRunner:
    """在 hub 上按脚本连续运行多场景。"""

    def __init__(self, hub, *, detector=None, evaluator=None):
        self.hub = hub
        self.detector = detector
        self.evaluator = evaluator
        self.timeline: list = []

    def run(self, script: list) -> ScenarioResult:
        """跑完脚本；返回连续运行结果（含异常/一致性检查）。"""
        hub = self.hub
        clock = hub.clock
        result = ScenarioResult()
        t0 = float(clock())
        baseline = (self.evaluator.baseline() if self.evaluator
                    else hub.snapshot_four())
        result.state_first = hub.snapshot_state()

        for step in script:
            # 推进到脚本时刻（相对 t0 的绝对偏移）；中间空档按秒 tick
            target = t0 + float(step.at)
            now = float(clock())
            if target > now:
                # 中间空档：按秒 tick（调度器纯规则，0 模型调用）
                guard = 0
                while float(clock()) < target and guard < 100000:
                    hub.tick()
                    clock.advance(1.0)
                    guard += 1
            if step.mode == MODE_REALTIME:
                cycle = hub.realtime(step.kind, **dict(step.payload))
                self.timeline.append({"at": step.at, "mode": step.mode,
                                      "label": step.label,
                                      "status": _status_of(cycle)})
            elif step.mode == MODE_REFLECTION:
                cycle = hub.reflect(
                    needs=step.payload.get("needs"))
                self.timeline.append({"at": step.at, "mode": step.mode,
                                      "label": step.label,
                                      "status": _status_of(cycle)})
            else:
                for _ in range(max(1, int(step.ticks))):
                    hub.tick()
                    clock.advance(1.0)
                self.timeline.append({"at": step.at, "mode": step.mode,
                                      "label": step.label,
                                      "status": "ticked"})
            result.steps_run += 1

        result.cycles = [dict(c) for c in hub.cycles]
        result.state_last = hub.snapshot_state()
        for c in result.cycles:
            mode = str(c.get("mode") or "")
            status = str(c.get("status") or "")
            result.mode_counts[mode] = result.mode_counts.get(mode, 0) + 1
            result.status_counts[status] = result.status_counts.get(
                status, 0) + 1
            result.model_calls_total += int(c.get("model_calls") or 0)

        # 异常检测（状态漂移/自言自语/越界）
        if self.detector is not None:
            result.anomalies = self.detector.scan(hub)
        # 一致性（核心身份稳定）
        if self.evaluator is not None:
            result.consistency = self.evaluator.evaluate(
                baseline, label="scenario")

        result.ok = self._check(script, result)
        return result

    # --- 验收判定 ----------------------------------------------------------------

    def _check(self, script: list, result: ScenarioResult) -> bool:
        problems = result.problems
        modes = result.mode_counts
        # ① 脚本里出现的实时/反思模式必须真跑了（有循环记录）；
        #    自主模式由 tick 驱动，是否触发取决于调度间隔（测试自行断言）
        expected = {str(getattr(s, "mode", "")) for s in script or []}
        for mode in sorted(expected):
            if mode in (MODE_REALTIME, MODE_REFLECTION) \
                    and modes.get(mode, 0) < 1:
                problems.append("no_%s_cycle" % mode)
        # ② 连续运行无失败循环
        if result.status_counts.get("failed", 0):
            problems.append("failed_cycles:%d" % result.status_counts["failed"])
        # ③ 状态连续：经历只增不减（append-only），身份不变
        first, last = result.state_first, result.state_last
        if last and first:
            if int(last.get("episodes", 0)) < int(first.get("episodes", 0)):
                problems.append("episodes_lost")
            if last.get("identity") != first.get("identity"):
                problems.append("identity_changed_mid_run")
        # ④ 模型调用纪律：无模型钩子时纯规则 0 调用
        if result.model_calls_total > 0 and not getattr(
                self.hub.orchestrator, "model_planner", None):
            problems.append("model_calls_without_hooks:%d"
                            % result.model_calls_total)
        return not problems


def _status_of(cycle) -> str:
    if cycle is None:
        return "none"
    return str(getattr(cycle, "status", "") or "unknown")


# ---------------------------------------------------------------------------
# 预置脚本
# ---------------------------------------------------------------------------

def daily_script() -> list:
    """一天连续运行：早间实时消息 → 白天自主心跳 → 晚间深度反思。

    时刻为相对秒（t0=当天 0 点语义）；autonomy_interval 需 ≤ 步间隔
    才能看到自主循环触发（hub 构造时设小间隔，如 60 秒）。
    """
    return [
        ScenarioStep(MODE_REALTIME, at=0.0, kind="USER_MESSAGE",
                     label="morning_greeting",
                     payload={"umo": "u_mo", "text": "墨辞烟：早上好呀"}),
        ScenarioStep(MODE_REALTIME, at=30.0, kind="USER_MESSAGE",
                     label="morning_question",
                     payload={"umo": "u_mo",
                              "text": "周末有空吗，想一起去看新展览"}),
        ScenarioStep(MODE_AUTONOMOUS, at=60.0, label="midday_heartbeat",
                     ticks=90),
        ScenarioStep(MODE_REALTIME, at=200.0, kind="BOT_MESSAGE",
                     label="she_speaks",
                     payload={"umo": "u_mo", "text": "展览周六下午开馆就去！"}),
        ScenarioStep(MODE_AUTONOMOUS, at=260.0, label="afternoon_heartbeat",
                     ticks=60),
        ScenarioStep(MODE_REFLECTION, at=400.0, label="evening_reflection"),
        ScenarioStep(MODE_REFLECTION, at=401.0, label="reflection_too_soon",
                     payload={"needs": [{"kind": "daily_review",
                                         "source": "REVIEW",
                                         "title": "再来一次"}]}),
        ScenarioStep(MODE_AUTONOMOUS, at=420.0, label="night_heartbeat",
                     ticks=30),
    ]


def quiet_script() -> list:
    """安静时段连续运行：长时间无外部输入（只有自主心跳）。

    验收：无实时事件时自主循环照常规则运行、0 模型调用、
    状态缓慢演化（动机积压/情绪回基线）、不触发无限自言自语
    （心跳是自主模式，不是自言自语——检测器须区分）。
    """
    return [
        ScenarioStep(MODE_AUTONOMOUS, at=0.0, label="quiet_start", ticks=60),
        ScenarioStep(MODE_AUTONOMOUS, at=120.0, label="quiet_mid", ticks=60),
        ScenarioStep(MODE_AUTONOMOUS, at=240.0, label="quiet_end", ticks=60),
    ]


__all__ = ["ScenarioStep", "ScenarioResult", "ScenarioRunner",
           "daily_script", "quiet_script"]