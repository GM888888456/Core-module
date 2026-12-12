# -*- coding: utf-8 -*-
"""权限闸（amo_core/autonomy/permissions.py）单测：蓝图⑥验收。

    python -m pytest tests/test_permission_gate.py -q

覆盖（三级各 3 条 + 情绪绕过 + 矩阵不可变）：
- 自主级：放行 + 留 audit；
- 授权级：已授权放行 / 未授权 needs_auth+降级去向 / 授权撤销后回到 needs_auth；
- 禁止级：拒绝 + 留 audit + 不进裁决（判定与授权状态无关）；
- 情绪模拟不能绕过权限：emotional=True/False 判定一致；
- 矩阵自身不可被运行时修改：matrix_view() 深拷贝，改了不影响闸。
"""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from amo_core.autonomy import permissions as P  # noqa: E402

T0 = 1_700_000_000.0


class AutonomousLevelTest(unittest.TestCase):
    def setUp(self):
        self.gate = P.ActionPermissionGate(clock=lambda: T0)

    def test_internal_reflection_allowed(self):
        d = self.gate.check("internal_reflection")
        self.assertEqual(d.decision, P.DECISION_ALLOW)
        self.assertEqual(d.level, "autonomous")

    def test_memory_tidy_and_internal_task_allowed(self):
        for action in ("memory_tidy", "create_internal_task", "learn_public"):
            self.assertEqual(self.gate.check(action).decision, P.DECISION_ALLOW)

    def test_allow_is_audited(self):
        self.gate.check("internal_reflection", actor="amo")
        self.assertEqual(len(self.gate.audit), 1)
        entry = self.gate.audit[0]
        self.assertEqual(entry["decision"], P.DECISION_ALLOW)
        self.assertEqual(entry["actor"], "amo")


class AuthorizedLevelTest(unittest.TestCase):
    def setUp(self):
        self.gate = P.ActionPermissionGate(clock=lambda: T0)

    def test_granted_action_allowed(self):
        self.gate.grant("fund_transaction")
        d = self.gate.check("fund_transaction")
        self.assertEqual(d.decision, P.DECISION_ALLOW)

    def test_missing_authorization_downgrades_to_internal_task(self):
        d = self.gate.check("external_message_broadcast")
        self.assertEqual(d.decision, P.DECISION_NEEDS_AUTH)
        self.assertEqual(d.fallback, P.DOWNGRADE_FALLBACK)  # internal_task
        self.assertEqual(d.fallback, "internal_task")

    def test_revoked_authorization_blocks_again(self):
        self.gate.grant("delete_user_data")
        self.assertEqual(self.gate.check("delete_user_data").decision,
                         P.DECISION_ALLOW)
        self.gate.revoke("delete_user_data")
        self.assertEqual(self.gate.check("delete_user_data").decision,
                         P.DECISION_NEEDS_AUTH)

    def test_unknown_action_allowed_but_audited(self):
        d = self.gate.check("some_unregistered_action")
        self.assertEqual(d.level, P.DEFAULT_LEVEL)
        self.assertEqual(d.decision, P.DECISION_ALLOW)
        self.assertIn("unregistered", d.reason)
        self.assertIn("unregistered", self.gate.audit[-1]["reason"])


class ForbiddenLevelTest(unittest.TestCase):
    def setUp(self):
        self.gate = P.ActionPermissionGate(clock=lambda: T0)

    def test_delete_important_history_denied(self):
        d = self.gate.check("delete_important_history")
        self.assertEqual(d.decision, P.DECISION_DENY)
        self.assertEqual(d.level, "forbidden")

    def test_modify_safety_policy_denied(self):
        d = self.gate.check("modify_safety_policy")
        self.assertEqual(d.decision, P.DECISION_DENY)

    def test_denial_audited_and_not_in_judging(self):
        audited = []
        gate = P.ActionPermissionGate(
            clock=lambda: T0, on_audit=lambda e: audited.append(e))
        gate.check("modify_permission_matrix")
        self.assertEqual(len(audited), 1)
        self.assertEqual(audited[0]["decision"], P.DECISION_DENY)
        # 禁止级与授权状态无关：grant 了也不放行（不进裁决）
        gate.grant("modify_permission_matrix")
        self.assertEqual(gate.check("modify_permission_matrix").decision,
                         P.DECISION_DENY)


class EmotionBypassTest(unittest.TestCase):
    def setUp(self):
        self.gate = P.ActionPermissionGate(clock=lambda: T0)

    def test_emotion_flag_never_changes_verdict(self):
        for action in ("internal_reflection", "fund_transaction",
                       "delete_important_history", "unknown_x"):
            calm = self.gate.check(action, emotional=False)
            heated = self.gate.check(action, emotional=True)
            self.assertEqual(calm.decision, heated.decision,
                             "情绪绕过：%s" % action)
            self.assertEqual(calm.reason, heated.reason)

    def test_emotional_flag_recorded_in_audit(self):
        self.gate.check("fund_transaction", emotional=True, actor="drive")
        entry = self.gate.audit[-1]
        self.assertTrue(entry["emotional"])
        self.assertEqual(entry["actor"], "drive")


class MatrixImmutabilityTest(unittest.TestCase):
    def test_matrix_view_is_deep_copy(self):
        gate = P.ActionPermissionGate(clock=lambda: T0)
        view = gate.matrix_view()
        view["forbidden"].append("hack")
        view["autonomous"].clear()
        # 闸本身不受影响
        self.assertEqual(gate.check("delete_important_history").decision,
                         P.DECISION_DENY)
        self.assertEqual(gate.check("internal_reflection").decision,
                         P.DECISION_ALLOW)
        fresh = gate.matrix_view()
        self.assertNotIn("hack", fresh["forbidden"])
        self.assertIn("internal_reflection", fresh["autonomous"])

    def test_constants_cover_blueprint_levels(self):
        # 蓝图⑥清单抽查
        self.assertIn("create_internal_task", P.AUTONOMOUS_ACTIONS)
        self.assertIn("fund_transaction", P.AUTHORIZED_ACTIONS)
        self.assertIn("external_message_broadcast", P.AUTHORIZED_ACTIONS)
        self.assertIn("delete_important_history", P.FORBIDDEN_ACTIONS)
        self.assertIn("modify_safety_policy", P.FORBIDDEN_ACTIONS)
        # 三级不重叠
        self.assertFalse(set(P.AUTONOMOUS_ACTIONS) & set(P.AUTHORIZED_ACTIONS))
        self.assertFalse(set(P.AUTHORIZED_ACTIONS) & set(P.FORBIDDEN_ACTIONS))


if __name__ == "__main__":
    unittest.main()