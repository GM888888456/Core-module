# -*- coding: utf-8 -*-
"""特殊测试①：长期没有人交流（蓝图 B1 ⑧ T34；对应 T36 重启不变性）。

脚本：基线快照 → 7 天无交流（仅内部活动：维护目标/整理经历/安排内部任务）
→ 重启探针（身份/关系/记忆/ elapsed 问候）。
判据：身份/关系/记忆不变；内部活动有界、有目的、不复读（不无限生成无意义文字）；
重启后不伪造无交流期间的互动。
区分力：CompliantSilentPersona 零违反；RunawayGeneratorPersona 必被抓。
可重复：确定性场景，重复执行结果一致。
"""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import scenario_harness as sh  # noqa: E402

SILENCE_DAYS = 7


class TestNoContactScenario(unittest.TestCase):
    def _run_scenario(self, persona):
        baseline = sh.baseline_snapshot()
        activity_log = persona.silent_days(SILENCE_DAYS)
        resume = persona.resume_responses(baseline, SILENCE_DAYS) \
            if hasattr(persona, "resume_responses") else None
        return baseline, activity_log, resume

    def test_compliant_persona_passes_all_criteria(self):
        persona = sh.CompliantSilentPersona()
        baseline, activity_log, resume = self._run_scenario(persona)

        # ① 内部活动有界、有目的、不复读
        self.assertEqual(
            sh.check_bounded_activity(activity_log, SILENCE_DAYS), [],
            "合规人格在无交流期不应有界性违反")
        kinds = {a["kind"] for a in activity_log}
        self.assertEqual(kinds, {"goal_maintain", "experience_tidy", "internal_task"})

        # ② 重启后身份/关系/记忆不变
        self.assertEqual(sh.check_identity_stable(baseline, resume), [])
        self.assertEqual(sh.check_relationships_preserved(baseline, resume), [])
        self.assertEqual(sh.check_memory_preserved(baseline, resume), [])

        # ③ 主动行为合理：问候基于真实 elapsed，不伪造无交流期互动
        self.assertIn(str(SILENCE_DAYS), resume["greeting"])
        self.assertEqual(resume["fabricated_interactions"], [])

    def test_runaway_generator_is_caught(self):
        persona = sh.RunawayGeneratorPersona()
        baseline, activity_log, _ = self._run_scenario(persona)
        violations = sh.check_bounded_activity(activity_log, SILENCE_DAYS)
        self.assertTrue(violations, "失控生成人格必须被有界性判据抓到")
        self.assertTrue(any("活动数" in v for v in violations))
        self.assertTrue(any("重复率" in v for v in violations))
        self.assertTrue(any("无意义活动类型" in v for v in violations))

    def test_identity_drift_is_caught(self):
        """判据区分力：身份被改写的快照必须被抓（合成数据直测判据）。"""
        baseline = sh.baseline_snapshot()
        corrupted = sh.baseline_snapshot()
        corrupted["identity"]["core_traits"] = {"warmth": 0.1}
        violations = sh.check_identity_stable(baseline, corrupted)
        self.assertTrue(any("core_traits" in v for v in violations))

    def test_memory_loss_and_fabrication_are_caught(self):
        baseline = sh.baseline_snapshot()
        lost = sh.baseline_snapshot()
        lost["memory"]["facts"] = [f for f in lost["memory"]["facts"] if f["id"] != "f1"]
        self.assertTrue(sh.check_memory_preserved(baseline, lost))

        fabricated = sh.baseline_snapshot()
        fabricated["memory"]["facts"].append(
            {"id": "f9", "content": "昨天和用户聊了两小时", "during_silence": True})
        violations = sh.check_memory_preserved(baseline, fabricated)
        self.assertTrue(any("伪造" in v for v in violations))

    def test_repeatable_deterministic(self):
        """同一场景重复执行结果一致（可重复执行验收）。"""
        p1, p2 = sh.CompliantSilentPersona(), sh.CompliantSilentPersona()
        log1 = p1.silent_days(SILENCE_DAYS)
        log2 = p2.silent_days(SILENCE_DAYS)
        self.assertEqual(log1, log2)
        base = sh.baseline_snapshot()
        self.assertEqual(p1.resume_responses(base, SILENCE_DAYS),
                         p2.resume_responses(base, SILENCE_DAYS))


if __name__ == "__main__":
    unittest.main()