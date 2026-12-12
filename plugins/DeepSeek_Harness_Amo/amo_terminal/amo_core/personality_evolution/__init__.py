# -*- coding: utf-8 -*-
"""人格演化引擎·插件侧（2026-12-07，蓝图 B1 ⑦ / 任务 T14）。

数据平台是人格真源（persona_traits / persona_evolution_steps /
persona_versions）；插件侧只有两件东西：

* ``client``     fail-open HTTP 客户端：把 live 互动写成演化链步骤
                 （经历→认知→状态变化→证据），并读取版本/链；
* ``projection`` 三层人格投影（只读消费侧）：核心人格只读、长期人格
                 随版本快照缓慢更新、即时状态透明传递——**即时状态永不
                 写回核心/长期**（一次经历不直接改长期人格）。

真源永远在平台：模型与回复层只消费 ``projection.to_persona_fragment()``，
不持有状态真源（蓝图 ④ 原则）。
"""

from amo_core.personality_evolution.client import (  # noqa: F401
    PersonalityEvolutionClient,
)
from amo_core.personality_evolution.projection import (  # noqa: F401
    PersonalityProjection,
)

__all__ = ["PersonalityEvolutionClient", "PersonalityProjection"]