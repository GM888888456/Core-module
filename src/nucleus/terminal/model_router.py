# -*- coding: utf-8 -*-
"""Model Router（方案 5.1 ⑦）：辅助模型路由与错误分类 ＋ 五档认知路由。

[迁移 2026-12-08] 自 Terminal amo_core/provider_router.py 迁入：
- 错误分类（classify_error / ERROR_KINDS）原样保留；
- 五档认知路由（MODEL_TIERS/TASK_TIER_MAP/NO_MODEL_TASKS/TIER_FALLBACK）原样保留；
- 候选配置来源由 ``plugin.cfg_str`` 改为构造注入的 ``config``（ContextServices.config），
  ``plugin`` 参数保留为兼容位（任何有 cfg_str 的对象都能当配置源）。

规矩：

- **不写死任何 provider id/模型名**：候选只来自配置（`aux_provider_<kind>` /
  `model_tier_<tier>`），留空就走主模型；
- 失败要分得清：不是所有异常都变成空字符串；
- 选谁、为什么不选另一个、为什么降级，都要能说出来（`reason`）。

五档认知路由（MODEL_TIERS）：轻量/中等/强推理/生成/嵌入。**模型不是人格本身**——
人格状态/经历/行为历史由 psyche/state 系统维护，模型只是认知计算工具；
本模块只存路由观测数据（健康/计数），从不持有状态真源。
轻量调度器管时间/事件/状态，只有需要理解/推理/规划/反思的任务才经
pick_tier() 调模型（NO_MODEL_TASKS 里的任务返回 None，不调）——省成本。

健康状态只在内存里记，重启就清空——不落盘、不猜远端额度。
"""

from __future__ import annotations

import asyncio
import time

#: 规范 5.3 的错误分类
ERROR_KINDS = (
    "provider_unavailable",
    "timeout",
    "quota_exceeded",
    "capability_not_supported",
    "invalid_output",
    "parse_error",
    "unknown",
)

#: 关键词 → 分类（按顺序匹配，越具体越靠前）
_ERROR_PATTERNS = (
    ("quota_exceeded", ("quota", "insufficient", "余额", "额度", "402", "payment")),
    ("timeout", ("timeout", "timed out", "超时", "deadline")),
    ("capability_not_supported", ("not support", "unsupported", "vision", "image", "不支持", "400")),
    ("provider_unavailable", ("not found", "unavailable", "connection", "connect", "refused",
                              "dns", "ssl", "403", "404", "500", "502", "503", "504")),
    ("invalid_output", ("invalid", "empty", "schema", "格式", "无法解析")),
    ("parse_error", ("json", "decode", "parse")),
)

#: 健康缓存有效期（秒）：同一次故障不反复探
HEALTH_TTL = 120

# ---------------------------------------------------------------- 五档认知路由（蓝图 B1 ④）
#
# 模型不是人格本身：Amo 的人格状态/经历/行为历史由自己的系统维护（psyche/state），
# 模型只是认知计算工具——只消费状态投影（persona_fragment/external_expression_hint），
# 永远不持有状态真源。所以这一层只做「任务 → 档位 → 候选模型」的映射，
# 不存任何人格数据；路由决策照旧带 reason。

#: 五档认知档位
MODEL_TIERS = ("light", "mid", "strong", "gen", "embed")

#: 档位说明（进 reason/日志，说不清用途的档位不要上）
TIER_LABELS = {
    "light": "轻量模型（分类/情绪线索识别/信息抽取）",
    "mid": "中等模型（日常理解/关系分析/事件总结）",
    "strong": "强推理模型（复杂决策/长期规划/价值冲突）",
    "gen": "生成模型（自然语言表达/日常对话）",
    "embed": "嵌入模型（记忆检索/相似事件匹配）",
}

#: 任务类型 → 档位（蓝图 ④ 映射表）。
#: 不在表里、也不在 NO_MODEL_TASKS 里的任务 → 未映射，不猜，走主模型。
TASK_TIER_MAP = {
    # ① 轻量：分类/情绪线索/抽取（既有 aux kind：classify/emotion/extract）
    "classify": "light",
    "emotion": "light",          # 情绪线索识别（botstyle_classifier 类）
    "extract": "light",          # 信息抽取（event_client 提取）
    "judge": "light",            # 判分/预筛 ≈ 分类（既有 aux kind）
    # ② 中等：日常理解/关系分析/事件总结
    "understand": "mid",
    "relation": "mid",           # 关系分析
    "summarize": "mid",          # 事件总结
    # ③ 强推理：复杂决策/长期规划/价值冲突（llm_service.decide、深度反思）
    "decide": "strong",
    "plan": "strong",            # 长期规划
    "reflect": "strong",         # 深度反思
    "conflict": "strong",        # 价值冲突
    # ④ 生成：语言表达/日常对话 —— 默认就是主模型（persona/chat 既有）
    "gen": "gen",
    "chat": "gen",
    "express": "gen",
    "polish": "gen",             # 润色/去八股也是语言表达（既有 aux kind）
    # ⑤ 嵌入：记忆检索/相似事件匹配（平台 local_semantic + memory_embeddings）
    "embed": "embed",
    "retrieve": "embed",         # 记忆检索
    "similar": "embed",          # 相似事件匹配
    "memory_retrieval": "embed",
}

