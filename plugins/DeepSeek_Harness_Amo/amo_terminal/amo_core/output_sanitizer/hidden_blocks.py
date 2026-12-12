# -*- coding: utf-8 -*-
"""Output Sanitizer 第 2 / 3 层：整块删除的标签。

不用巨型正则，用一个小状态机：

    正常 → 遇到 open → depth = 1
         → 再遇到 open → depth += 1（支持嵌套）
         → 遇到 close  → depth -= 1
         → depth == 0  → 恢复输出

规则：

- 隐藏块（analysis / thinking / ...）整块连同内容删除；
- 支持嵌套、支持不同隐藏标签互相嵌套；
- 未闭合：从 open 开始到结尾全部丢弃（模型把内部推理写出来了）；
- 孤立的 close：只删标签，不删后面的正文；
- 自闭合 ``<analysis/>``：只删标签。

工具块（tool_call / function / ...）复用同一个状态机，见 tool_leak.py。
"""

from __future__ import annotations

import re

#: 隐藏推理块：整个内容都不能给用户看。
HIDDEN_TAGS = frozenset({
    "analysis",
    "thinking",
    "think",
    "thought",
    "reasoning",
    "reflection",
    "chain_of_thought",
    "cot",
    "scratchpad",
    "internal",
    "internal_monologue",
    "hidden",
    "private",
    "inner",
    "deliberation",
    "redacted_thinking",
})

#: 标签扫描器：``<name ...>`` / ``</name>``。名字必须以字母开头，
#: 所以 ``<3`` 不会是标签（它必须原样保留）。
TAG_RE = re.compile(r"<\s*(/?)\s*([A-Za-z_][A-Za-z0-9_.:-]*)([^<>]*)>")


def _tag_name(match):
    return match.group(2).lower().replace("-", "_")


def _is_self_closing(match):
    return match.group(3).rstrip().endswith("/")


def strip_blocks(text, names):
    """删除 ``names`` 里的标签块（连同内容），返回 ``(text, info)``。

    ``info = {"blocks": int, "unclosed": bool}``：
    ``blocks`` 是识别到的块数（含未闭合），``unclosed`` 表示结尾仍在块里。
    """
    s = str(text or "")
    names = set(names)
    out = []
    last = 0
    depth = 0
    blocks = 0

    for m in TAG_RE.finditer(s):
        closing = bool(m.group(1))
        hit = _tag_name(m) in names

        if depth:
            if not hit:
                continue
            if closing:
                depth -= 1
            elif not _is_self_closing(m):
                depth += 1
            if depth == 0:
                last = m.end()
            continue

        if not hit:
            continue

        if closing:
            # 孤立的 close：删标签，保留后面的正文
            out.append(s[last:m.start()])
            last = m.end()
            continue

        out.append(s[last:m.start()])
        if _is_self_closing(m):
            last = m.end()
            blocks += 1
            continue

        depth = 1
        blocks += 1

    unclosed = depth > 0
    if not unclosed:
        out.append(s[last:])
    return "".join(out), {"blocks": blocks, "unclosed": unclosed}


def strip_hidden_blocks(text):
    """删除隐藏推理块；返回 ``(text, info)``。"""
    return strip_blocks(text, HIDDEN_TAGS)


def strip_reasoning_tags(text):
    """向后兼容：只删思维链标签，返回 ``(text, hits)``。"""
    out, info = strip_hidden_blocks(text)
    hits = []
    if info.get("blocks"):
        hits.append("思维标签")
    if info.get("unclosed"):
        hits.append("未闭合思维标签")
    return out, hits


__all__ = [
    "HIDDEN_TAGS",
    "TAG_RE",
    "strip_blocks",
    "strip_hidden_blocks",
    "strip_reasoning_tags",
]
