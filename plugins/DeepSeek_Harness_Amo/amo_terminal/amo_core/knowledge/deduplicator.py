# -*- coding: utf-8 -*-
"""去重：内容哈希之外的第二、三层（相似 / 补充）。

分工：

- **第一层（完全重复）** 在 ``service.add`` 里：``content_hash + scope`` 命中就只挂来源；
- **第二层（表达不同、意思相同）** 在这里：字符二元组 Jaccard 相似度；
- **第三层（主题相同、信息不同）** 交给 conflict_resolver 判「是不是矛盾」。

P3 的阈值是保守值，理由写在各常量旁：

- ``SUPPLEMENT``＝0.92：到这个相似度基本就是同一句话换了说法，不再新增条目，
  只挂来源（否则同一条知识在群里被复述几次就堆几条）；
- ``SIMILAR``＝0.72：同主题但信息量不同 → 新增条目 + ``similar_to`` 关联；
- 0.72 以下当作新知识。

用字符二元组而不是分词：中文没有空格、也不引第三方分词库；它对数字/版本号敏感，
而这些恰好是冲突判定最需要的信号。
"""

from __future__ import annotations

import re

__all__ = ["SUPPLEMENT_THRESHOLD", "SIMILAR_THRESHOLD", "bigrams", "decide", "similarity"]

SUPPLEMENT_THRESHOLD = 0.92
SIMILAR_THRESHOLD = 0.72

_SPACE = re.compile(r"\s+")


def bigrams(text: str) -> set:
    body = _SPACE.sub("", str(text or "").lower())
    if len(body) < 2:
        return {body} if body else set()
    return {body[index:index + 2] for index in range(len(body) - 1)}


def similarity(left: str, right: str) -> float:
    a, b = bigrams(left), bigrams(right)
    if not a or not b:
        return 0.0
    union = len(a | b)
    return round(len(a & b) / float(union), 4) if union else 0.0


def decide(candidates, text: str) -> dict:
    """在候选里挑最像的一条，给出处理方式。

    返回 ``{"verdict": "supplement"|"similar"|"new", "match": row, "score": float}``。
    完全重复（哈希相同）由 service 处理，这里不重复判。
    """
    best = None
    best_score = 0.0
    for row in candidates or ():
        score = similarity(row.get("content", ""), text)
        if score > best_score:
            best, best_score = row, score
    if best is None or best_score < SIMILAR_THRESHOLD:
        return {"verdict": "new", "match": {}, "score": best_score}
    if best_score >= SUPPLEMENT_THRESHOLD:
        return {"verdict": "supplement", "match": best, "score": best_score}
    return {"verdict": "similar", "match": best, "score": best_score}