#: 轻量调度器自己的活：时间/事件/状态记账，**不需要调模型**。
#: 调度循环先过 needs_model()/tier_for_task()，只在要理解/推理/规划/反思时才碰模型
#: ——不每秒循环调模型，省成本（蓝图：轻量调度器管时间/事件/状态）。
NO_MODEL_TASKS = frozenset({
    "tick", "heartbeat", "timer", "schedule", "time_check",
    "bookkeep", "state_write", "event_record", "persist",
})

#: 降级链：本档整体不可用时接着试哪档（蓝图验收：轻量失败→中等→主模型）。
#: 空元组 = 直接落主模型；降级只往「更可用」走，不往更贵走。
TIER_FALLBACK = {
    "light": ("mid",),
    "mid": (),
    "strong": (),
    "gen": (),
    "embed": (),
}

#: 档位 → 既有 aux_provider_<kind> 回落（不破坏现网：
#: model_tier_<tier> 留空时，先认老配置，老配置也空才落主模型）。
TIER_LEGACY_KINDS = {
    "light": ("classify", "emotion", "extract", "judge"),
    "mid": ("understand", "relation", "summarize"),
    "strong": ("decide", "plan", "reflect"),
    "gen": ("gen", "chat", "polish"),
    "embed": ("embed", "retrieve", "memory_retrieval"),
}


def classify_error(exc) -> str:
    """把异常归到 ERROR_KINDS 里的一类。"""
    text = ("%s %s" % (type(exc).__name__, exc)).lower()
    for kind, words in _ERROR_PATTERNS:
        if any(word.lower() in text for word in words):
            return kind
    return "unknown"


