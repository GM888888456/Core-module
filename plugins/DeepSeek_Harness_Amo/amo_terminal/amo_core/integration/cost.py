# -*- coding: utf-8 -*-
"""运行成本优化验证（蓝图⑤：轻量调度器，不每秒调模型）。

蓝图②-09/T31 的验收口径：

- **纯规则轮次 0 模型调用**：感知/内部更新/观察/到期检查/排序/去重
  都是规则；只有 DECIDING/REFLECTING 等阶段按预算调模型；
- **不每秒调模型**：调度器 tick 是纯规则的（时间/事件/状态三源），
  模拟 1 小时逐秒 tick 也不产生任何模型调用；
- **预算封顶**：每轮模型调用 ≤ budget_limit，用完即止（剩余工作
  留下轮）；模型钩子没注入 → 恒 0 调用；
- **模型是认知工具**：模型调用只发生在规划/反思档，规则档永不消费预算。

``CostMeter`` 汇总 hub 的循环/调度统计；``verify_lightweight`` 做
「模拟一小时逐秒 tick」的压力验证。
"""

from __future__ import annotations

from ..autonomy.cycle import STATUS_COMPLETED
from ..autonomy.scheduler import NEED_NONE, ModelBudget

#: 压力验证默认模拟时长（秒）：1 小时逐秒 tick
DEFAULT_SIMULATED_SECONDS = 3600


class CostMeter:
    """运行成本记账：模型调用/规则轮次/预算消费。"""

    def __init__(self, hub):
        self.hub = hub

    def report(self) -> dict:
        cycles = list(getattr(self.hub, "cycles", []) or [])
        total = len(cycles)
        model_calls = sum(int(c.get("model_calls") or 0) for c in cycles)
        rule_cycles = sum(1 for c in cycles
                          if int(c.get("model_calls") or 0) == 0
                          and str(c.get("status") or "") == STATUS_COMPLETED)
        by_mode: dict = {}
        for c in cycles:
            mode = str(c.get("mode") or "?")
            slot = by_mode.setdefault(
                mode, {"cycles": 0, "model_calls": 0, "completed": 0})
            slot["cycles"] += 1
            slot["model_calls"] += int(c.get("model_calls") or 0)
            if str(c.get("status") or "") == STATUS_COMPLETED:
                slot["completed"] += 1
        return {
            "cycles": total,
            "model_calls_total": model_calls,
            "model_calls_per_cycle": (round(model_calls / total, 4)
                                      if total else 0.0),
            "rule_cycles": rule_cycles,
            "rule_ratio": (round(rule_cycles / total, 4) if total else 0.0),
            "by_mode": by_mode,
            "model_hooks": {
                "model_planner": getattr(self.hub.orchestrator,
                                         "model_planner", None) is not None,
                "model_reflector": getattr(self.hub.orchestrator,
                                           "model_reflector", None) is not None,
            },
            "budget": self.hub.orchestrator.budget.to_dict(),
            "scheduler_stats": self.hub.scheduler.stats(),
        }

    def assert_lightweight(self, *, max_model_calls: int = 0) -> tuple:
        """当前 hub 的运行是否轻量：模型调用 ≤ 上限（缺省 0）。"""
        rep = self.report()
        ok = rep["model_calls_total"] <= max_model_calls
        return ok, rep


def verify_lightweight(hub, *, simulated_seconds: int = DEFAULT_SIMULATED_SECONDS,
                       tick_seconds: float = 1.0,
                       max_model_calls: int = 0) -> tuple:
    """压力验证：模拟 N 秒逐秒 tick，模型调用必须为 0（无模型钩子时）。

    - 调度器 tick 纯规则（到期/状态/事件三源都不调模型）；
    - 到期的自主循环也是纯规则（编排器规则钩子）；
    - 无模型钩子 → 全程 0 模型调用（「不每秒调模型」的机器验收）。

    返回 (ok, details)；details 含 tick 数/循环数/模型调用数/预算消费。
    """
    clock = hub.clock
    scheduler = hub.scheduler
    # 记基线
    base_ticks = len(scheduler.trace)
    base_cycles = len(hub.cycles)
    base_model = sum(int(c.get("model_calls") or 0) for c in hub.cycles)
    budget_before = scheduler.budget.to_dict()

    ticks = 0
    steps = max(1, int(simulated_seconds / max(0.001, tick_seconds)))
    for _ in range(steps):
        hub.tick()
        clock.advance(tick_seconds)
        ticks += 1

    cycles_run = len(hub.cycles) - base_cycles
    model_calls = (sum(int(c.get("model_calls") or 0) for c in hub.cycles)
                   - base_model)
    budget_after = scheduler.budget.to_dict()
    details = {
        "simulated_seconds": simulated_seconds,
        "ticks": ticks,
        "autonomous_cycles": cycles_run,
        "model_calls": model_calls,
        "budget_before": budget_before,
        "budget_after": budget_after,
        "model_hooks_present": (
            getattr(hub.orchestrator, "model_planner", None) is not None
            or getattr(hub.orchestrator, "model_reflector", None) is not None),
    }
    ok = (model_calls <= max_model_calls) if not details["model_hooks_present"] \
        else (model_calls <= max_model_calls * cycles_run + 1)
    # 调度器预算在纯规则 tick 中不应被消费（规则工作不占预算）
    if not details["model_hooks_present"]:
        ok = ok and budget_after.get("used", 0) == budget_before.get("used", 0)
    return ok, details


def budget_discipline() -> tuple:
    """预算语义单测级验证：规则档不占预算；超预算拒绝消费。"""
    b = ModelBudget(limit=2)
    ok_rule = b.consume(NEED_NONE)          # 规则：恒真且不计数
    rule_free = b.used == 0
    ok_1 = b.consume("PLAN")
    ok_2 = b.consume("REFLECT")
    ok_3 = b.consume("PLAN")                # 超预算 → False
    return (ok_rule and rule_free and ok_1 and ok_2 and not ok_3
            and b.used == 2 and b.exhausted), {
        "used": b.used, "calls": list(b.calls), "limit": b.limit}


__all__ = ["CostMeter", "verify_lightweight", "budget_discipline",
           "DEFAULT_SIMULATED_SECONDS"]