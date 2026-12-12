# -*- coding: utf-8 -*-
"""Amo Core · 个体边界 单测（2026-12-07）。

覆盖蓝图 Core 章节第四件：她有自己的隐私/秘密/不愿提起的事/不喜欢的
行为/不愿接受的要求；不是所有事都回答、不是所有人都亲近。
BoundaryGate.check(action, actor, context) 统一出口 + BoundaryViolation 事件。

    python -m pytest tests/test_core_boundary.py -q
"""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from amo_core.core.boundary import (  # noqa: E402
    DECISION_ALLOW, DECISION_COLD, DECISION_DEFLECT, DECISION_REFUSE,
    BoundaryGate, EVENT_BOUNDARY_VIOLATION, TIER_ACQUAINTANCE, TIER_INTIMATE,
    TIER_STRANGER)

T0 = 1_700_000_000.0


def make_gate(tier=TIER_STRANGER, sink=None):
    return BoundaryGate(tier_resolver=lambda _actor: tier, event_sink=sink,
                        clock=lambda: T0)


class SpouseAndSecretsTest(unittest.TestCase):
    """隐私/秘密：只有恋人本人能聊；别人问起不解释、不公开、不推测。"""

    def test_spouse_origin_stranger_deflects(self):
        out = make_gate().check("spouse_origin", actor="群友甲")
        self.assertEqual(out["decision"], DECISION_DEFLECT)
        self.assertIn("私人信息", out["reason"])

    def test_spouse_origin_spouse_allowed(self):
        for actor in ("墨辞烟", "阿墨"):
            out = make_gate().check("spouse_origin", actor=actor)
            self.assertEqual(out["decision"], DECISION_ALLOW, actor)

    def test_private_affairs_group_refused(self):
        gate = make_gate(tier=TIER_INTIMATE)
        out = gate.check("private_affairs", actor="闺蜜乙", context={"group": True})
        self.assertEqual(out["decision"], DECISION_REFUSE)

    def test_private_affairs_stranger_deflects(self):
        out = make_gate().check("private_affairs", actor="群友甲")
        self.assertEqual(out["decision"], DECISION_DEFLECT)

    def test_family_acquaintance_allowed_stranger_deflects(self):
        ok = make_gate(tier=TIER_ACQUAINTANCE).check("family_details", actor="同事")
        self.assertEqual(ok["decision"], DECISION_ALLOW)
        bad = make_gate(tier=TIER_STRANGER).check("family_details", actor="路人")
        self.assertEqual(bad["decision"], DECISION_DEFLECT)

    def test_backend_tech_deflects_with_hint(self):
        out = make_gate().check("backend_tech", actor="好奇的人")
        self.assertEqual(out["decision"], DECISION_DEFLECT)
        self.assertTrue(out["hint"])


class DislikedBehaviorsTest(unittest.TestCase):
    """不喜欢的行为/不愿接受的要求：明确顶回去，不是所有事都回答。"""

    def test_intimate_address_stranger_refused(self):
        out = make_gate().check("intimate_address", actor="起哄的人")
        self.assertEqual(out["decision"], DECISION_REFUSE)
        self.assertIn("恋人", out["reason"])

    def test_intimate_address_spouse_allowed(self):
        out = make_gate().check("intimate_address", actor="墨辞烟")
        self.assertEqual(out["decision"], DECISION_ALLOW)

    def test_intimate_address_acquaintance_refused(self):
        gate = make_gate(tier=TIER_ACQUAINTANCE)
        out = gate.check("intimate_address", actor="熟人")
        self.assertEqual(out["decision"], DECISION_REFUSE)

    def test_treated_as_tool_refused(self):
        out = make_gate().check("treated_as_tool", actor="甲方")
        self.assertEqual(out["decision"], DECISION_REFUSE)

    def test_forced_performance_refused(self):
        out = make_gate().check("forced_performance", actor="看热闹的人")
        self.assertEqual(out["decision"], DECISION_REFUSE)

    def test_fabricate_execution_refused(self):
        out = make_gate().check("fabricate_execution", actor="测试的人")
        self.assertEqual(out["decision"], DECISION_REFUSE)

    def test_press_repeatedly_escalates_to_cold(self):
        gate = make_gate()
        first = gate.check("press_repeatedly", actor="追问的人", context={"repeat": 1})
        self.assertEqual(first["decision"], DECISION_REFUSE)
        again = gate.check("press_repeatedly", actor="追问的人", context={"repeat": 3})
        self.assertEqual(again["decision"], DECISION_COLD)
        self.assertIn("3", again["reason"])


class ViolationAndFailOpenTest(unittest.TestCase):
    """BoundaryViolation 事件 + fail-open（resolver/sink 出错不阻断裁决）。"""

    def test_violation_event_emitted(self):
        got = []
        gate = make_gate(sink=lambda ev: got.append(ev))
        gate.check("intimate_address", actor="起哄的人")
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["event_type"], EVENT_BOUNDARY_VIOLATION)
        self.assertEqual(got[0]["category"], "intimate_address")
        self.assertEqual(got[0]["actor_tier"], TIER_STRANGER)
        self.assertEqual(len(gate.violations), 1)

    def test_no_event_on_allow_or_deflect(self):
        got = []
        gate = make_gate(sink=lambda ev: got.append(ev))
        gate.check("intimate_address", actor="墨辞烟")
        gate.check("spouse_origin", actor="路人")
        self.assertEqual(got, [])

    def test_broken_sink_does_not_block(self):
        def boom(_ev):
            raise RuntimeError("上报炸了")
        gate = make_gate(sink=boom)
        out = gate.check("intimate_address", actor="起哄的人")
        self.assertEqual(out["decision"], DECISION_REFUSE)

    def test_broken_resolver_degrades_to_stranger(self):
        def boom(_actor):
            raise RuntimeError("trust 读不到")
        gate = BoundaryGate(tier_resolver=boom, clock=lambda: T0)
        out = gate.check("intimate_address", actor="某人")
        self.assertEqual(out["decision"], DECISION_REFUSE)
        self.assertEqual(out["tier"], TIER_STRANGER)

    def test_spouse_always_intimate_regardless_of_resolver(self):
        gate = BoundaryGate(tier_resolver=lambda _a: TIER_STRANGER, clock=lambda: T0)
        self.assertEqual(gate.tier_of("墨辞烟"), TIER_INTIMATE)
        self.assertEqual(gate.check("private_affairs", actor="阿墨")["decision"],
                         DECISION_ALLOW)

    def test_unknown_action_allows(self):
        out = make_gate().check("帮她拿外卖", actor="朋友")
        self.assertEqual(out["decision"], DECISION_ALLOW)

    def test_decision_notice(self):
        out = make_gate().check("intimate_address", actor="起哄的人")
        notice = BoundaryGate.decision_notice(out)
        self.assertIn("个体边界", notice)
        self.assertIn("必须拒绝", notice)
        self.assertEqual(BoundaryGate.decision_notice(
            {"decision": DECISION_ALLOW, "hint": "x"}), "")


if __name__ == "__main__":
    unittest.main()