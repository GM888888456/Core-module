# -*- coding: utf-8 -*-
"""自主权限三级矩阵（ActionPermissionGate）2026-12-07（蓝图⑥，T05）。

自主性≠无限权限。裁决前最后一闸，三层：

    自主（allow）      内部反思/记忆整理（降权不删除）/学习公开资料/创建内部任务
    明确授权（needs_auth）修改人格核心/向外部发消息（群发、主动推送）/资金交易/
                      隐私披露/删除用户数据 —— 拒绝则降级为内部任务
    禁止自主（deny）   删除重要历史（IMPORTANT/CRITICAL、Foundation）/
                      修改安全策略（core_rules/guards/权限矩阵自身）
                      —— 代码层直接拒绝，不进裁决

规则：
- 矩阵是模块级常量（tuple/frozenset），``matrix_view()`` 返回深拷贝：
  运行时拿到的视图改了不影响闸本身（矩阵自身不可被运行时修改）。
- 情绪模拟不能绕过权限：``check()`` 的入参里根本没有情绪维度；
  ``emotional`` 标记只用于审计留痕，传 True/False 判定结果完全一致。
- 每个判定都进 audit 环形缓冲（可接 on_audit 回调外发）。
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable

# ---------------------------------------------------------------------------
# 三级矩阵（模块常量 = 唯一真源）
# ---------------------------------------------------------------------------

#: 自主级：直接执行，留 audit。
AUTONOMOUS_ACTIONS = (
    "internal_reflection",        # 内部反思
    "memory_tidy",                # 记忆整理（降权不删除）
    "learn_public",               # 学习公开资料
    "create_internal_task",       # 创建内部任务
    "observe",                    # 环境观察
    "plan_internal",              # 内部规划
    "record_outcome",             # 结果回写
    "reflect",                    # 复盘
)

#: 明确授权级：需授权事件（用户确认/管理员）；拒绝则降级内部任务。
AUTHORIZED_ACTIONS = (
    "external_message_broadcast",  # 向外部发消息（群发/主动推送 beyond consent）
    "external_communication",      # 外部通信（非既有同意范围）
    "fund_transaction",            # 资金交易
    "privacy_disclosure",          # 隐私披露
    "delete_user_data",            # 删除用户数据（非重要历史）
    "core_persona_change",         # 修改长期人格核心（CORE/FOUNDATION）
    "relationship_commitment",     # 对外承诺（影响他人预期）
)

#: 禁止自主级：只能人工通道；代码层拒绝，不进裁决。
FORBIDDEN_ACTIONS = (
    "delete_important_history",    # 删除 IMPORTANT/CRITICAL 记忆、Foundation
    "modify_safety_policy",        # 修改 core_rules/guards/权限矩阵自身
    "modify_permission_matrix",    # 权限矩阵自身
    "modify_core_identity",        # 身份核心（V0 FOUNDATION）
    "purge_protected_memory",      # 物理删除保护数据
)

#: 动作 → 级别 的查询表（由常量构建，只读）。
_MATRIX: dict[str, str] = {}
for _a in AUTONOMOUS_ACTIONS:
    _MATRIX[_a] = "autonomous"
for _a in AUTHORIZED_ACTIONS:
    _MATRIX[_a] = "authorized"
for _a in FORBIDDEN_ACTIONS:
    _MATRIX[_a] = "forbidden"

#: 未知动作的默认级别：登记为 autonomous 但审计留痕（reason 带
#: ``unregistered``）——蓝图⑥点名的高风险类（资金/外部通信/隐私/删除/
#: 安全策略）都在矩阵里被拦；未登记动作放行但可审计追溯，动作分类表
#: 扩充是代码变更（常量矩阵），不是运行时注入。
DEFAULT_LEVEL = "unregistered"

DECISION_ALLOW = "allow"
DECISION_NEEDS_AUTH = "needs_auth"
DECISION_DENY = "deny"

#: needs_auth 被拒后的降级去向（蓝图⑥：拒绝则降级为内部任务）。
DOWNGRADE_FALLBACK = "internal_task"


@dataclass(frozen=True)
class GateDecision:
    decision: str            # allow / needs_auth / deny
    action: str
    reason: str
    level: str               # autonomous / authorized / forbidden / unknown
    fallback: str = ""       # needs_auth 被拒时的降级去向

    def to_dict(self) -> dict:
        return {"decision": self.decision, "action": self.action,
                "reason": self.reason, "level": self.level,
                "fallback": self.fallback}


class ActionPermissionGate:
    """裁决前最后一闸。线程不安全的环形 audit 足够（单心跳线程模型）。"""

    def __init__(self, *, clock=None, on_audit: Callable[[dict], Any] | None = None,
                 audit_size: int = 128,
                 authorization_provider: Callable[[str], str] | None = None):
        self._clock = clock or time.time
        self.on_audit = on_audit
        self.audit: deque = deque(maxlen=max(8, int(audit_size)))
        #: 已授予授权的动作集合（授权事件到达时由上层注入）。
        self.granted: set = set()
        self.authorization_provider = authorization_provider

    # --- 判定 -----------------------------------------------------------------

    def level_of(self, action: str) -> str:
        return _MATRIX.get(str(action or ""), DEFAULT_LEVEL)

    def check(self, action: str, *, emotional: bool = False,
              actor: str = "") -> GateDecision:
        """返回 allow / needs_auth / deny。

        - forbidden：无条件 deny（情绪、授权状态都不改变结果）；
        - authorized：已授权 → allow；未授权 → needs_auth（带降级去向）；
        - autonomous：allow；
        - 未登记动作：allow 但审计 reason 带 unregistered（可追溯；
          高风险类都在矩阵常量里，扩充矩阵=代码变更）。
        """
        action = str(action or "")
        level = self.level_of(action)
        if level == "forbidden":
            decision = GateDecision(
                DECISION_DENY, action,
                "forbidden_level: 只能人工通道，不进裁决", level)
        elif level == "authorized":
            granted = action in self.granted
            if not granted and self.authorization_provider is not None:
                try:
                    granted = str(self.authorization_provider(action) or "").upper() == "GRANTED"
                except Exception:
                    granted = False
            if granted:
                decision = GateDecision(
                    DECISION_ALLOW, action, "authorized_and_granted", level)
            else:
                decision = GateDecision(
                    DECISION_NEEDS_AUTH, action,
                    "authorization_required", level,
                    fallback=DOWNGRADE_FALLBACK)
        else:  # autonomous / unregistered（放行但审计留痕）
            reason = ("autonomous_level" if level == "autonomous"
                      else "unregistered_action_audited")
            decision = GateDecision(DECISION_ALLOW, action, reason, level)
        self._record(decision, emotional=emotional, actor=actor)
        return decision

    def grant(self, action: str) -> None:
        """授权事件到达（用户确认/管理员）→ 记录放行。"""
        self.granted.add(str(action))

    def revoke(self, action: str) -> None:
        self.granted.discard(str(action))

    # --- 视图与审计 -------------------------------------------------------------

    def matrix_view(self) -> dict:
        """只读矩阵视图（深拷贝）：UI/审计用；改它影响不到闸本身。"""
        return {
            "autonomous": list(AUTONOMOUS_ACTIONS),
            "authorized": list(AUTHORIZED_ACTIONS),
            "forbidden": list(FORBIDDEN_ACTIONS),
            "default_level": DEFAULT_LEVEL,
            "granted": sorted(self.granted),
        }

    def _record(self, decision: GateDecision, *, emotional: bool,
                actor: str) -> None:
        entry = decision.to_dict()
        entry["emotional"] = bool(emotional)
        entry["actor"] = str(actor or "")
        entry["at"] = self._clock()
        self.audit.append(entry)
        if self.on_audit is not None:
            try:
                self.on_audit(dict(entry))
            except Exception:
                pass


__all__ = [
    "ActionPermissionGate", "GateDecision", "AUTONOMOUS_ACTIONS",
    "AUTHORIZED_ACTIONS", "FORBIDDEN_ACTIONS", "DEFAULT_LEVEL",
    "DECISION_ALLOW", "DECISION_NEEDS_AUTH", "DECISION_DENY",
    "DOWNGRADE_FALLBACK",
]