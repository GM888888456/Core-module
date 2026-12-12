# -*- coding: utf-8 -*-
"""六阶段整合联调（integration，2026-12-07，蓝图 B1 实施路线 P0–P5 出口）。

九大系统（认知/记忆/心理/人格/行为/社会/生命历程/表达/自主＋Core）
各自建好后，本包做**整合联调**：

- ``hub``        IntegrationHub：统一数据层（同一 PsycheState）＋九大系统
                 组装＋统一事件入口＋三模式入口（实时/自主/深度反思）；
- ``linkage``    ClosedLoopTrace：记忆→情绪→判断→行动→经历→人格闭环
                 真跑通验证（每一跳都有可观察的状态变化证据）；
- ``scenarios``  ScenarioRunner：多场景连续运行（三模式交织、实时优先、
                 反思低频闸、状态跨周期连续）；
- ``anomaly``    AnomalyDetector：状态漂移/无限自言自语/权限越界检测；
- ``consistency`` ConsistencyEvaluator：核心身份跨场景稳定＋重启不变性；
- ``cost``       CostMeter：轻量调度器验证（纯规则轮次 0 模型调用、
                 不每秒调模型、预算封顶）。

设计纪律（与蓝图一致）：
- 只读组装既有系统模块，不改它们；所有外部依赖（数据平台）fail-open；
- 不调模型即可全量运行（模型钩子可选注入，缺省纯规则）；
- 时间可注入（FakeClock），联调测试确定性、无网络、秒级完成。
"""

from .anomaly import Anomaly, AnomalyDetector
from .clock import FakeClock
from .consistency import ConsistencyEvaluator
from .cost import CostMeter, budget_discipline, verify_lightweight
from .hub import IntegrationHub
from .linkage import ClosedLoopTrace, verify_closed_loop
from .scenarios import ScenarioRunner, ScenarioStep, daily_script, quiet_script

__all__ = [
    "IntegrationHub", "ClosedLoopTrace", "verify_closed_loop",
    "ScenarioRunner", "ScenarioStep", "daily_script", "quiet_script",
    "Anomaly", "AnomalyDetector", "ConsistencyEvaluator",
    "CostMeter", "verify_lightweight", "budget_discipline", "FakeClock",
]