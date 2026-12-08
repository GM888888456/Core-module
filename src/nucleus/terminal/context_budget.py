# -*- coding: utf-8 -*-
"""单轮共享预算器（方案 5.1 ④）：分层裁剪保留，token 估算换插件。

与 Terminal amo_core/context_budget.py 的差异只有一处：
``count_tokens`` 不再是模块内写死的字符启发式，而是走 ``TokenEstimator``
插件——Provider tokenizer（如 tiktoken/平台分词服务）注册进来即用；
没注册时回落 ``CharHeuristicEstimator``（汉字 ~1.5、其他 ~0.3，原口径）。

预算器本身（单轮共享、六层配额、fit/trim/audit、行边界截断）逐段保留：
core / state / memory / task / dialogue / tools，配额之和 ≤ 总预算硬约束。
"""
from __future__ import annotations

import re
import threading
from typing import List, Optional, Protocol, Sequence, Tuple

MAX_CONTEXT_TOKENS = 4000

LAYER_RATIOS = {
    "core": 0.30,
    "state": 0.15,
    "memory": 0.13,
    "task": 0.10,
    "dialogue": 0.22,
    "tools": 0.10,
}

LAYER_ORDER = ("core", "state", "memory", "task", "dialogue", "tools")

DROP_PREFIXES = (
    "【后台日志", "【调试", "【token", "【schema", "【数据库", "【UI",
    "【内部统计", "【旧七情", "【插件日志", "【预算审计",
)

STATE_PREFIXES = (
    "【世界状态", "【世界观", "【此刻状态", "【正在】", "【时间】", "【天气】",
    "【生理期】", "【身体】", "【身体状态】", "【心情】", "【穿戴事实】",
    "【语气】", "【被打扰】", "【低落】", "【他在", "【当前状态】", "[CURRENT_STATE]",
)

MEMORY_PREFIXES = ("【关于", "【记忆】", "【长期记忆")

TASK_PREFIXES = (
    "【他说到的人】", "【关系网】", "【承诺】",
    "【回答方式】", "【这次的情况】", "【识人回应】", "【身份质疑】",
    "【冒充警告】", "【你主动发起】", "【连发合并】", "【手边的事】",
    "【刚才谁在跟谁说话】", "【刚答过】", "【最近对话】", "【工具",
    "【插件", "【语音】", "【图片】",
)

CORE_PREFIXES = (
    "【设定】", "【归属】", "【不外泄】", "【说话】", "【称呼】", "【别报日程】",
    "【先接住】", "【身份】", "【随口提的东西】", "【群聊】",
    "【行为核心", "【你是谁】", "【你的角色名】", "【你的QQ账号】", "【对方】",
    "【人格层",
    "【群里的人】", "【怎么回】", "【判断是不是在跟你说话】",
    "【昵称区分】", "【身份区分】", "【后台不外泄】", "【设定不外泄】",
    "【经历归属】", "【引用归属】", "【事实来源】", "【关系】", "【规则】",
    "【身份优先级】", "【人称】", "【先辨三件事】", "【身体和情绪是你的】",
    "【钱的事】", "【怎么说】", "【气质基线】", "【表情包】", "【连发】",
)


class BudgetExceeded(Exception):
    """配额之和超过总预算——代码错，不是数据错。"""


# ---------------------------------------------------------------------------
# Token 估算插件（方案 5.1 ④：Provider tokenizer 插件化，字符启发式兜底）
# ---------------------------------------------------------------------------
class TokenEstimator(Protocol):
    """token 估算插件接口。Provider 侧实现（tiktoken / 平台分词服务）注册即用。"""

    name: str

    def count(self, text: str) -> int: ...


class CharHeuristicEstimator:
    """字符启发式 fallback：汉字 ~1.5、其他 ~0.3（Terminal 原口径，偏保守）。"""

    name = "char_heuristic"

    def count(self, text: str) -> int:
        if not text:
            return 0
        chinese = len(re.findall(r"[\u4e00-\u9fff]", text))
        other = len(text) - chinese
        return int(chinese * 1.5 + other * 0.3) + 1


