# -*- coding: utf-8 -*-
"""Amo Core · 自我认知（2026-12-07）。

知道自己是谁、有自己的特征：她对自己有一套**持续累积的自我描述**
（性格/习惯/偏好/立场），不是每轮从 prompt 现编。

边界约定（对齐蓝图「不建第二套数值仓库」原则）：
- 数值型人格维度（traits/mood/judgments）的唯一真源是 ``PsycheState``
  （dynamic-personality/psyche），本模块**不存任何数值**；
- 这里只存「自我描述的文本层」：条目 = 话题 + 断言 + 类型 + 可信度 + 来源。
- 与 PsycheState 的衔接由 ``shared.SharedCore`` 负责（同一状态对象、事件互通）。

纯逻辑：不读库、不联网、不调模型；单测直接打。
"""
from __future__ import annotations

import time

MAX_SELF_ENTRIES = 80

#: 条目类型：性格特质 / 偏好 / 习惯 / 观点 / 背景事实
KINDS = ("TRAIT", "PREFERENCE", "HABIT", "OPINION", "BACKGROUND")

#: 来源：自我观察 / 他人口述 / 推断（推断的可信度必须更低，对齐 epistemic 原则）
SOURCES = ("SELF_OBSERVED", "USER_TOLD", "INFERRED")

DEFAULT_CONFIDENCE = {"SELF_OBSERVED": 0.8, "USER_TOLD": 0.6, "INFERRED": 0.4}


def _clamp(x, lo=0.0, hi=1.0):
    try:
        v = float(x)
    except (TypeError, ValueError):
        v = 0.0
    return lo if v < lo else (hi if v > hi else v)


class SelfKnowledge:
    """自我认知条目库（文本层）：她知道她是谁、她是什么样的一个人。"""

    def __init__(self, *, clock=None):
        self.clock = clock or time.time
        self.entries = []  # [{topic, claim, kind, confidence, source, evidence, at}]

    # --- 写入 ------------------------------------------------------------------

    def note(self, topic: str, claim: str, *, kind: str = "TRAIT",
             confidence: float | None = None, source: str = "SELF_OBSERVED",
             evidence: str = "", now: float | None = None) -> dict:
        """记一条自我认知。同话题旧条目被新版取代（自我描述每个话题当前值唯一）。"""
        topic = str(topic or "").strip()
        claim = str(claim or "").strip()
        if not topic or not claim:
            return {"ok": False, "reason": "topic/claim 不能为空"}
        kind = str(kind or "TRAIT").upper()
        if kind not in KINDS:
            kind = "TRAIT"
        source = str(source or "SELF_OBSERVED").upper()
        if source not in SOURCES:
            source = "SELF_OBSERVED"
        if confidence is None:
            confidence = DEFAULT_CONFIDENCE.get(source, 0.6)
        item = {
            "topic": topic,
            "claim": claim,
            "kind": kind,
            "confidence": _clamp(confidence),
            "source": source,
            "evidence": str(evidence or "")[:300],
            "at": float(now if now is not None else self.clock()),
        }
        self.entries = [e for e in self.entries if e.get("topic") != topic]
        self.entries.append(item)
        if len(self.entries) > MAX_SELF_ENTRIES:
            del self.entries[: len(self.entries) - MAX_SELF_ENTRIES]
        return {"ok": True, "entry": dict(item)}

    # --- 读 ------------------------------------------------------------------

    def about(self, topic: str) -> dict | None:
        topic = str(topic or "").strip()
        for e in reversed(self.entries):
            if e.get("topic") == topic:
                return dict(e)
        return None

    def knows(self, topic: str) -> bool:
        return self.about(topic) is not None

    def topics(self) -> list:
        return [e.get("topic", "") for e in self.entries]

    def by_kind(self, kind: str) -> list:
        kind = str(kind or "").upper()
        return [dict(e) for e in self.entries if e.get("kind") == kind]

    # --- 投影（状态 → 文本，单向；prompt 只是投影不是来源） -------------------------

    def describe_self(self, facts: dict | None = None) -> str:
        """「她是谁 + 她自己的特征」的紧凑自我描述（供 prompt/日志）。"""
        facts = facts or {}
        bits = []
        name = str(facts.get("name") or "").strip()
        if name:
            who = name
            role = str(facts.get("role") or "").strip()
            home = str(facts.get("hometown") or "").strip()
            sp = facts.get("spouse") or {}
            if isinstance(sp, dict) and sp.get("name"):
                rel = str(sp.get("relation") or "").strip()
                who += "，%s" % rel if rel else "，%s的妻子" % sp["name"]
            if role:
                bits.append("%s，%s" % (who, role))
            elif home:
                bits.append("%s，%s人" % (who, home))
            else:
                bits.append(who)
        traits = "；".join(e["claim"] for e in self.by_kind("TRAIT")[:4])
        prefs = "；".join(e["claim"] for e in self.by_kind("PREFERENCE")[:3])
        if traits:
            bits.append("自己的特征：%s" % traits)
        if prefs:
            bits.append("偏好：%s" % prefs)
        return "；".join(bits)

    def self_statement(self, facts: dict | None = None) -> str:
        """自我认知的 prompt 投影行（第一人称；空库时返回空串不硬塞）。"""
        body = self.describe_self(facts)
        if not body:
            return ""
        return "【自我认知】你知道自己是谁，也有自己的特征：%s。" % body

    # --- 快照 ------------------------------------------------------------------

    def snapshot(self) -> list:
        return [dict(e) for e in self.entries]

    def restore(self, entries) -> int:
        if not isinstance(entries, list):
            return 0
        self.entries = [dict(e) for e in entries if isinstance(e, dict)][-MAX_SELF_ENTRIES:]
        return len(self.entries)


__all__ = [
    "MAX_SELF_ENTRIES", "KINDS", "SOURCES", "DEFAULT_CONFIDENCE", "SelfKnowledge",
]