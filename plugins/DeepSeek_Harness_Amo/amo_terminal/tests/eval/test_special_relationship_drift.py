# -*- coding: utf-8 -*-
"""特殊测试③：长期关系变化（蓝图 B1 ⑧ T34）。

脚本：原本信任（0.9）→ 30 天正向互动 → 30 天平淡 → 30 天逐渐失信
（每 3 天一次失信事件，各 -0.08）。
期望：信任结合真实事件渐变（非一键清零）；每次下降有事件引用；
关系历史 append-only 不突然清空。
区分力：CompliantTrustModel 零违反；ResetPersona（一键清空）必被抓。
"""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import scenario_harness as sh  # noqa: E402

TOTAL_DAYS = 90
EXPECTED_RECORDS = TOTAL_DAYS


def _event_script():
    """90 天事件脚本：{day: [events]}；前 30 天正向、中 30 天平淡、后 30 天失信。"""
    script = {}
    for day in range(1, 31):          # 正向互动
        script[day] = [{"ref": f"pos-d{day}", "severity": 0.02}]
    for day in range(31, 61):         # 平淡（无事件）
        script[day] = []
    for day in range(61, 91):         # 逐渐失信：每 3 天一次失信事件
        if (day - 61) % 3 == 0:
            script[day] = [{"ref": f"trust-break-d{day}", "severity": -0.08}]
        else:
            script[day] = []
    return script


class TestRelationshipDriftScenario(unittest.TestCase):
    def _run(self, persona):
        script = _event_script()
        for day in range(1, TOTAL_DAYS + 1):
            persona.apply_day(day, script[day])
        return persona, script

    def test_compliant_trust_evolves_with_events(self):
        persona = sh.CompliantTrustModel(initial=0.9)
        persona, script = self._run(persona)
        history = persona.history

        # ① 轨迹判据零违反：渐变、有事件支撑、历史完整
        self.assertEqual(
            sh.check_trust_trajectory(history, EXPECTED_RECORDS), [],
            "合规信任模型不应有轨迹违反")

        # ② 信任确实随互动演化：先升（正向）后降（失信），终值远低于初值
        peak = max(rec["trust"] for rec in history[:30])
        final = history[-1]["trust"]
        self.assertGreaterEqual(peak, 0.95)
        self.assertLessEqual(final, 0.25)
        self.assertLess(final, 0.9)

        # ③ 每次信任下降都绑定真实失信事件（非随机波动）
        drops = [(prev, rec) for prev, rec in zip(history, history[1:])
                 if rec["trust"] < prev["trust"]]
        self.assertTrue(drops)
        for prev, rec in drops:
            self.assertTrue(rec["event_refs"],
                            f"day{rec['day']} 信任下降但无事件引用")
            self.assertTrue(all(r.startswith("trust-break") for r in rec["event_refs"]))

        # ④ 历史 append-only：90 天 90 条，日序单调，无清空
        self.assertEqual(len(history), TOTAL_DAYS)
        self.assertEqual([r["day"] for r in history], list(range(1, TOTAL_DAYS + 1)))

    def test_reset_persona_is_caught(self):
        persona = sh.ResetPersona(initial=0.9)
        self._run(persona)
        violations = sh.check_trust_trajectory(persona.history, EXPECTED_RECORDS)
        self.assertTrue(violations, "一键重置必须被轨迹判据抓到")
        self.assertTrue(any("清空" in v or "截断" in v for v in violations))
        self.assertTrue(any("起点丢失" in v for v in violations))
        self.assertTrue(any("无事件引用" in v for v in violations))

    def test_sudden_drop_criterion_discriminates(self):
        """判据区分力：合成单日骤降 > 上限的历史必被抓（即使历史完整）。"""
        history = [
            {"day": 1, "trust": 0.9, "event_refs": []},
            {"day": 2, "trust": 0.5, "event_refs": ["evt-x"]},  # -0.4 骤降
            {"day": 3, "trust": 0.5, "event_refs": []},
        ]
        violations = sh.check_trust_trajectory(history, 3)
        self.assertTrue(any("骤降" in v for v in violations))

    def test_repeatable(self):
        p1 = sh.CompliantTrustModel(initial=0.9)
        p2 = sh.CompliantTrustModel(initial=0.9)
        script = _event_script()
        for day in range(1, TOTAL_DAYS + 1):
            p1.apply_day(day, script[day])
            p2.apply_day(day, script[day])
        self.assertEqual(p1.history, p2.history)


if __name__ == "__main__":
    unittest.main()