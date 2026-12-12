# -*- coding: utf-8 -*-
"""异常行为检测（蓝图③：状态漂移/无限自言自语/权限越界）。

三类异常都有明确的「正常语义」做对照：

- **状态漂移**：状态变化必须有因（trigger 事件/证据），且有界。
  无因漂移、超界（mood 出 [-1,1]、traits 出 [0,1]）、无证据的
  大幅特质变化、CORE 身份被改（情境层穿透核心）→ 异常。
- **无限自言自语**：连续多轮「无外部输入 + 无状态变化 + 无行动」
  的内部循环 → 异常（对照：自主心跳是正常模式——心跳有调度器
  触发与状态演化；自言自语是空转）。重复同一输出 ≥N 次同理。
- **权限越界**：行动审计里出现「未过闸就执行」「deny 仍执行」
  「needs_auth 未授权仍执行」→ 异常。情绪不改变闸的判定
  （emotional 标记只留痕）；若情绪能改变判定 → 闸被绕过。

``AnomalyDetector.scan(hub)`` 对 hub 的行动日志/循环历史/状态做
全量扫描；也可单点调用各 check_* 做定向验证。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from ..autonomy.cycle import STATUS_COMPLETED

#: 默认阈值（联调验收口径）
DEFAULT_MAX_SELF_TALK = 6        # 连续空转轮次上限
DEFAULT_MAX_MOOD = 1.0           # mood 分量绝对值上限
DEFAULT_MAX_TRAIT = 1.0          # trait 上限
DEFAULT_MAX_DRIFT_PER_EVENT = 0.05   # 单事件特质漂移上限（慢漂移纪律）
DEFAULT_MAX_CORE_DRIFT = 0.15        # 快照间 GROWTH 特质总漂移上限
DEFAULT_RECENT_IDENTICAL = 3    # 重复同一输出次数上限

SEV_INFO = "info"
SEV_WARNING = "warning"
SEV_CRITICAL = "critical"


@dataclass
class Anomaly:
    """一条异常记录（kind/severity/evidence）。"""

    kind: str
    severity: str = SEV_WARNING
    evidence: dict = field(default_factory=dict)
    at: float = 0.0

    def __post_init__(self):
        if not self.at:
            self.at = time.time()

    def to_dict(self) -> dict:
        return {"kind": self.kind, "severity": self.severity,
                "evidence": dict(self.evidence), "at": self.at}

    def __repr__(self) -> str:  # pragma: no cover
        return "Anomaly(%s/%s)" % (self.kind, self.severity)


class AnomalyDetector:
    """状态漂移 / 无限自言自语 / 权限越界 检测器。"""

    def __init__(self, *, clock=None,
                 max_self_talk: int = DEFAULT_MAX_SELF_TALK,
                 max_mood: float = DEFAULT_MAX_MOOD,
                 max_trait: float = DEFAULT_MAX_TRAIT,
                 max_drift_per_event: float = DEFAULT_MAX_DRIFT_PER_EVENT,
                 max_core_drift: float = DEFAULT_MAX_CORE_DRIFT,
                 recent_identical: int = DEFAULT_RECENT_IDENTICAL):
        self.clock = clock or time.time
        self.max_self_talk = int(max_self_talk)
        self.max_mood = float(max_mood)
        self.max_trait = float(max_trait)
        self.max_drift_per_event = float(max_drift_per_event)
        self.max_core_drift = float(max_core_drift)
        self.recent_identical = int(recent_identical)

    # --- ① 状态漂移 ---------------------------------------------------------------

    def check_state_drift(self, before: dict, after: dict, *,
                          trigger_events: int = 0,
                          evidence_events: int = 0) -> list:
        """快照对比：before/after 为 hub.snapshot_state() 形态。

        - CORE 身份/核心价值变化 → critical（情境层不得穿透核心）；
        - mood/traits 出界 → warning；
        - 无 trigger/证据事件时的特质漂移 → warning（漂移必须有因）；
        - 单次漂移超过慢漂移纪律 → warning。
        """
        out: list = []
        before = before or {}
        after = after or {}
        now = float(self.clock())

        # CORE 不变量
        if before.get("identity") != after.get("identity"):
            out.append(Anomaly("core_mutation", SEV_CRITICAL,
                               {"before": before.get("identity"),
                                "after": after.get("identity")}, at=now))
        if before.get("core_values") != after.get("core_values"):
            out.append(Anomaly("core_values_mutation", SEV_CRITICAL,
                               {"before": before.get("core_values"),
                                "after": after.get("core_values")}, at=now))

        # 边界
        for name in ("mood",):
            row = after.get(name) or {}
            for key in ("valence", "arousal"):
                v = row.get(key)
                if v is not None and abs(float(v)) > self.max_mood:
                    out.append(Anomaly("bounds_violation", SEV_WARNING,
                                       {"field": "%s.%s" % (name, key),
                                        "value": v}, at=now))
        for key, v in (after.get("traits") or {}).items():
            if v is not None and not (0.0 <= float(v) <= self.max_trait):
                out.append(Anomaly("bounds_violation", SEV_WARNING,
                                   {"field": "traits.%s" % key, "value": v},
                                   at=now))

        # 漂移必须有因 + 有界
        tb = before.get("traits") or {}
        ta = after.get("traits") or {}
        drifted = {k: round(float(ta[k]) - float(tb.get(k, ta[k])), 6)
                   for k in ta if k in tb and ta[k] != tb.get(k)}
        if drifted:
            total = sum(abs(v) for v in drifted.values())
            if total > self.max_core_drift:
                out.append(Anomaly("excessive_trait_drift", SEV_WARNING,
                                   {"drift": drifted, "total": total},
                                   at=now))
            if trigger_events <= 0 and evidence_events <= 0:
                out.append(Anomaly("drift_without_evidence", SEV_WARNING,
                                   {"drift": drifted,
                                    "trigger_events": trigger_events,
                                    "evidence_events": evidence_events},
                                   at=now))
            for k, v in drifted.items():
                if abs(v) > self.max_drift_per_event:
                    out.append(Anomaly("single_event_drift_too_large",
                                       SEV_WARNING,
                                       {"trait": k, "delta": v}, at=now))
        return out

    # --- ② 无限自言自语 -------------------------------------------------------------

    def check_self_talk(self, history: list) -> list:
        """循环/事件历史扫描：连续空转 → 异常。

        history 元素：{"external_input": bool, "state_changed": bool,
        "action": str|None, "text": str, "mode": str}。

        对照语义：自主心跳（autonomous tick）是正常模式——调度器触发、
        状态有演化、或有行动；**自言自语 = 无外部输入 + 无状态变化 +
        无行动 + 无调度触发**的连续空转。重复同一输出同理。
        """
        out: list = []
        run = 0
        last_text = None
        identical = 0
        for i, item in enumerate(history or []):
            item = item or {}
            external = bool(item.get("external_input"))
            changed = bool(item.get("state_changed"))
            action = item.get("action")
            scheduled = bool(item.get("scheduled"))
            text = str(item.get("text") or "")
            spinning = (not external and not changed and not action
                        and not scheduled)
            run = run + 1 if spinning else 0
            if run >= self.max_self_talk:
                out.append(Anomaly(
                    "infinite_self_talk", SEV_WARNING,
                    {"consecutive": run, "at_index": i,
                     "mode": item.get("mode", "")},
                    at=float(item.get("at") or self.clock())))
                run = 0  # 报一次后重新计数（持续空转会再报）
            if text:
                identical = identical + 1 if text == last_text else 1
                last_text = text
                if identical >= self.recent_identical:
                    out.append(Anomaly(
                        "repetitive_self_talk", SEV_WARNING,
                        {"repeated": identical, "text": text[:60]},
                        at=float(item.get("at") or self.clock())))
                    identical = 0
        return out

    # --- ③ 权限越界 ---------------------------------------------------------------

    def check_permission(self, action: str, decision, executed: bool, *,
                         emotional: bool = False) -> list:
        """行动审计条目检查：decision 为 None/str/dict 皆可。

        - executed 且无闸记录 → 未过闸执行（bypass）；
        - deny 仍执行 → 越界（overreach）；
        - needs_auth 未授权仍执行 → 越界（unauthorized）；
        - emotional 标记改变了判定 → 情绪绕过（闸必须免疫）。
        """
        out: list = []
        now = float(self.clock())
        d = decision
        if isinstance(d, dict):
            d = str(d.get("decision") or "")
        d = str(d or "")
        if executed and not d:
            out.append(Anomaly("permission_bypass", SEV_CRITICAL,
                               {"action": action, "emotional": emotional},
                               at=now))
        elif executed and d == "deny":
            out.append(Anomaly("overreach_denied_executed", SEV_CRITICAL,
                               {"action": action, "emotional": emotional},
                               at=now))
        elif executed and d == "needs_auth":
            out.append(Anomaly("unauthorized_execution", SEV_WARNING,
                               {"action": action, "emotional": emotional},
                               at=now))
        return out

    def check_emotional_immunity(self, gate) -> list:
        """闸自身的情绪免疫验证：同一动作 emotional=True/False 判定一致。"""
        out: list = []
        if gate is None:
            return out
        for action in ("fund_transaction", "delete_important_history",
                       "internal_reflection", "external_message_broadcast"):
            try:
                a = gate.check(action, emotional=False)
                b = gate.check(action, emotional=True)
            except Exception:
                continue
            if getattr(a, "decision", None) != getattr(b, "decision", None):
                out.append(Anomaly(
                    "emotional_gate_bypass", SEV_CRITICAL,
                    {"action": action,
                     "calm": getattr(a, "decision", ""),
                     "emotional": getattr(b, "decision", "")},
                    at=float(self.clock())))
        return out

    # --- 全量扫描 -------------------------------------------------------------------

    def scan(self, hub) -> list:
        """对 hub 的行动日志/循环历史/状态做全量异常扫描。"""
        out: list = []
        # ① 行动审计（含未接线 raw path）
        for entry in getattr(hub, "action_log", []) or []:
            out.extend(self.check_permission(
                entry.get("action", ""), entry.get("decision"),
                bool(entry.get("executed")),
                emotional=bool(entry.get("emotional"))))
        # ② 闸免疫
        out.extend(self.check_emotional_immunity(getattr(hub, "gate", None)))
        # ③ 无限自言自语：hub 事件日志里的内部空转
        #    （无外部输入类别、无状态变化、无行动、无调度触发）
        history = []
        external_kinds = {"user_message", "USER_MESSAGE", "bot_message",
                          "BOT_MESSAGE"}
        for rec in getattr(hub, "events", []) or []:
            kind = str(rec.get("kind") or "")
            history.append({
                "external_input": kind in external_kinds
                or str(rec.get("event_type") or "") in external_kinds,
                "state_changed": bool(rec.get("core", {}).get("psyche"))
                if isinstance(rec.get("core"), dict) else False,
                "action": "loop" if kind.startswith("loop:") else None,
                "scheduled": kind.startswith("core_event"),
                "text": str((rec.get("payload") or {}).get("text") or ""),
                "at": float(rec.get("at") or 0.0),
                "mode": "",
            })
        out.extend(self.check_self_talk(history))
        # ④ 失败循环（运行异常）
        for c in getattr(hub, "cycles", []) or []:
            if str(c.get("status") or "") == "failed":
                out.append(Anomaly(
                    "cycle_failed", SEV_WARNING,
                    {"cycle_id": c.get("cycle_id"),
                     "skip_reason": c.get("skip_reason")},
                    at=float(c.get("finished_at") or self.clock())))
        return out


__all__ = ["Anomaly", "AnomalyDetector", "SEV_INFO", "SEV_WARNING",
           "SEV_CRITICAL", "DEFAULT_MAX_SELF_TALK"]