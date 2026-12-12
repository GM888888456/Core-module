# -*- coding: utf-8 -*-
"""冲突检测：什么算「矛盾」，以及冲突留档。

P3 只做**保守**判定，宁可漏判也不误判——误判会把两条都对的知识都标成 conflicted，
之后检索会被自己拦掉：

1. 相似度 ≥ 0.70 且**数字/版本号不同** → 版本冲突（``AstrBot 4.8`` vs ``4.9``）；
2. 相似度 ≥ 0.80 且**肯定/否定相反** → 取值冲突（``支持 WAL`` vs ``不支持 WAL``）。

处理方式（对应需求：不允许直接覆盖）：

- 新条目照常写入，但状态置 ``conflicted``；
- 写一条 ``knowledge_conflicts``（双方 id、类型、来源、相似度都在 detail 里）；
- 两条知识之间补一条 ``contradicts`` 关联；
- 旧条目**一个字都不改**，由后续（人工/面板/P6 复核）裁决。
"""

from __future__ import annotations

import re

from .deduplicator import similarity
from .enums import KnowledgeConflictType

__all__ = ["NEGATIONS", "detect", "describe", "negated", "numbers"]

NEGATIONS = ("不", "没", "无", "非", "未", "别", "并不", "不是", "不能")
_NUM_RE = re.compile(r"\d+(?:\.\d+)*")


def numbers(text: str) -> set:
    """提取数字/版本号（3.12.7 会作为一个整体）。"""
    return set(_NUM_RE.findall(str(text or "")))


def negated(text: str) -> bool:
    body = str(text or "")
    return sum(body.count(word) for word in NEGATIONS) > 0


def describe(kind, existing: dict, text: str, score: float) -> str:
    old = str(existing.get("content") or "")
    parts = [
        "类型：%s" % kind,
        "相似度：%.2f" % score,
        "旧：%s" % old[:120],
        "新：%s" % str(text or "")[:120],
    ]
    old_numbers, new_numbers = numbers(old), numbers(text)
    if old_numbers != new_numbers:
        parts.append("数字：%s → %s" % ("/".join(sorted(old_numbers)) or "-",
                                        "/".join(sorted(new_numbers)) or "-"))
    if negated(old) != negated(text):
        parts.append("否定：%s → %s" % ("是" if negated(old) else "否",
                                        "是" if negated(text) else "否"))
    return "；".join(parts)


def detect(text: str, candidates) -> dict:
    """返回 ``{"kind","other","score","detail"}``；没有冲突返回空 dict。"""
    best = {}
    for row in candidates or ():
        score = similarity(row.get("content", ""), text)
        if score < 0.70:
            continue
        old_numbers, new_numbers = numbers(row.get("content")), numbers(text)
        kind = ""
        if old_numbers and new_numbers and old_numbers != new_numbers:
            kind = KnowledgeConflictType.VALUE_CONFLICT.value
        elif score >= 0.80 and negated(row.get("content")) != negated(text):
            kind = KnowledgeConflictType.VALUE_CONFLICT.value
        if not kind:
            continue
        if score > best.get("score", 0.0):
            best = {
                "kind": kind,
                "other": row,
                "score": score,
                "detail": describe(kind, row, text, score),
            }
    return best
