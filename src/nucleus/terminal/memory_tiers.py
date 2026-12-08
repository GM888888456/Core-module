# -*- coding: utf-8 -*-
# [迁移 2026-12-08 方案5.1⑤] 自 Terminal amo_core/memory_tiers.py 原样迁入（纯函数、无 astrbot 依赖）。
"""记忆轻重分层 + 摘要链。

抄功能逻辑（非整插件），来源：
- astrbot_plugin_memory_companion/core/memory_tier.py：imprint/important/normal
  三档、词表命中定档（亲密/承诺/里程碑/冲突四组标记词）、S9/S10 的防误判护栏
  （单命中不钉死、群聊摘要封顶 important、自动 imprint 要证据门禁＋confidence）、
  「人工标档不可推翻、自动档每次重算」、归档豁免 is_protected_from_retention；
- astrbot_plugin_memory_companion/core/summarizer.py 的 `interval_elapsed`：
  摘要的「到点没有」判定（首条发生时间 + 间隔分钟数）。

适配我们的架构：档位写进条目的 metadata.memory_tier（data-platform 条目）或
kv 里的摘要链记录；本模块不碰存储，摘要链用注入的 kv_get/kv_set 回调。
纯标准库、无 astrbot 依赖，可独立单测。
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from typing import Any, Iterable, List, Mapping, Optional

TIER_IMPRINT = "imprint"      # 刻骨：原文留着，永不归档
TIER_IMPORTANT = "important"  # 要紧：留得久，慢慢模糊
TIER_NORMAL = "normal"        # 日常：照常衰减
TIER_CHOICES = (TIER_IMPRINT, TIER_IMPORTANT, TIER_NORMAL)

DURABILITY_BY_TIER = {
    TIER_IMPRINT: "pinned",
    TIER_IMPORTANT: "durable",
    TIER_NORMAL: "normal",
}

TIER_BY_DURABILITY = {
    "pinned": TIER_IMPRINT,
    "durable": TIER_IMPORTANT,
    "normal": TIER_NORMAL,
    "short": TIER_NORMAL,
    "ephemeral": TIER_NORMAL,
}

PROTECTED_TAGS = frozenset({"manual", "protected", "keep", "no_decay"})

# 亲密 / 身体 —— 用户要的是「这种话保留原文」。
# 注意（memory_companion S 系列教训）：不收单字「胸/床/裸/脱」——它们会把
# 「胸牌」「胸闷」「脱发」「裸色」「硬床」误判成刻骨记忆，一旦判错就被钉成
# 永不归档。
INTIMATE_MARKERS = (
    "做爱", "上床", "床事", "同床", "床上", "睡你", "睡我", "和你睡", "抱你睡",
    "亲你", "舌吻", "深吻", "摸你", "摸我", "你的身体", "我的身体",
    "赤裸", "裸体", "全裸", "脱衣", "脱光", "脱下", "脱掉", "内衣", "内裤", "高潮",
    "呻吟", "喘息", "色色", "涩涩", "性欲", "发情", "湿了", "硬了", "射了",
    "想要你", "占有你", "舔", "吻你", "胸部", "摸胸", "揉胸", "胸罩", "腿间",
    "怀孕", "避孕", "套子", "调教", "抱我", "抱着我", "撒娇要",
)

# 承诺 / 誓言 —— 说出口的话，比心情重要。
COMMITMENT_MARKERS = (
    "答应你", "答应我", "我保证", "我发誓", "发誓", "承诺", "约定", "说好了",
    "不会离开", "不会丢下", "永远", "一直陪", "陪着你", "等着你", "回来找你",
    "不会忘", "记住", "别忘",
)

# 里程碑 —— 第一次，是回头能看见的路标。
MILESTONE_MARKERS = (
    "第一次", "初见", "初次", "定情", "告白", "在一起", "纪念日", "生日",
)

# 冲突 / 和好 —— 有过裂缝又补上的地方，最不该忘。
CONFLICT_MARKERS = (
    "吵架", "吵了", "冷战", "生气", "委屈", "道歉", "对不起", "和好", "原谅",
    "误会", "哭", "难过", "受伤", "不安",
)

# 这些类型的记忆本身就是「她自己决定要记住的」，进来就高一档。
STRONG_MEMORY_TYPES = frozenset({
    "manual_memory",
    "explicit_memory",
    "assertion",
    "user_preference",
    "relationship_claim",
    "core_memory",
})


def compact(text: Any, limit: int = 4000) -> str:
    value = str(text or "").strip()
    if not value:
        return ""
    return value[:max(1, int(limit or 4000))]


def marker_hits(text: str, markers: Iterable[str]) -> int:
    """数「命中了几个不同的说法」，长词优先，命中过的片段不再重复计分。"""
    if not text:
        return 0
    remaining = text
    hits = 0
    for marker in sorted((m for m in markers if m), key=len, reverse=True):
        if marker in remaining:
            hits += 1
            remaining = remaining.replace(marker, "\u0000")
    return hits


def normalize_llm_tier(value: Any) -> str:
    cleaned = str(value or "").strip().lower()
    return cleaned if cleaned in TIER_CHOICES else ""


def classify_tier(
    content: Any,
    *,
    memory_type: str = "",
    durability: str = "normal",
    importance: float = 0.0,
    tags: Iterable[Any] | None = None,
    metadata: Mapping[str, Any] | None = None,
    scope: str = "",
    confidence: float | None = None,
    summary_quality: str = "",
) -> str:
    """定这条记忆的档位。已经被人为标高的不往回降。

    完整移植 memory_companion 的判定顺序：人工档 > 已记 durability >
    保护标签 > regex 降级候选 > LLM 档（带证据门禁/群聊封顶/置信度护栏）>
    词表命中。importance 不用来抬档（真实库里 68% 的行挤在 0.8-0.9，
    拿它当判据等于所有记忆一样重要）。
    """
    declared = str(durability or "").strip().lower()
    meta = metadata if isinstance(metadata, Mapping) else {}
    recorded = str(meta.get("memory_tier") or "").strip().lower()
    memory_type_key = str(memory_type or "").strip().lower()
    scope_key = str(scope or meta.get("scope") or "").strip().lower()
    # 只有「人手动定的档」才不可推翻（S10）。自动算出来的档位每次都重算，
    # 规则改严以后，以前的误判能被改回来，而不是永久钉死。
    manual_mark = bool(meta.get("memory_tier_manual"))
    if str(meta.get("managed_by") or "").strip().lower() in {"memory_panel", "panel", "user"}:
        manual_mark = True
    if memory_type_key == "core_memory":
        manual_mark = True
    if recorded in TIER_CHOICES and manual_mark:
        return recorded
    if recorded not in TIER_CHOICES and declared in {"pinned", "durable"}:
        return TIER_BY_DURABILITY[declared]

    tag_set = {str(tag).strip().casefold() for tag in (tags or []) if str(tag).strip()}
    if tag_set & PROTECTED_TAGS:
        return TIER_IMPRINT

    # 降级为候选的单轮正则抽取不得被 strong_type 抬档。
    if meta.get("hybrid_regex_demoted"):
        return TIER_NORMAL

    # 优先采信总结 LLM 顺路给出的语义档位，并叠加确定性护栏：
    #   * 未通过证据门禁或已降级的候选摘要一律封死在 normal；
    #   * 群聊摘要最高封顶 important（绝不自动 imprint/pinned）；
    #   * 自动 imprint 必须 summary_quality == "normal" 且 confidence >= 0.7。
    llm_tier = normalize_llm_tier(meta.get("llm_memory_tier"))
    if llm_tier:
        effective_quality = str(summary_quality or meta.get("summary_quality") or "").strip().lower()
        evidence_ok = (
            meta.get("evidence_gate_passed") is not False
            and not bool(meta.get("degraded_summary"))
            and (not effective_quality or effective_quality == "normal")
        )
        if not evidence_ok:
            return TIER_NORMAL
        conf_ok = True
        if confidence is not None:
            try:
                conf_ok = float(confidence) >= 0.7
            except (TypeError, ValueError):
                conf_ok = False
        if scope_key == "group" and llm_tier == TIER_IMPRINT:
            llm_tier = TIER_IMPORTANT
        if llm_tier == TIER_IMPRINT and not conf_ok:
            llm_tier = TIER_IMPORTANT
        return llm_tier

    text = compact(content)
    if not text:
        return TIER_NORMAL

    strong_type = memory_type_key in STRONG_MEMORY_TYPES
    intimate = marker_hits(text, INTIMATE_MARKERS)
    commitment = marker_hits(text, COMMITMENT_MARKERS)
    milestone = marker_hits(text, MILESTONE_MARKERS)
    conflict = marker_hits(text, CONFLICT_MARKERS)

    # 一个词不算数：真实库里「床」「抱我」一天能出现几十次，单命中就钉住会把
    # 八成摘要变成永不松动的石头（实测 imprint 曾冲到 1269 条、占 18%）。
    inferred_tier = TIER_NORMAL
    if intimate >= 2:
        inferred_tier = TIER_IMPRINT
    # S9：亲密单命中 + strong_type 不再直接钉刻骨，要求两个独立信号。
    elif intimate >= 1 and (commitment >= 1 or milestone >= 1):
        inferred_tier = TIER_IMPRINT
    elif strong_type and intimate >= 1 and conflict >= 1:
        inferred_tier = TIER_IMPRINT
    elif commitment >= 3:
        inferred_tier = TIER_IMPRINT
    elif milestone and commitment >= 2:
        inferred_tier = TIER_IMPRINT
    elif milestone and strong_type:
        inferred_tier = TIER_IMPRINT
    elif conflict >= 2 and strong_type:
        inferred_tier = TIER_IMPRINT
    elif strong_type:
        inferred_tier = TIER_IMPORTANT
    elif commitment >= 2:
        inferred_tier = TIER_IMPORTANT
    elif milestone >= 2:
        inferred_tier = TIER_IMPORTANT
    elif milestone and conflict:
        inferred_tier = TIER_IMPORTANT

    if scope_key == "group" and memory_type_key == "conversation_summary" and inferred_tier == TIER_IMPRINT:
        return TIER_IMPORTANT
    return inferred_tier


def durability_for_tier(tier: str) -> str:
    return DURABILITY_BY_TIER.get(str(tier or "").strip().lower(), "normal")


def tier_of(entry: Any) -> str:
    """从一行记忆里读出档位（metadata.memory_tier 或 durability 反推）。"""
    if not isinstance(entry, Mapping):
        return TIER_NORMAL
    metadata = entry.get("metadata")
    if isinstance(metadata, str):
        try:
            metadata = json.loads(metadata)
        except Exception:  # noqa: BLE001
            metadata = None
    if isinstance(metadata, Mapping):
        recorded = str(metadata.get("memory_tier") or "").strip().lower()
        if recorded in TIER_CHOICES:
            return recorded
    return TIER_BY_DURABILITY.get(str(entry.get("durability") or "").strip().lower(), TIER_NORMAL)


def tier_rank(tier: str) -> int:
    order = {TIER_NORMAL: 1, TIER_IMPORTANT: 2, TIER_IMPRINT: 3}
    return order.get(str(tier or "").strip().lower(), 1)


def is_protected_from_retention(*, durability: Any = "", tags: Iterable[Any] | None = None,
                                metadata: Any = None) -> bool:
    """这条记忆能不能被清理掉（归档/过期）。"""
    if str(durability or "").strip().lower() in {"pinned", "durable"}:
        return True
    tag_set = {str(tag).strip().casefold() for tag in (tags or []) if str(tag).strip()}
    if tag_set & PROTECTED_TAGS:
        return True
    if isinstance(metadata, Mapping):
        tier = str(metadata.get("memory_tier") or "").strip().lower()
        if tier in {TIER_IMPRINT, TIER_IMPORTANT}:
            return True
        if metadata.get("keep_forever"):
            return True
    return False


def apply_tier_to_entry(entry: Any) -> str:
    """在写入漏斗里给条目定档：只升不降，并把档位记进 metadata。

    返回最终档位；entry 是 dict 时就地更新 metadata（不改其他字段）。
    """
    if not isinstance(entry, dict):
        return TIER_NORMAL
    metadata = entry.get("metadata")
    if not isinstance(metadata, dict):
        metadata = {}
        entry["metadata"] = metadata
    recorded = str(metadata.get("memory_tier") or "").strip().lower()
    computed = classify_tier(
        entry.get("content") or entry.get("text") or "",
        memory_type=str(entry.get("kind") or entry.get("memory_type") or ""),
        durability=str(entry.get("durability") or "normal"),
        tags=entry.get("tags"),
        metadata=metadata,
        scope=str(entry.get("scope") or ""),
    )
    # 只升不降：人工/已记的更高档不被自动判定拉下来。
    final = recorded if tier_rank(recorded) >= tier_rank(computed) else computed
    metadata["memory_tier"] = final
    entry["durability"] = durability_for_tier(final)
    return final


# ---------------------------------------------------------------------------
# 摘要链：日总结/阶段总结 → 源记忆 id 的链式记录（kv 存储）。
# ---------------------------------------------------------------------------

SUMMARY_CHAIN_KEY = "mem_summary_chain"
SUMMARY_CHAIN_CAP = 200  # 链上最多留多少条（FIFO 挤掉最老的）


def _to_epoch(value: Any) -> Optional[float]:
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        ts = float(value)
        return ts if ts > 0 else None
    text = str(value).strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


class SummaryChain:
    """摘要链登记簿（kv 存储，注入回调）。

    每条摘要记录 {id, text, parents, kind, created_at, occurred_at}；
    parents 是这条摘要吸收的记忆 id——「摘要链」就是顺着 parents 能回查到
    原始记忆。interval_elapsed 判「到点没有」（summarizer 的口径）。
    """

    def __init__(self, kv_get=None, kv_set=None, key: str = SUMMARY_CHAIN_KEY):
        self._kv_get = kv_get
        self._kv_set = kv_set
        self._key = key
        self._memory: List[dict] = []

    def _read(self) -> List[dict]:
        if self._kv_get is not None:
            try:
                got = self._kv_get(self._key, [])
            except Exception:  # noqa: BLE001
                got = []
            return got if isinstance(got, list) else list(self._memory)
        return list(self._memory)

    def _write(self, rows: List[dict]) -> None:
        rows = rows[-SUMMARY_CHAIN_CAP:]
        if self._kv_set is not None:
            try:
                self._kv_set(self._key, rows)
            except Exception:  # noqa: BLE001
                pass
            return
        self._memory = rows

    @staticmethod
    def interval_elapsed(first_occurred_at: Any, minutes: float,
                         now: Optional[float] = None) -> bool:
        """首条摘要发生在 minutes 分钟之前了吗（summarizer.interval_elapsed）。"""
        first = _to_epoch(first_occurred_at)
        if first is None:
            return False
        current = float(now) if now is not None else time.time()
        return (current - first) >= float(minutes) * 60.0

    def append(self, summary_text: str, parent_ids: Iterable[Any], *,
               kind: str = "daily_digest", occurred_at: Any = None,
               summary_id: str = "") -> dict:
        """落一条摘要，记下它吸收了哪些记忆 id。"""
        text = compact(summary_text, 2000)
        if not text:
            return {}
        parents = [str(pid) for pid in (parent_ids or []) if str(pid).strip()]
        record = {
            "id": str(summary_id or "sum_%d" % (int(time.time() * 1000) % 10**9)),
            "text": text,
            "parents": parents,
            "kind": str(kind or "daily_digest"),
            "created_at": time.time(),
            "occurred_at": _to_epoch(occurred_at) or time.time(),
        }
        rows = self._read()
        rows.append(record)
        self._write(rows)
        return record

    def chain_for(self, memory_id: Any) -> List[dict]:
        """吸收过这条记忆 id 的所有摘要（按时间升序）——摘要链回查。"""
        target = str(memory_id or "").strip()
        if not target:
            return []
        out = []
        for row in self._read():
            if isinstance(row, dict) and target in [str(p) for p in (row.get("parents") or [])]:
                out.append(row)
        out.sort(key=lambda r: float(r.get("created_at") or 0))
        return out

    def recent(self, limit: int = 10) -> List[dict]:
        rows = [row for row in self._read() if isinstance(row, dict)]
        rows.sort(key=lambda r: float(r.get("created_at") or 0), reverse=True)
        return rows[:max(1, int(limit or 10))]


__all__ = [
    "TIER_IMPRINT",
    "TIER_IMPORTANT",
    "TIER_NORMAL",
    "TIER_CHOICES",
    "DURABILITY_BY_TIER",
    "TIER_BY_DURABILITY",
    "PROTECTED_TAGS",
    "STRONG_MEMORY_TYPES",
    "SUMMARY_CHAIN_KEY",
    "compact",
    "marker_hits",
    "normalize_llm_tier",
    "classify_tier",
    "durability_for_tier",
    "tier_of",
    "tier_rank",
    "is_protected_from_retention",
    "apply_tier_to_entry",
    "SummaryChain",
]