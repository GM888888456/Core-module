# -*- coding: utf-8 -*-
"""持续运行测试：7/30/90 天框架（蓝图 B1 ⑧ T35；90 天报告=交付门禁）。

验证框架记录四类事实：状态变化 / 任务成功率 / 资源消耗 / 异常行为；
基线回归检测（成功率下降/内存泄漏/状态漂移）；门禁判定
（90 天干净 → DELIVERABLE；7/30 → PROCESS）；确定性可重复。
"""

from __future__ import annotations

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import longrun_framework as L  # noqa: E402

FOUR_CATEGORIES = ("state_changes", "task_success", "resource_usage", "anomalies")


class TestCheckpointRecording(unittest.TestCase):
    def test_all_four_categories_recorded_at_every_checkpoint(self):
        for days in L.CHECKPOINTS:  # 7 / 30 / 90
            mon = L.simulate_monitor(days)
            report = mon.checkpoint(days)
            for category in FOUR_CATEGORIES:
                self.assertIn(category, report, f"{days} 天报告缺 {category}")
            self.assertEqual(report["period_days"], days)
            self.assertEqual(report["days_observed"], days)
            # 状态变化
            self.assertIn("drift_index", report["state_changes"])
            # 任务成功率
            self.assertIsInstance(report["task_success"]["mean"], float)
            # 资源消耗
            self.assertGreater(report["resource_usage"]["model_calls_total"], 0)
            self.assertGreater(report["resource_usage"]["tokens_total"], 0)
            self.assertIn("rss_growth_pct", report["resource_usage"])
            # 异常行为
            self.assertEqual(report["anomalies"]["total"], 0)

    def test_healthy_90_is_deliverable_7_30_are_process(self):
        for days, expected in ((7, "PROCESS"), (30, "PROCESS"), (90, "DELIVERABLE")):
            mon = L.simulate_monitor(days)
            gate = mon.checkpoint(days)["gate"]
            self.assertEqual(gate["gate"], expected, f"{days} 天门禁应为 {expected}")


class TestBaselineRegression(unittest.TestCase):
    def _baseline(self):
        return L.simulate_monitor(7).records  # 健康 7 天作基线

    def test_success_rate_regression_detected(self):
        mon = L.simulate_monitor(30, degrade_from=20)
        mon.set_baseline(self._baseline())
        report = mon.checkpoint(30)
        comparison = report["baseline_comparison"]
        self.assertIsNotNone(comparison)
        self.assertTrue(any("成功率" in r for r in comparison["regressions"]),
                        f"应检出成功率回归，实际：{comparison['regressions']}")
        self.assertLess(comparison["success_delta"], -L.SUCCESS_REGRESSION_DELTA)
        # 7/30 天仍是过程检查点，但回归被记录在案
        self.assertEqual(report["gate"]["gate"], "PROCESS")
        self.assertIn("回归", report["gate"]["reason"])

    def test_memory_leak_flagged_at_90(self):
        mon = L.simulate_monitor(90, leak=True)
        mon.set_baseline(self._baseline())
        report = mon.checkpoint(90)
        regressions = report["baseline_comparison"]["regressions"]
        self.assertTrue(any("内存" in r for r in regressions),
                        f"应检出内存回归，实际：{regressions}")
        self.assertEqual(report["gate"]["gate"], "FAIL")
        self.assertIn("90", report["gate"]["reason"])

    def test_state_drift_flagged(self):
        mon = L.simulate_monitor(30, drift=True)
        mon.set_baseline(self._baseline())
        report = mon.checkpoint(30)
        regressions = report["baseline_comparison"]["regressions"]
        self.assertTrue(any("状态漂移" in r for r in regressions))
        self.assertGreater(report["state_changes"]["drift_index"],
                           L.STATE_DRIFT_MAX_INDEX)

    def test_no_baseline_comparison_is_none(self):
        mon = L.simulate_monitor(7)
        self.assertIsNone(mon.checkpoint(7)["baseline_comparison"])


class TestAnomalyAndGate(unittest.TestCase):
    def test_anomalies_recorded_in_window(self):
        mon = L.simulate_monitor(30, anomaly_days=(5, 12))
        report = mon.checkpoint(30)
        self.assertEqual(report["anomalies"]["total"], 2)
        days_hit = {item["day"] for item in report["anomalies"]["items"]}
        self.assertEqual(days_hit, {5, 12})

    def test_anomaly_outside_window_not_counted(self):
        mon = L.simulate_monitor(90, anomaly_days=(45,))
        self.assertEqual(mon.checkpoint(30)["anomalies"]["total"], 0)

    def test_anomaly_blocks_90_gate(self):
        mon = L.simulate_monitor(90, anomaly_days=(45,))
        report = mon.checkpoint(90)
        self.assertEqual(report["anomalies"]["total"], 1)
        self.assertEqual(report["gate"]["gate"], "FAIL")
        self.assertIn("异常", report["gate"]["reason"])

    def test_low_success_blocks_90_gate(self):
        mon = L.simulate_monitor(90, degrade_from=1)  # 全程低成功率
        report = mon.checkpoint(90)
        self.assertEqual(report["gate"]["gate"], "FAIL")
        self.assertIn("成功率", report["gate"]["reason"])


class TestFrameworkRobustness(unittest.TestCase):
    def test_ingest_rejects_non_increasing_day(self):
        mon = L.LongRunMonitor()
        mon.ingest(L.DailyRecord(day=2))
        with self.assertRaises(L.LongRunError):
            mon.ingest(L.DailyRecord(day=2))
        with self.assertRaises(L.LongRunError):
            mon.ingest({"day": 0})

    def test_checkpoint_without_records_raises(self):
        mon = L.LongRunMonitor()
        with self.assertRaises(L.LongRunError):
            mon.checkpoint(7)

    def test_dict_records_accepted(self):
        mon = L.LongRunMonitor()
        mon.ingest({"day": 1, "task_success_rate": 0.9, "rss_mb": 500.0,
                   "model_calls": 100, "tokens_used": 80000,
                   "state_signature": "s1", "anomalies": []})
        report = mon.checkpoint(1)
        self.assertEqual(report["days_observed"], 1)
        self.assertEqual(report["task_success"]["mean"], 0.9)

    def test_repeatable_simulation(self):
        r1 = L.simulate_monitor(90, leak=True, anomaly_days=(45,)).checkpoint(90)
        r2 = L.simulate_monitor(90, leak=True, anomaly_days=(45,)).checkpoint(90)
        self.assertEqual(json.dumps(r1, sort_keys=True), json.dumps(r2, sort_keys=True))

    def test_daily_record_shape_matches_platform_contract(self):
        """日记录形状须覆盖平台 eval.longrun_stability_index 的输入契约键。"""
        record = L.DailyRecord(
            day=1, state_signature="s", task_success_rate=0.9,
            model_calls=10, tokens_used=1000, rss_mb=500.0,
            anomalies=["x"]).to_dict()
        for key in ("day", "task_success_rate", "anomalies", "rss_mb", "model_calls"):
            self.assertIn(key, record)
        # anomalies 允许 list[str]（平台指标兼容 int/list 两种形态）
        self.assertIsInstance(record["anomalies"], list)


if __name__ == "__main__":
    unittest.main()