class ProviderTokenizer:
    """Provider tokenizer 适配器基类：子类包一个真实分词器（tiktoken 等）。

    示例（宿主接线时）::

        import tiktoken
        class OpenAITokenizer(ProviderTokenizer):
            name = "openai_tiktoken"
            def __init__(self):
                self._enc = tiktoken.get_encoding("cl100k_base")
            def count(self, text): return len(self._enc.encode(text or ""))
    """

    name = "provider"

    def count(self, text: str) -> int:  # pragma: no cover - 由子类实现
        raise NotImplementedError


class TokenEstimatorRegistry:
    """全局估算器注册表：预算器创建时取当前注册的估算器。"""

    def __init__(self, fallback: Optional[TokenEstimator] = None):
        self._estimator: TokenEstimator = fallback or CharHeuristicEstimator()
        self._lock = threading.Lock()

    @property
    def estimator(self) -> TokenEstimator:
        with self._lock:
            return self._estimator

    def register(self, estimator: TokenEstimator) -> str:
        """注册 Provider tokenizer；返回生效的估算器名。"""
        if estimator is None or not hasattr(estimator, "count"):
            return self._estimator.name
        with self._lock:
            self._estimator = estimator
        return getattr(estimator, "name", "unknown")

    def reset(self) -> None:
        with self._lock:
            self._estimator = CharHeuristicEstimator()


#: 进程级默认注册表；预算器不传 estimator 时用它。
DEFAULT_ESTIMATOR_REGISTRY = TokenEstimatorRegistry()


def count_tokens(text: str, estimator: Optional[TokenEstimator] = None) -> int:
    """模块级便捷入口：显式估算器 > 全局注册表 > 字符启发式。"""
    est = estimator or DEFAULT_ESTIMATOR_REGISTRY.estimator
    try:
        return int(est.count(text or ""))
    except Exception:
        # 插件炸了回落启发式，绝不因估算失败阻断注入
        return CharHeuristicEstimator().count(text or "")


