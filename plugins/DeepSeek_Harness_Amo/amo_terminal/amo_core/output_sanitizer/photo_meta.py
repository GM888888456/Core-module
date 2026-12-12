# -*- coding: utf-8 -*-
"""拍照元话术剥离（2026-12-06 用户口径：发照片就发照片）。

「给你拍的／拍好了／给你发」这类元话术是 LLM 发完图后自己加的解说腔，
用户明确不要。规则只摘元话术子句本身，正文其余保留；接在 sanitize()
主流程里（reply 接线不动，anti-hallucination/slang 的 wiring 不冲）。
"""

from __future__ import annotations

import re

#: 元话术子句模式：整子句匹配＋前瞻锚（后面必须接标点或句末），
#: 避免误伤正文里普通的「拍」字（「给你拍的书签」「拍好了告诉我」不摘）
PHOTO_META_PATTERNS = (
    r"给你拍的(?:照片|自拍|照)?(?=[，,。！？!~～\s]|$)",
    r"给你拍了(?:一张|张)?(?:照片|自拍|照)?(?=[，,。！？!~～\s]|$)",
    r"拍好了(?:哦|呀|～|~)?(?=[，,。！？!~～\s]|$)",
    r"给你发(?:过去|来)了(?:哦|呀|～|~)?(?=[，,。！？!~～\s]|$)",
    r"我(?:来)?给你(?:拍|发)(?:一张|张)?(?:照片|自拍|照)(?=[，,。！？!~～\s]|$)",
)
_PHOTO_META_RE = re.compile("|".join("(?:%s)" % p for p in PHOTO_META_PATTERNS))


def strip_photo_meta(text: str):
    """摘掉拍照元话术；返回 ``(新文本, 命中数)``。"""
    s = str(text or "")
    if not s:
        return s, 0
    s2, n = _PHOTO_META_RE.subn("", s)
    if not n:
        return s, 0
    # 摘除后残留的重复标点/首尾标点顺一下
    s2 = re.sub(r"[，,]{2,}", "，", s2)
    s2 = re.sub(r"^[，,。！？!~～\s]+", "", s2)
    s2 = re.sub(r"[，,。！？!~～\s]+$", "", s2)
    return s2, n