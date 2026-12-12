# -*- coding: utf-8 -*-
"""tests/integration 共享装置：路径插入 + hub 工厂。

    python -m pytest tests/integration/ -q

九大系统联调测试共用：FakeClock（确定性时间）+ build_hub（无网络、
无平台、纯规则、秒级完成）。
"""

from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from amo_core.integration import FakeClock, IntegrationHub  # noqa: E402


def build_hub(*, clock=None, store=None, **kw):
    """联调标准 hub：自主循环 60s、反思间隔 300s（测试尺度）。"""
    kw.setdefault("autonomy_interval", 60.0)
    kw.setdefault("reflection_interval", 300.0)
    return IntegrationHub(clock=clock or FakeClock(), store=store, **kw)