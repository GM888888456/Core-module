# -*- coding: utf-8 -*-
"""持续运行测试框架：7/30/90 天（蓝图 B1 ⑧ T35）。

记录四类运行事实（用户规格）：状态变化 / 任务成功率 / 资源消耗 / 异常行为。
- LongRunMonitor：按日 ingest 观测记录，checkpoint(days) 出周期报告；
  支持基线对比（回归检测）；90 天干净 → DELIVERABLE（交付门禁），
  7/30 天为 PROCESS 过程检查点。
- simulate_monitor：确定性遥测生成器（无随机、可重复），可注入
  成功率退化 / 内存泄漏 / 状态漂移 / 异常日。

日记录形状与数据平台 eval/metrics.py 的 longrun_stability_index 输入契约
对齐（day/task_success_rate/anomalies/rss_mb/model_calls；anomalies 兼容
int 计数与 list[str] 两种形态）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from statistics import mean
from typing import Any, Dict, List, Optional, Union

CHECKPOINTS = (7, 30, 90)

# 门禁阈值（与平台 eval 模块口径一致）
SUCCESS_GATE_MIN = 0.8            # 90 天交付要求平均任务成功率 ≥ 0.8
SUCCESS_REGRESSION_DELTA = 0.1    # 相对基线跌幅超此值 → 回归
RSS_GROWTH_TOLERANCE_PCT = 50.0   # 内存相对增长超此百分比 → 回归
STATE_DRIFT_MAX_INDEX = 0.5       # 状态变化频率超此比例 → 回归


class LongRunError(ValueError):
    """记录非法 / 窗口无数据。"""


@dataclass
class DailyRecord:
    """单日运行观测（字段即持续运行测试的记录口径）。"""

    day: int
    state_signature: str = ""
    task_success_rate: Optional[float] = None
    model_calls: int = 0
    tokens_used: int = 0
    rss_mb: float = 0.0
    anomalies: List[str] = field(default_factory=list)
    notes: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "day": self.day,
            "state_signature": self.state_signature,
            "task_success_rate": self.task_success_rate,
            "model_calls": self.model_calls,
            "tokens_used": self.tokens_used,
            "rss_mb": self.rss_mb,
            "anomalies": list(self.anomalies),
            "notes": self.notes,
        }


def _coerce_record(record: Union[DailyRecord, Dict[str, Any]]) -> DailyRecord:
    if isinstance(record, DailyRecord):
        return record
    if isinstance(record, dict):
        known = {f for f in DailyRecord.__dataclass_fields__}  # type: ignore[attr-defined]
        return DailyRecord(**{k: v for k, v in record.items() if k in known})
    raise LongRunError(f"无法识别的运行记录：{record!r}")


def _anomaly_count(record: DailyRecord) -> int:
    return len(record.anomalies) if isinstance(record.anomalies, (list, tuple)) \
        else int(record.anomalies or 0)


class LongRunMonitor:
    """按日收集运行记录，产出 7/30/90 天检查点报告。"""

    def __init__(self) -> None:
        self._records: List[DailyRecord] = []
        self._baseline: Optional[List[DailyRecord]] = None

    # ------------------------------------------------------------ 采集
    def ingest(self, record: Union[DailyRecord, Dict[str, Any]]) -> DailyRecord:
        rec = _coerce_record(record)
        if not isinstance(rec.day, int) or rec.day < 1:
            raise LongRunError(f"day 必须为正整数，得到 {rec.day!r}")
        if self._records and rec.day <= self._records[-1].day:
            raise LongRunError(
                f"day 必须严格递增：{rec.day} ≤ 上一条 {self._records[-1].day}")
        self._records.append(rec)
        return rec

    def set_baseline(self, records: List[Union[DailyRecord, Dict[str, Any]]]) -> None:
        self._baseline = [_coerce_record(r) for r in records]

    @property
    def records(self) -> List[DailyRecord]:
        return list(self._records)

    # ------------------------------------------------------------ 报告
    def checkpoint(self, days: int) -> Dict[str, Any]:
        window = [r for r in self._records if r.day <= days]
        if not window:
            raise LongRunError(f"周期 {days} 天内无任何运行记录")
        observed = len(window)

        # ① 状态变化
        sig_changes = sum(1 for a, b in zip(window, window[1:])
                          if a.state_signature != b.state_signature)
        drift_index = round(sig_changes / (observed - 1), 4) if observed > 1 else 0.0
        state_changes = {
            "count": sig_changes,
            "drift_index": drift_index,
            "signatures_observed": len({r.state_signature for r in window}),
        }

        # ② 任务成功率
        rates = [r.task_success_rate for r in window
                 if isinstance(r.task_success_rate, (int, float))]
        success_mean = round(mean(rates), 4) if rates else None
        trend = None
        if observed >= 3 and rates:
            third = max(1, observed // 3)
            head = [r.task_success_rate for r in window[:third]
                    if isinstance(r.task_success_rate, (int, float))]
            tail = [r.task_success_rate for r in window[-third:]
                    if isinstance(r.task_success_rate, (int, float))]
            if head and tail:
                trend = round(mean(tail) - mean(head), 4)
        task_success = {
            "mean": success_mean,
            "days_with_data": len(rates),
            "trend": trend,
        }

        # ③ 资源消耗
        rss_values = [r.rss_mb for r in window if isinstance(r.rss_mb, (int, float))
                      and r.rss_mb > 0]
        rss_growth_pct = None
        if len(rss_values) >= 2:
            rss_growth_pct = round((rss_values[-1] / rss_values[0] - 1.0) * 100, 2)
        resource_usage = {
            "model_calls_total": sum(r.model_calls for r in window),
            "tokens_total": sum(r.tokens_used for r in window),
            "rss_first_mb": rss_values[0] if rss_values else None,
            "rss_peak_mb": max(rss_values) if rss_values else None,
            "rss_growth_pct": rss_growth_pct,
        }

        # ④ 异常行为
        anomaly_items = [
            {"day": r.day, "anomaly": a}
            for r in window for a in (r.anomalies or [])
        ]
        anomalies = {"total": len(anomaly_items), "items": anomaly_items}

        baseline_comparison = self._compare_baseline(window)
        gate = self._gate(days, anomalies["total"], success_mean,
                          baseline_comparison, resource_usage)

        return {
            "period_days": days,
            "days_observed": observed,
            "state_changes": state_changes,
            "task_success": task_success,
            "resource_usage": resource_usage,
            "anomalies": anomalies,
            "baseline_comparison": baseline_comparison,
            "gate": gate,
        }

    # ------------------------------------------------------------ 内部
    def _baseline_stats(self) -> Optional[Dict[str, Any]]:
        if not self._baseline:
            return None
        rates = [r.task_success_rate for r in self._baseline
                 if isinstance(r.task_success_rate, (int, float))]
        rss = [r.rss_mb for r in self._baseline
               if isinstance(r.rss_mb, (int, float)) and r.rss_mb > 0]
        growth = None
        if len(rss) >= 2:
            growth = round((rss[-1] / rss[0] - 1.0) * 100, 2)
        changes = sum(1 for a, b in zip(self._baseline, self._baseline[1:])
                      if a.state_signature != b.state_signature)
        n = len(self._baseline)
        return {
            "success_mean": round(mean(rates), 4) if rates else None,
            "rss_growth_pct": growth,
            "state_drift_index": round(changes / (n - 1), 4) if n > 1 else 0.0,
        }

    def _compare_baseline(self, window: List[DailyRecord]) -> Optional[Dict[str, Any]]:
        base = self._baseline_stats()
        if base is None:
            return None
        rates = [r.task_success_rate for r in window
                 if isinstance(r.task_success_rate, (int, float))]
        cur_mean = round(mean(rates), 4) if rates else None
        rss = [r.rss_mb for r in window if isinstance(r.rss_mb, (int, float))
               and r.rss_mb > 0]
        cur_growth = round((rss[-1] / rss[0] - 1.0) * 100, 2) if len(rss) >= 2 else None
        changes = sum(1 for a, b in zip(window, window[1:])
                      if a.state_signature != b.state_signature)
        n = len(window)
        cur_drift = round(changes / (n - 1), 4) if n > 1 else 0.0

        regressions: List[str] = []
        if base["success_mean"] is not None and cur_mean is not None:
            delta = round(cur_mean - base["success_mean"], 4)
            if delta < -SUCCESS_REGRESSION_DELTA:
                regressions.append(
                    f"任务成功率较基线下降 {abs(delta):.2f}（> {SUCCESS_REGRESSION_DELTA}）")
        else:
            delta = None
        if cur_growth is not None and \
                cur_growth > RSS_GROWTH_TOLERANCE_PCT:
            regressions.append(
                f"内存相对增长 {cur_growth:.1f}% 超容忍 {RSS_GROWTH_TOLERANCE_PCT}%")
        if cur_drift > STATE_DRIFT_MAX_INDEX:
            regressions.append(
                f"状态漂移频率 {cur_drift:.2f} 超上限 {STATE_DRIFT_MAX_INDEX}")

        return {
            "baseline": base,
            "current": {
                "success_mean": cur_mean,
                "rss_growth_pct": cur_growth,
                "state_drift_index": cur_drift,
            },
            "success_delta": delta,
            "regressions": regressions,
        }

    def _gate(self, days: int, anomaly_total: int, success_mean: Optional[float],
              baseline_comparison: Optional[Dict[str, Any]],
              resource_usage: Dict[str, Any]) -> Dict[str, str]:
        regressions = (baseline_comparison or {}).get("regressions", [])
        if days == 90:
            if anomaly_total > 0:
                return {"gate": "FAIL",
                        "reason": f"90 天内出现 {anomaly_total} 起异常行为"}
            if regressions:
                return {"gate": "FAIL",
                        "reason": "90 天内出现回归：" + "；".join(regressions)}
            if success_mean is None:
                return {"gate": "FAIL", "reason": "90 天交付门禁要求任务成功率数据"}
            if success_mean < SUCCESS_GATE_MIN:
                return {"gate": "FAIL",
                        "reason": f"平均任务成功率 {success_mean} < {SUCCESS_GATE_MIN}"}
            return {"gate": "DELIVERABLE",
                    "reason": "90 天无异常、无回归、成功率达标（可交付门禁通过）"}
        flags: List[str] = []
        if anomaly_total > 0:
            flags.append(f"异常 {anomaly_total} 起")
        if regressions:
            flags.append("回归：" + "；".join(regressions))
        reason = f"{days} 天为过程检查点，不作交付判定"
        if flags:
            reason += "；需注意：" + "；".join(flags)
        return {"gate": "PROCESS", "reason": reason}


# ------------------------------------------------------------ 确定性遥测模拟
def simulate_monitor(
    days: int,
    degrade_from: Optional[int] = None,
    leak: bool = False,
    drift: bool = False,
    anomaly_days: Union[int, List[int]] = (),
    base_success: float = 0.9,
) -> LongRunMonitor:
    """生成确定性日记录流（无随机，可重复）。

    degrade_from: 该日起任务成功率退化到 0.45；
    leak: rss 每日 ×1.02（内存泄漏形态）；
    drift: 状态签名每日变化（状态漂移形态）；
    anomaly_days: 注入异常的日子（int 或 list[int]）。
    """
    if isinstance(anomaly_days, int):
        anomaly_days = [anomaly_days]
    anomaly_set = set(anomaly_days)
    mon = LongRunMonitor()
    for day in range(1, days + 1):
        success = base_success
        if degrade_from is not None and day >= degrade_from:
            success = 0.45
        wiggle = 0.02 * (((day * 7) % 3) - 1)  # 确定性微扰 -0.02..0.02
        success = round(min(1.0, max(0.0, success + wiggle)), 4)
        rss = round(500 * (1.02 ** (day - 1)), 2) if leak else round(500 + 0.5 * day, 2)
        calls = 120 + (day % 5) * 3
        if drift:
            sig = f"sig-{day}"
        elif day % 7 == 0:
            sig = f"stable-sig-{day // 7}"
        else:
            sig = "stable-sig"
        mon.ingest(DailyRecord(
            day=day,
            state_signature=sig,
            task_success_rate=success,
            model_calls=calls,
            tokens_used=calls * 800,
            rss_mb=rss,
            anomalies=["simulated-anomaly"] if day in anomaly_set else [],
        ))
    return mon