class ProviderRouter:
    """辅助用途的候选链路：配置 → 健康缓存 → 主模型兜底。

    [迁移 2026-12-08 方案5.1⑦] 候选配置改为显式注入（ContextServices.config
    或任意 cfg_str 同构对象）；``plugin`` 参数保留为可选兼容位。
    """

    def __init__(self, config=None):
        self._health = {}       # provider_id -> (ok, ts, error_kind)
        self._calls = {}        # kind -> 次数（观测用，不落盘）
        self._tier_calls = {}   # tier -> 次数（观测用，不落盘）
        self._config = config   # ConfigSource（get_str）或 None
        #: 注意：这里只有路由观测数据，**没有也不该有人格状态**——
        #: 状态真源在 psyche/state（插件侧），模型层只是计算工具。

    def _cfg_str(self, source, key: str, default: str = "") -> str:
        """配置读取：注入的 config 优先；plugin 兼容位走 cfg_str。"""
        cfg = self._config if self._config is not None else source
        if cfg is None:
            return default
        try:
            if hasattr(cfg, "get_str"):
                return str(cfg.get_str(key, default) or "")
            return str(cfg.cfg_str(key, default) or "")  # AstrBot 插件同构
        except Exception:
            return default

    # ------------------------------------------------------------ 五档路由
    @staticmethod
    def tier_for_task(task):
        """任务类型 → (档位, reason)。非认知任务返回 (None, reason)：调度器自己的活，别调模型。"""
        t = str(task or "").strip().lower()
        if t in NO_MODEL_TASKS:
            return None, "「%s」是轻量调度器自己的活（时间/事件/状态），不需要调模型" % t
        tier = TASK_TIER_MAP.get(t)
        if tier:
            return tier, "任务 %s → %s 档（%s）" % (t, tier, TIER_LABELS[tier])
        return None, "任务 %s 未映射到认知档位，不猜，走主模型" % t

    @staticmethod
    def needs_model(task):
        """这个任务到底要不要碰模型——调度循环调模型前先问这句（省成本）。"""
        return ProviderRouter.tier_for_task(task)[0] is not None

    @staticmethod
    def tier_candidates(router, tier):
        """某档的候选：先 model_tier_<tier>（新配置），再回落既有 aux_provider_<kind>（不破坏现网）。"""
        seen, ordered = set(), []
        keys = ["model_tier_" + str(tier)]
        keys += ["aux_provider_" + k for k in TIER_LEGACY_KINDS.get(str(tier), ())]
        for key in keys:
            conf = router._cfg_str(None, key, "")
            for item in conf.replace("，", ",").split(","):
                pid = item.strip()
                if pid and pid not in seen:
                    seen.add(pid)
                    ordered.append(pid)
        return tuple(ordered)

    async def pick_tier(self, plugin, task, getter):
        """按任务类型路由：任务→档位→候选→降级链→主模型。

        返回 (provider, tier, reason)。provider 为 None = 走主模型；
        全程不写任何人格状态——模型挂了，状态还在插件/平台侧。
        """
        tier, why = self.tier_for_task(task)
        if tier is None:
            return None, None, why
        self._tier_calls[tier] = self._tier_calls.get(tier, 0) + 1
        notes = []
        for t in [tier] + list(TIER_FALLBACK.get(tier, ())):
            ids = self.tier_candidates(self, t)
            if not ids:
                if t == "gen":
                    notes.append("生成档默认就是主模型（人格/对话既有），不另配模型")
                elif t == "embed":
                    notes.append("嵌入走平台 local_semantic/memory_embeddings，不经 LLM 辅助路由")
                else:
                    notes.append("%s 档未配置（model_tier_%s 与旧 aux 均空）" % (t, t))
                continue
            provider, reason = await self._pick_from(ids, getter)
            if provider is not None:
                skipped = ("（前级未用：%s）" % "；".join(notes)) if notes else ""
                return provider, t, "【%s 档】%s%s" % (t, reason, skipped)
            notes.append("%s 档%s" % (t, reason))
        # 降级链走完仍无可用 → 主模型；人格状态不受影响（状态在插件/平台，不在模型）
        return None, tier, "；".join(notes) + "；降级链走完仍无可用 → 走主模型（人格状态在插件/平台侧，不受影响）"

    async def _pick_from(self, ids, getter):
        """从给定候选里挑（复用健康缓存）；都不可用返回 (None, reason)。"""
        tried = []
        for pid in ids:
            if not self.healthy(pid):
                tried.append("%s(近期失败已跳过)" % pid)
                continue
            provider = await getter(pid)
            if provider is None:
                self.note(pid, False, RuntimeError("not found"))
                tried.append("%s(取不到)" % pid)
                continue
            self.note(pid, True)
            skipped = ("（先跳过了：%s）" % "；".join(tried)) if tried else ""
            return provider, "用配置的 %s%s" % (pid, skipped)
        return None, "候选都不可用（%s）" % "；".join(tried)

    # ---------------------------------------------------------------- 候选
    def candidates(self, kind):
        """某个用途配置了哪些候选（逗号分隔）；没配置返回空元组。"""
        conf = self._cfg_str(None, "aux_provider_" + str(kind), "")
        return tuple(item.strip() for item in conf.replace("，", ",").split(",") if item.strip())

    # ---------------------------------------------------------------- 健康
    def healthy(self, provider_id) -> bool:
        ok, stamp, _kind = self._health.get(str(provider_id), (True, 0, ""))
        if time.time() - stamp > HEALTH_TTL:
            return True
        return ok

    def note(self, provider_id, ok, exc=None):
        self._health[str(provider_id)] = (bool(ok), time.time(),
                                          "" if ok else classify_error(exc))

    def health(self) -> dict:
        return {pid: {"ok": ok, "kind": kind} for pid, (ok, _ts, kind) in self._health.items()}

    # ---------------------------------------------------------------- 选择
    async def pick(self, plugin, kind, getter):
        """返回 (provider, reason)。getter(provider_id) 是异步取 provider 的函数。"""
        self._calls[kind] = self._calls.get(kind, 0) + 1
        tried = []
        # 修复（2026-12-08，Agent001 钉桩）：candidates 只收 kind（原式多传
        # plugin 必 TypeError）；plugin 参数保留作宿主侧标识（legacy 签名）。
        for pid in self.candidates(kind):
            if not self.healthy(pid):
                tried.append("%s(近期失败已跳过)" % pid)
                continue
            provider = await getter(pid)
            if provider is None:
                self.note(pid, False, RuntimeError("not found"))
                tried.append("%s(取不到)" % pid)
                continue
            self.note(pid, True)
            # 规范 5.4：要能说清「为什么选它、为什么没选别的」
            skipped = ("（先跳过了：%s）" % "；".join(tried)) if tried else ""
            return provider, "用配置的 %s%s" % (pid, skipped)
        if not tried:
            return None, "未配置 aux_provider_%s，走主模型" % kind
        return None, "候选都不可用（%s），走主模型" % "；".join(tried)

    def stats(self) -> dict:
        return {"calls": dict(self._calls), "tiers": dict(self._tier_calls),
                "health": self.health()}


__all__ = ["ERROR_KINDS", "classify_error", "ProviderRouter", "HEALTH_TTL",
           "MODEL_TIERS", "TIER_LABELS", "TASK_TIER_MAP", "NO_MODEL_TASKS",
           "TIER_FALLBACK", "TIER_LEGACY_KINDS"]
