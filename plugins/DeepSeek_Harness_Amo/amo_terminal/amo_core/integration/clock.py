# -*- coding: utf-8 -*-
"""可注入时钟（联调用）。

九大系统的所有模块都接受 ``clock`` callable；联调/测试用
``FakeClock`` 把时间固定住或按脚本推进，保证：

- 确定性（同一脚本两次运行结果一致）；
- 可模拟长时间（1 小时/24 小时）而真实耗时毫秒级；
- 不依赖 wall-clock（情绪衰减/动机积压/反思低频闸都按注入时间算）。
"""

from __future__ import annotations


class FakeClock:
    """``clock() -> float``；``advance(seconds)`` 推进；可 set 跳变。"""

    def __init__(self, t0: float = 1_700_000_000.0):
        self.t = float(t0)

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> float:
        self.t += float(seconds)
        return self.t

    def set(self, t: float) -> float:
        self.t = float(t)
        return self.t

    def __repr__(self) -> str:  # pragma: no cover
        return "FakeClock(t=%.3f)" % self.t


__all__ = ["FakeClock"]