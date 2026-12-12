# -*- coding: utf-8 -*-
"""context_budget.py —— 上下文预算的唯一入口（2026-11-30 晚重写）

原则
----
1. **只有一个总预算**：``MAX_CONTEXT_TOKENS``。所有层都从它里面申请。
2. **只有这里算 token**：其它模块只产生「块」，不决定注入多少。
3. **硬约束**：每层配额之和 ≤ 总预算；``check()`` 超了直接抛 BudgetExceeded。
4. **可审计**：每轮输出一行 ``context=3120/4000 core=... state=...``，
   花钱异常时一眼看出是哪层爆了。

四层（前缀分类，见 LAYER_PREFIXES）
-----------------------------------
A 常驻 core     ：人格、身份、行为规则——每轮都要
B 状态 state    ：时间/天气/心情/日程/生理/语气——事实层
C 任务 task     ：群聊、关系网、承诺、记忆、临时说明——用到才注入
D 永不注入 drop ：插件内部日志、token 统计、调试信息等
"""

from __future__ import annotations

import re
import threading

#: 唯一的默认总预算（token）。配置可按轮覆盖，但默认值只在这里。
MAX_CONTEXT_TOKENS = 4000

#: 各层默认占比（加起来 = 1.0，乘总预算后由 _enforce_total 保证不超）
LAYER_RATIOS = {
    "core": 0.30,     # 人格 + 唯一规则块 + 群名单（每轮都在）
    "state": 0.15,    # 时间/天气/心情/日程/生理/语气
    # 2026-12-06（Agent8 定值）：memory 0.10→0.13——线上审计 memory 常年
    # 399-400/400 打满被截（"半条记忆"是「不理解上下文」根因之一）；0.13≈520
    # token≈多容 2-3 条完整记忆。份额从 dialogue 出：审计 dialogue 常年 0/1000
    # （对话历史走 AstrBot 自己的会话历史，不占这层）。记忆意图轮由
    # adjust_budget 另给 0.18（≈720 token，6 条召回塞得下）。
    "memory": 0.13,
    "task": 0.10,     # 关系网/承诺/临时说明
    "dialogue": 0.22,  # 聊天本身最不该被压：8 条近聊 ≈ 350 token，够用
    "tools": 0.10,
}

#: 层的固定顺序（也是裁剪时的优先级：后面的先让）
LAYER_ORDER = ("core", "state", "memory", "task", "dialogue", "tools")

#: 永远不注入模型的块
DROP_PREFIXES = (
    "【后台日志", "【调试", "【token", "【schema", "【数据库", "【UI",
    "【内部统计", "【旧七情", "【插件日志", "【预算审计",
)

#: 状态层（事实）
STATE_PREFIXES = (
    "【世界状态", "【世界观", "【此刻状态", "【正在】", "【时间】", "【天气】",
    "【生理期】", "【身体】", "【身体状态】", "【心情】", "【穿戴事实】",
    "【语气】", "【被打扰】", "【低落】", "【他在", "【当前状态】", "[CURRENT_STATE]",
)

#: 记忆层
MEMORY_PREFIXES = ("【关于", "【记忆】", "【长期记忆")

#: 任务层（用到才给）
TASK_PREFIXES = (
    "【他说到的人】", "【关系网】", "【承诺】",
    "【回答方式】", "【这次的情况】", "【识人回应】", "【身份质疑】",
    "【冒充警告】", "【你主动发起】", "【连发合并】", "【手边的事】",
    "【刚才谁在跟谁说话】", "【刚答过】", "【最近对话】", "【工具",
    "【插件", "【语音】", "【图片】",
)

#: 常驻层（即使没标【】也算 core：人格正文以「姓名：」这类开头）
CORE_PREFIXES = (
    # core_rules.py 的规则块（唯一来源，这里只认标签）
    "【设定】", "【归属】", "【不外泄】", "【说话】", "【称呼】", "【别报日程】",
    "【先接住】", "【身份】", "【随口提的东西】", "【群聊】",
    # 身份事实与兼容旧标签
    "【行为核心", "【你是谁】", "【你的角色名】", "【你的QQ账号】", "【对方】",
    # 2026-12-07（人格层）：成为人的维度激活行＋每轮随机性——跟人设置身层，
    # 不进 task 层（task 常年打满被裁，人格层就白注入了）。
    "【人格层",
    "【群里的人】", "【怎么回】", "【判断是不是在跟你说话】",
    "【昵称区分】", "【身份区分】", "【后台不外泄】", "【设定不外泄】",
    "【经历归属】", "【引用归属】", "【事实来源】", "【关系】", "【规则】",
    "【身份优先级】", "【人称】", "【先辨三件事】", "【身体和情绪是你的】",
    "【钱的事】", "【怎么说】", "【气质基线】", "【表情包】", "【连发】",
)

#: 兼容旧 context_policy 的常量：正文只从 core_rules 取，绝不再存第三份文案。
try:
    from .core_rules import core_text as _core_text
except Exception:  # pragma: no cover
    try:
        from core_rules import core_text as _core_text  # type: ignore
    except Exception:
        _core_text = None

BEHAVIOR_CORE = _core_text() if _core_text else ""


class BudgetExceeded(Exception):
    """配额之和超过总预算——这是代码错，不是数据错。"""