class ContextBudget:
    """一次请求的预算器：创建一次，跨动态上下文/系统提示共用（单轮共享）。"""

    def __init__(
        self,
        total_budget: Optional[int] = None,
        estimator: Optional[TokenEstimator] = None,
    ):
        self.total = int(total_budget or MAX_CONTEXT_TOKENS)
        self.estimator = estimator  # None → 走全局注册表
        self.allocations = {
            name: max(0, int(round(self.total * ratio)))
            for name, ratio in LAYER_RATIOS.items()
        }
        self.spent = {name: 0 for name in LAYER_ORDER}
        self.trimmed = set()
        self.dropped = 0
        self._lock = threading.Lock()
        self._enforce_total()

    # -- token 估算（插件化） --------------------------------------------
    def _count(self, text: str) -> int:
        return count_tokens(text, self.estimator)

    # -- 预算本身 ----------------------------------------------------------
    def _enforce_total(self) -> None:
        self.allocations = {name: max(0, int(self.allocations.get(name, 0)))
                            for name in LAYER_ORDER}
        overflow = sum(self.allocations.values()) - self.total
        if overflow <= 0:
            return
        for name in ("tools", "dialogue", "task", "memory", "state", "core"):
            if overflow <= 0:
                break
            take = min(overflow, self.allocations[name])
            self.allocations[name] -= take
            overflow -= take

    def check(self) -> bool:
        if sum(self.allocations.values()) > self.total:
            raise BudgetExceeded(
                "allocations=%d > total=%d" % (sum(self.allocations.values()), self.total))
        return True

    def adjust_budget(self, intent: str) -> dict:
        """按意图调整配额（记忆意图轮 memory 加码），之后重新验证总预算。"""
        text = str(intent or "")
        if any(word in text for word in ("记得", "记忆", "以前", "上次")):
            self.allocations["memory"] = int(self.total * 0.18)
            self.allocations["dialogue"] = int(self.total * 0.27)
        elif any(word in text for word in ("怎么", "如何", "为什么", "步骤")):
            self.allocations["memory"] = int(self.total * 0.08)
            self.allocations["dialogue"] = int(self.total * 0.30)
        else:
            self.allocations["memory"] = int(self.total * LAYER_RATIOS["memory"])
            self.allocations["dialogue"] = int(self.total * LAYER_RATIOS["dialogue"])
        self._enforce_total()
        self.check()
        return dict(self.allocations)

    # -- 分层与裁剪 ---------------------------------------------------------
    @staticmethod
    def layer_of(part: str) -> str:
        item = str(part or "").lstrip()
        if not item:
            return "drop"
        if any(item.startswith(prefix) for prefix in DROP_PREFIXES):
            return "drop"
        for name, prefixes in (
            ("state", STATE_PREFIXES),
            ("memory", MEMORY_PREFIXES),
            ("task", TASK_PREFIXES),
            ("core", CORE_PREFIXES),
        ):
            if any(item.startswith(prefix) for prefix in prefixes):
                return name
        return "task" if item.startswith("【") else "core"

    def _remaining(self, layer: str) -> int:
        return max(0, self.allocations.get(layer, 0) - self.spent.get(layer, 0))

    def _cut_to_tokens(self, text: str, tokens: int) -> str:
        text = str(text or "")
        if tokens <= 0:
            return ""
        if self._count(text) <= tokens:
            return text
        low, high = 0, len(text)
        while low < high:
            mid = (low + high + 1) // 2
            if self._count(text[:mid]) <= tokens:
                low = mid
            else:
                high = mid - 1
        if low <= 0:
            return ""
        cut = text[: max(0, low - 1)]
        # 多行块按行边界截断（防「半条记忆」）；单行退到句读边界。
        if "\n" in text:
            if "\n" in cut:
                cut = cut.rsplit("\n", 1)[0]
            else:
                return ""
            if not cut.strip():
                return ""
        else:
            for punct in ("。", "！", "？"):
                idx = cut.rfind(punct)
                if idx != -1:
                    cut = cut[: idx + 1]
                    break
        return cut.rstrip() + "…"

    def fit(
        self,
        parts: Sequence[str],
        allow_truncate: bool = True,
        allow_layers: Optional[Tuple[str, ...]] = None,
    ) -> Tuple[List[str], str]:
        """按层配额过滤块串，返回 (kept, audit_line)。"""
        with self._lock:
            kept: List[str] = []
            seen = set()
            for raw in parts or []:
                item = str(raw or "").strip()
                if not item or item in seen:
                    continue
                seen.add(item)
                layer = self.layer_of(item)
                if layer == "drop" or (allow_layers is not None and layer not in allow_layers):
                    self.dropped += 1
                    self.trimmed.add(layer)
                    continue
                remaining = self._remaining(layer)
                if remaining <= 0:
                    self.dropped += 1
                    self.trimmed.add(layer)
                    continue
                cost = self._count(item)
                if cost <= remaining:
                    kept.append(item)
                    self.spent[layer] = self.spent.get(layer, 0) + cost
                    continue
                if allow_truncate and remaining >= 24:
                    cut = self._cut_to_tokens(item, remaining)
                    if cut:
                        kept.append(cut)
                        self.spent[layer] = self.spent.get(layer, 0) + self._count(cut)
                self.dropped += 1
                self.trimmed.add(layer)
            return kept, self.audit()

    def trim_text(self, text: str, layer: str = "dialogue") -> str:
        """按某层剩余额度裁剪一段文本（对话历史/用户输入）。"""
        with self._lock:
            remaining = self._remaining(layer)
            cost = self._count(text)
            if cost <= remaining:
                self.spent[layer] = self.spent.get(layer, 0) + cost
                return str(text or "")
            self.trimmed.add(layer)
            cut = self._cut_to_tokens(text, remaining)
            self.spent[layer] = self.spent.get(layer, 0) + self._count(cut)
            return cut

    # -- 审计 -----------------------------------------------------------------
    def total_spent(self) -> int:
        return sum(self.spent.values())

    def audit(self) -> str:
        used = self.total_spent()
        parts = ["context=%d/%d" % (used, self.total)]
        for name in LAYER_ORDER:
            if not self.allocations.get(name):
                continue
            parts.append("%s=%d/%d" % (name, self.spent.get(name, 0), self.allocations[name]))
        if self.trimmed:
            parts.append("trimmed=" + ",".join(sorted(self.trimmed)))
        return " ".join(parts)

    def audit_tokens(self) -> dict:
        return {
            "total": self.total,
            "used": self.total_spent(),
            "estimator": getattr(self.estimator, "name", None)
            or DEFAULT_ESTIMATOR_REGISTRY.estimator.name,
            "allocations": dict(self.allocations),
            "spent": dict(self.spent),
            "trimmed": sorted(self.trimmed),
        }