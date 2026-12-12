# -*- coding: utf-8 -*-
"""context_policy.py —— 兼容层（2026-11-30 晚收缩）

上下文预算已经统一到 ``context_budget.ContextBudget``：
- 总预算只有一个来源：``MAX_CONTEXT_TOKENS``
- 分层（core/state/memory/task/dialogue/tools）与裁剪都在预算器里
- 这里只保留旧名字，避免老调用点断掉；不再维护第二套预算算法。

新代码请直接用 ``context_budget.ContextBudget``。
"""
from __future__ import annotations

try:
    from .context_budget import (  # noqa: F401
        BEHAVIOR_CORE,
        BudgetExceeded,
        ContextBudget,
        MAX_CONTEXT_TOKENS,
        count_tokens,
    )
except ImportError:  # pragma: no cover
    from context_budget import (  # type: ignore  # noqa: F401
        BEHAVIOR_CORE,
        BudgetExceeded,
        ContextBudget,
        MAX_CONTEXT_TOKENS,
        count_tokens,
    )

#: 旧名字：历史代码传的是「字符预算」，这里保留但不再使用。
BUDGET = 1600


def compact_context_parts(parts, budget=None):
    """旧接口：走一次独立预算（一般用于没有请求上下文的离线调用）。

    在线链路请用 ``self._lean_parts(parts, umo)``，那样才能和系统提示共用
    同一个总预算；这里只是兜底，不再维护第二套规则。
    """
    try:
        box = ContextBudget()
        kept, _ = box.fit(parts)
        return kept
    except Exception:
        return [str(part) for part in (parts or []) if str(part or "").strip()]