def count_tokens(text):
    """粗略 token 估算：汉字 ~1.5，其他字符 ~0.3（对 Claude 偏保守）。"""
    if not text:
        return 0
    chinese = len(re.findall(r"[\u4e00-\u9fff]", text))
    other = len(text) - chinese
    return int(chinese * 1.5 + other * 0.3) + 1


class ContextBudget:
    """一次请求的预算器：创建一次，跨动态上下文/系统提示共用。"""

    def __init__(self, total_budget=None):
        self.total = int(total_budget or MAX_CONTEXT_TOKENS)
        self.allocations = {
            name: max(0, int(round(self.total * ratio)))
            for name, ratio in LAYER_RATIOS.items()
        }
        self.spent = {name: 0 for name in LAYER_ORDER}
        self.trimmed = set()
        self.dropped = 0
        self._lock = threading.Lock()
        self._enforce_total()

    # ------------------------------------------------------------------
    # 预算本身
    # ------------------------------------------------------------------
    def _enforce_total(self):
        """硬约束：配额之和不得超过总预算。"""
        self.allocations = {name: max(0, int(self.allocations.get(name, 0)))
                            for name in LAYER_ORDER}
        overflow = sum(self.allocations.values()) - self.total
        if overflow <= 0:
            return
        # 从最低优先级开始削：tools → dialogue → task → memory → state
        for name in ("tools", "dialogue", "task", "memory", "state", "core"):
            if overflow <= 0:
                break
            take = min(overflow, self.allocations[name])
            self.allocations[name] -= take
            overflow -= take

    def check(self):
        if sum(self.allocations.values()) > self.total:
            raise BudgetExceeded(
                "allocations=%d > total=%d" % (sum(self.allocations.values()), self.total)
            )
        return True

    def adjust_budget(self, intent):
        """按意图调整配额，之后必须重新验证总预算（旧版本这里会 4100>4000）。"""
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

    # ------------------------------------------------------------------
    # 分层与裁剪
    # ------------------------------------------------------------------
    @staticmethod
    def layer_of(part):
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
        # 人格正文没有【】前缀（「姓名：沈心沫…」）→ 常驻层
        return "task" if item.startswith("【") else "core"

    def _remaining(self, layer):
        return max(0, self.allocations.get(layer, 0) - self.spent.get(layer, 0))

    @staticmethod
    def _cut_to_tokens(text, tokens):
        text = str(text or "")
        if tokens <= 0:
            return ""
        if count_tokens(text) <= tokens:
            return text
        low, high = 0, len(text)
        while low < high:
            mid = (low + high + 1) // 2
            if count_tokens(text[:mid]) <= tokens:
                low = mid
            else:
                high = mid - 1
        if low <= 0:
            return ""
        cut = text[: max(0, low - 1)]
        # 2026-12-06（Agent4 · 断链修复 / Agent8 回归 test_budget_linecut）：
        # 多行块（记忆列表等）按行边界截断——字符级截断会注入"半条记忆"；
        # 一行完整行都放不下时返回空（fit 按 drop 处理）。单行文本退到句读
        # 边界（。！？），不切半句。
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

    def fit(self, parts, allow_truncate=True, allow_layers=None):
        """按层配额过滤一串块，返回 (kept_parts, audit_line)。

        ``allow_layers``：只允许某些层参与（动态上下文只申请 state/task，
        core 留给系统提示的人格与规则，避免同一份规则被两处抢预算）。
        """
        with self._lock:
            kept = []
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
                cost = count_tokens(item)
                if cost <= remaining:
                    kept.append(item)
                    self.spent[layer] = self.spent.get(layer, 0) + cost
                    continue
                if allow_truncate and remaining >= 24:
                    cut = self._cut_to_tokens(item, remaining)
                    if cut:
                        kept.append(cut)
                        self.spent[layer] = self.spent.get(layer, 0) + count_tokens(cut)
                self.dropped += 1
                self.trimmed.add(layer)
            return kept, self.audit()

    def trim_text(self, text, layer="dialogue"):
        """按某层剩余额度裁剪一段文本（对话历史/用户输入）。"""
        with self._lock:
            remaining = self._remaining(layer)
            cost = count_tokens(text)
            if cost <= remaining:
                self.spent[layer] = self.spent.get(layer, 0) + cost
                return str(text or "")
            self.trimmed.add(layer)
            cut = self._cut_to_tokens(text, remaining)
            self.spent[layer] = self.spent.get(layer, 0) + count_tokens(cut)
            return cut

    # ------------------------------------------------------------------
    # 审计
    # ------------------------------------------------------------------
    def total_spent(self):
        return sum(self.spent.values())

    def audit(self):
        used = self.total_spent()
        parts = ["context=%d/%d" % (used, self.total)]
        for name in LAYER_ORDER:
            if not self.allocations.get(name):
                continue
            parts.append("%s=%d/%d" % (name, self.spent.get(name, 0), self.allocations[name]))
        if self.trimmed:
            parts.append("trimmed=" + ",".join(sorted(self.trimmed)))
        return " ".join(parts)

    def audit_tokens(self):
        """给外部日志用的精简字典（不是提示词内容）。"""
        return {
            "total": self.total,
            "used": self.total_spent(),
            "allocations": dict(self.allocations),
            "spent": dict(self.spent),
            "trimmed": sorted(self.trimmed),
        }
