# -*- coding: utf-8 -*-
"""动态 Token 预算策略（方案 4.4.4）：NEXORA 自己的预算策略引擎。

与 ``context_budget.ContextBudget``（单轮六层共享预算器）的分工：
``ContextBudget`` 管「一轮对话里各块怎么分」；本模块管「一次模型请求的
总预算怎么来、怎么分、不够了怎么办」——即方案 4.4.4 的六条要求：

1. 读取 Provider 声明的上下文窗口（``ProviderProfile.context_window``）；
2. 预留模型输出 token（``output_reserve``）；
3. 预留工具调用和系统提示空间（``tool_reserve`` / ``system_reserve``）；
4. 依据任务类型动态分配历史/摘要/检索等十路预算
   （``TaskBudgetProfile.lane_weights`` + ``DynamicTokenBudget.allocate``）；
5. 预算不足时先去重、压缩和调整检索，不粗暴截断最早/最新消息
   （``dedupe`` / ``compress`` / ``retrieval_adjust`` / ``truncate_by_priority``
   四个升级阶梯原语，由 ContextEngine 按序调用）；
6. 记录每次请求的预算分配和实际 token 用量（``record_usage``）；
   支持不同模型使用不同策略配置（``StrategyRegistry``）。

条目协议 ``BudgetItem`` 是鸭子类型：只要具备 lane/content/tokens/score/
priority/source_id 即可（``context_engine.ContextItem`` 天然满足），本模块
不 import 上下文引擎，避免循环依赖。token 估算复用 ``context_budget`` 的
TokenEstimator 插件机制（Provider tokenizer 注册即用，字符启发式兜底）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace as _dc_replace
from typing import Any, Dict, Iterable, List, Mapping, Optional, Protocol, Sequence, Tuple

from .context_budget import TokenEstimator, count_tokens


# ---------------------------------------------------------------------------
# Provider 画像：上下文窗口 + 三类预留（4.4.4 第 1-3 条）
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ProviderProfile:
    """Provider 声明的窗口与预留。不同模型可注册不同画像（StrategyRegistry）。"""

    provider_id: str = "default"
    model_id: str = ""
    context_window: int = 8192
    output_reserve: int = 1024      # 预留模型输出 token
    tool_reserve: int = 512         # 预留工具调用空间
    system_reserve: int = 256       # 预留系统提示空间

    @property
    def usable_input_tokens(self) -> int:
        """可用于输入上下文的 token 上限（窗口 − 输出 − 工具 − 系统预留）。"""
        return max(
            0,
            self.context_window - self.output_reserve - self.tool_reserve - self.system_reserve,
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "provider_id": self.provider_id,
            "model_id": self.model_id,
            "context_window": self.context_window,
            "output_reserve": self.output_reserve,
            "tool_reserve": self.tool_reserve,
            "system_reserve": self.system_reserve,
            "usable_input_tokens": self.usable_input_tokens,
        }


# ---------------------------------------------------------------------------
# 任务类型 → 十路预算权重（4.4.4 第 4 条）
# ---------------------------------------------------------------------------

#: 十路 lane 常量（与 context_engine.CONTEXT_LANES 一致；此处只作为字符串键，
#: 不 import 引擎，避免循环依赖）。
LANE_SYSTEM_RULES = "system_rules"
LANE_SESSION_STATE = "session_state"
LANE_RECENT_MESSAGES = "recent_messages"
LANE_TASK_HISTORY = "task_history"
LANE_SUMMARIES = "summaries"
LANE_TOPIC_HISTORY = "topic_history"
LANE_USER_FACTS = "user_facts"
LANE_TOOL_RESULTS = "tool_results"
LANE_TRANSIENT = "transient_info"
LANE_PROVIDER_FORMAT = "provider_format"

CONTEXT_LANES: Tuple[str, ...] = (
    LANE_SYSTEM_RULES,
    LANE_SESSION_STATE,
    LANE_RECENT_MESSAGES,
    LANE_TASK_HISTORY,
    LANE_SUMMARIES,
    LANE_TOPIC_HISTORY,
    LANE_USER_FACTS,
    LANE_TOOL_RESULTS,
    LANE_TRANSIENT,
    LANE_PROVIDER_FORMAT,
)

#: 任务类型 → 各 lane 占总可用预算的权重（和 ≤ 1，余量为安全边际）。
DEFAULT_TASK_BUDGETS: Dict[str, Dict[str, float]] = {
    # 闲聊：最近消息窗口最大，检索/摘要次之，任务历史几乎不要。
    "chat": {
        LANE_SYSTEM_RULES: 0.08,
        LANE_SESSION_STATE: 0.06,
        LANE_RECENT_MESSAGES: 0.28,
        LANE_TASK_HISTORY: 0.02,
        LANE_SUMMARIES: 0.08,
        LANE_TOPIC_HISTORY: 0.14,
        LANE_USER_FACTS: 0.08,
        LANE_TOOL_RESULTS: 0.04,
        LANE_TRANSIENT: 0.04,
        LANE_PROVIDER_FORMAT: 0.06,
    },
    # 任务执行：任务必要历史与话题检索加重，最近窗口收窄。
    "task": {
        LANE_SYSTEM_RULES: 0.10,
        LANE_SESSION_STATE: 0.06,
        LANE_RECENT_MESSAGES: 0.18,
        LANE_TASK_HISTORY: 0.14,
        LANE_SUMMARIES: 0.10,
        LANE_TOPIC_HISTORY: 0.16,
        LANE_USER_FACTS: 0.08,
        LANE_TOOL_RESULTS: 0.08,
        LANE_TRANSIENT: 0.04,
        LANE_PROVIDER_FORMAT: 0.06,
    },
    # 检索型请求：话题历史/证据包最大。
    "retrieval": {
        LANE_SYSTEM_RULES: 0.06,
        LANE_SESSION_STATE: 0.04,
        LANE_RECENT_MESSAGES: 0.12,
        LANE_TASK_HISTORY: 0.04,
        LANE_SUMMARIES: 0.06,
        LANE_TOPIC_HISTORY: 0.34,
        LANE_USER_FACTS: 0.10,
        LANE_TOOL_RESULTS: 0.06,
        LANE_TRANSIENT: 0.04,
        LANE_PROVIDER_FORMAT: 0.06,
    },
    # 摘要型请求：摘要 lane 最大。
    "summary": {
        LANE_SYSTEM_RULES: 0.06,
        LANE_SESSION_STATE: 0.04,
        LANE_RECENT_MESSAGES: 0.10,
        LANE_TASK_HISTORY: 0.04,
        LANE_SUMMARIES: 0.34,
        LANE_TOPIC_HISTORY: 0.10,
        LANE_USER_FACTS: 0.10,
        LANE_TOOL_RESULTS: 0.04,
        LANE_TRANSIENT: 0.04,
        LANE_PROVIDER_FORMAT: 0.06,
    },
}

DEFAULT_TASK_TYPE = "chat"


# ---------------------------------------------------------------------------
# 条目协议：预算策略只认这些字段（ContextItem 结构满足）
# ---------------------------------------------------------------------------

class BudgetItem(Protocol):
    """预算升级阶梯消费的最小条目视图。"""

    lane: str
    content: str
    tokens: int
    score: float
    priority: int
    source_id: str


def _norm_content(content: str) -> str:
    """去重归一键：去空白/标点、小写（与 context_core.dedupe_memories 同口径）。"""
    return re.sub(r"[\s，。！？!?、；;：:,.!?\-]+", "", str(content or "")).lower()


def _cut_to_boundary(text: str, tokens: int, count) -> str:
    """边界感知压缩：按 token 预算截到行/句边界，绝不切半条。

    多行块退到行边界；单行退到句读边界；都找不到则返回空（宁可整条丢弃，
    也不留半句话——「不粗暴截断」的落地）。
    """
    text = str(text or "")
    if tokens <= 0 or count(text) <= tokens:
        return text
    low, high = 0, len(text)
    while low < high:
        mid = (low + high + 1) // 2
        if count(text[:mid]) <= tokens:
            low = mid
        else:
            high = mid - 1
    if low <= 0:
        return ""
    cut = text[: max(0, low - 1)]
    if "\n" in text:
        if "\n" in cut:
            cut = cut.rsplit("\n", 1)[0]
        else:
            return ""
        if not cut.strip():
            return ""
    else:
        for punct in ("。", "！", "？", ".", "!", "?"):
            idx = cut.rfind(punct)
            if idx != -1:
                cut = cut[: idx + 1]
                break
    return cut.rstrip() + "…"


# ---------------------------------------------------------------------------
# 策略注册表：不同模型不同策略配置（4.4.4 第 6 条）
# ---------------------------------------------------------------------------

@dataclass
class StrategyConfig:
    """一个模型（或 provider）的预算策略覆盖。"""

    profile: Optional[ProviderProfile] = None
    task_profile: Optional[TaskBudgetProfile] = None


@dataclass(frozen=True)
class TaskBudgetProfile:
    """任务类型 → lane 权重覆盖（缺省回落 DEFAULT_TASK_BUDGETS）。"""

    task_type: str = DEFAULT_TASK_TYPE
    lane_weights: Mapping[str, float] = field(default_factory=dict)


class StrategyRegistry:
    """model_id/provider_id → StrategyConfig 注册表。"""

    def __init__(self) -> None:
        self._configs: Dict[str, StrategyConfig] = {}

    def register(
        self,
        key: str,
        *,
        profile: Optional[ProviderProfile] = None,
        task_profile: Optional[TaskBudgetProfile] = None,
    ) -> None:
        self._configs[str(key)] = StrategyConfig(profile=profile, task_profile=task_profile)

    def resolve(self, key: str) -> Optional[StrategyConfig]:
        return self._configs.get(str(key))

    def keys(self) -> List[str]:
        return sorted(self._configs)


# ---------------------------------------------------------------------------
# 动态预算器：分配 + 升级阶梯原语 + 用量记录
# ---------------------------------------------------------------------------

@dataclass
class BudgetUsage:
    """一次请求的预算记录（4.4.4 第 6 条：分配 + 实际用量）。"""

    allocation: Dict[str, int] = field(default_factory=dict)
    estimated_tokens: int = 0
    actual_prompt_tokens: Optional[int] = None
    actual_completion_tokens: Optional[int] = None
    estimator: str = ""
    overrun: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "allocation": dict(self.allocation),
            "estimated_tokens": self.estimated_tokens,
            "actual_prompt_tokens": self.actual_prompt_tokens,
            "actual_completion_tokens": self.actual_completion_tokens,
            "estimator": self.estimator,
            "overrun": self.overrun,
        }


class DynamicTokenBudget:
    """一次请求的动态预算：分配、升级阶梯原语、用量记录。

    用法（ContextEngine 第 8 步）::

        alloc = budget.allocate(profile, task_type)
        kept, dropped = budget.dedupe(items)
        kept, actions = budget.compress(kept, alloc)
        new_limit = budget.retrieval_adjust(shortfall, current_limit)
        kept, omitted = budget.truncate_by_priority(kept, alloc)  # 最后手段
        usage = budget.record_usage(alloc, estimated, actual)
    """

    def __init__(
        self,
        *,
        estimator: Optional[TokenEstimator] = None,
        strategies: Optional[StrategyRegistry] = None,
        default_profile: Optional[ProviderProfile] = None,
        default_task_profile: Optional[TaskBudgetProfile] = None,
    ) -> None:
        self.estimator = estimator
        self.strategies = strategies or StrategyRegistry()
        self.default_profile = default_profile or ProviderProfile()
        self.default_task_profile = default_task_profile or TaskBudgetProfile()
        self._usage_history: List[BudgetUsage] = []

    # -- token 估算 ---------------------------------------------------------
    def count(self, text: str) -> int:
        return count_tokens(text, self.estimator)

    # -- 分配（4.4.4 第 1-4 条） ---------------------------------------------
    def resolve_profile(self, provider: str = "", model: str = "") -> ProviderProfile:
        """按 model/provider 取策略画像；未注册回落默认画像。"""
        for key in (model, provider):
            if not key:
                continue
            config = self.strategies.resolve(key)
            if config is not None and config.profile is not None:
                return config.profile
        return self.default_profile

    def resolve_task_weights(self, task_type: str) -> Dict[str, float]:
        """任务类型 → lane 权重；注册表覆盖 > 默认表 > 均分兜底。"""
        config = self.strategies.resolve(task_type)
        if config is not None and config.task_profile is not None:
            return dict(config.task_profile.lane_weights)
        if task_type in DEFAULT_TASK_BUDGETS:
            return dict(DEFAULT_TASK_BUDGETS[task_type])
        # 未登记的任务类型：均分（确定性兜底，不因缺配置而崩）。
        even = 1.0 / max(1, len(CONTEXT_LANES))
        return {lane: even for lane in CONTEXT_LANES}

    def allocate(
        self,
        profile: Optional[ProviderProfile] = None,
        task_type: str = DEFAULT_TASK_TYPE,
    ) -> Dict[str, int]:
        """十路预算分配：usable × 权重，取整后归一到 ≤ usable。"""
        profile = profile or self.default_profile
        weights = self.resolve_task_weights(task_type)
        usable = profile.usable_input_tokens
        alloc = {lane: max(0, int(usable * weights.get(lane, 0.0))) for lane in CONTEXT_LANES}
        total = sum(alloc.values())
        if total > usable and total > 0:
            scale = usable / total
            alloc = {lane: max(0, int(value * scale)) for lane, value in alloc.items()}
        return alloc

    # -- 升级阶梯 1：去重（4.4.4 第 5 条「先去重」） --------------------------
    def dedupe(self, items: Sequence[BudgetItem]) -> Tuple[List[BudgetItem], List[BudgetItem]]:
        """近重复条目去重：归一内容键相同者只留优先级最高/分数最高的一条。"""
        best: Dict[str, BudgetItem] = {}
        order: List[str] = []
        dropped: List[BudgetItem] = []
        for item in items or []:
            key = _norm_content(getattr(item, "content", ""))
            if not key:
                dropped.append(item)
                continue
            current = best.get(key)
            if current is None:
                best[key] = item
                order.append(key)
                continue
            # 同键：留优先级高（数值小）者；同级留分数高者。
            cur_pri = int(getattr(current, "priority", 99))
            new_pri = int(getattr(item, "priority", 99))
            if new_pri < cur_pri or (
                new_pri == cur_pri and float(getattr(item, "score", 0.0)) > float(getattr(current, "score", 0.0))
            ):
                best[key] = item
            else:
                dropped.append(item)
        return [best[key] for key in order], dropped

    # -- 升级阶梯 2：压缩（4.4.4 第 5 条「压缩」） ----------------------------
    def compress(
        self,
        items: Sequence[BudgetItem],
        allocation: Mapping[str, int],
    ) -> Tuple[List[BudgetItem], List[str]]:
        """超预算 lane 内逐条边界感知压缩；返回 (kept, actions)。

        压缩只动「超预算 lane」里的条目，且按 lane 优先级从低到高处理
        （低优先级 lane 先被压）；压不动的条目保留原样交给最后手段。
        """
        actions: List[str] = []
        by_lane: Dict[str, List[BudgetItem]] = {}
        for item in items or []:
            by_lane.setdefault(str(getattr(item, "lane", "")), []).append(item)

        # 低优先级 lane 先压（priority 数值大者先）。
        lane_order = sorted(
            by_lane,
            key=lambda lane: -max(
                (int(getattr(i, "priority", 99)) for i in by_lane[lane]), default=99
            ),
        )
        kept: List[BudgetItem] = []
        for lane in lane_order:
            lane_items = by_lane[lane]
            budget = int(allocation.get(lane, 0))
            used = 0
            for item in lane_items:
                tokens = int(getattr(item, "tokens", 0)) or self.count(getattr(item, "content", ""))
                if used + tokens <= budget:
                    kept.append(item)
                    used += tokens
                    continue
                remaining = budget - used
                if remaining < 24:
                    continue  # 剩余太少：整条放弃（不切半句）
                cut = _cut_to_boundary(getattr(item, "content", ""), remaining, self.count)
                if cut:
                    # 压缩条目替换为截断副本（token 数同步更新）；非 dataclass
                    # 条目保留原文（压缩动作仍记录，由调用方决定如何落地）。
                    try:
                        compressed_item = _dc_replace(item, content=cut, tokens=self.count(cut))
                    except Exception:
                        compressed_item = item
                    kept.append(compressed_item)
                    used += self.count(cut)
                    actions.append("compressed:%s" % lane)
                # 压不出来 → 丢弃该条（由 truncate_by_priority 统一记 omitted）
        return kept, actions

    # -- 升级阶梯 3：调整检索（4.4.4 第 5 条「调整检索」） ---------------------
    def retrieval_adjust(self, shortfall: int, current_limit: int, *, floor: int = 4) -> int:
        """预算缺口 → 建议的检索 top-k 缩减量（引擎据此重检索）。

        缺口越大缩得越狠，但保底 ``floor`` 条（检索路不能归零，否则
        topic_history lane 直接空掉，违背「调整检索而非砍上下文」）。
        """
        if shortfall <= 0:
            return int(current_limit)
        limit = max(1, int(current_limit))
        # 缺口占当前 limit 的比例决定缩减系数，至少砍半、至多砍到 floor。
        ratio = min(1.0, shortfall / max(1, limit * 64))
        reduced = int(limit * (1.0 - ratio))
        return max(floor, min(limit, reduced))

    # -- 升级阶梯 4（最后手段）：按优先级整条取舍 ------------------------------
    def truncate_by_priority(
        self,
        items: Sequence[BudgetItem],
        allocation: Mapping[str, int],
    ) -> Tuple[List[BudgetItem], List[BudgetItem]]:
        """最后手段：按 lane 优先级整条取舍（绝不切半条、不砍最早/最新消息）。

        排序键：lane 优先级（数值小者留）→ lane 内分数高者留。被裁者作为
        omitted 返回，由引擎写入 manifest（「被省略内容及原因」）。
        """
        kept: List[BudgetItem] = []
        omitted: List[BudgetItem] = []
        used: Dict[str, int] = {}
        ranked = sorted(
            items or [],
            key=lambda item: (
                int(getattr(item, "priority", 99)),
                -float(getattr(item, "score", 0.0)),
                str(getattr(item, "source_id", "")),
            ),
        )
        for item in ranked:
            lane = str(getattr(item, "lane", ""))
            tokens = int(getattr(item, "tokens", 0)) or self.count(getattr(item, "content", ""))
            if used.get(lane, 0) + tokens <= int(allocation.get(lane, 0)):
                kept.append(item)
                used[lane] = used.get(lane, 0) + tokens
            else:
                omitted.append(item)
        # 恢复原顺序（引擎按 lane/时间组织渲染，不按取舍序）。
        kept_set = {id(item) for item in kept}
        ordered = [item for item in (items or []) if id(item) in kept_set]
        return ordered, omitted

    # -- 用量记录（4.4.4 第 6 条） --------------------------------------------
    def record_usage(
        self,
        allocation: Mapping[str, int],
        estimated_tokens: int,
        *,
        actual_prompt_tokens: Optional[int] = None,
        actual_completion_tokens: Optional[int] = None,
    ) -> BudgetUsage:
        usage = BudgetUsage(
            allocation=dict(allocation),
            estimated_tokens=int(estimated_tokens),
            actual_prompt_tokens=actual_prompt_tokens,
            actual_completion_tokens=actual_completion_tokens,
            estimator=getattr(self.estimator, "name", "") or "char_heuristic",
            overrun=max(0, int(estimated_tokens) - sum(allocation.values())),
        )
        self._usage_history.append(usage)
        return usage

    @property
    def usage_history(self) -> List[BudgetUsage]:
        return list(self._usage_history)