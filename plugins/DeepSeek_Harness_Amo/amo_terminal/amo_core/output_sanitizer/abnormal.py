# -*- coding: utf-8 -*-
"""Output Sanitizer 第 8 层：异常输出检测。

- 极窄的成段推理兜底（沿用 2026-12-01 的口径）：
  只认「我需要/我应该/首先/其次/因此… + 分析/判断/决定/回复用户」这种
  明确前缀，并且同一行还要出现「用户/消息/回复/是否…」这类元对象。
  命中只删这一行，或者提取「最终回答：」后面的正文。
- 复读：**完全相同**的句子连续 ≥ 3 次才折叠，不是字符级。
  「哈哈哈哈哈哈」「好好好好」不会被动。
- 超长：只打标记，不截断（交给既有的分片机制）。
"""

from __future__ import annotations

import re

#: 超长阈值：Amo 正常回话远小于这个数；超过只记异常，不截断。
MAX_OUTPUT_CHARS = 1200

_META_PREFIX_RE = re.compile(
    r"^(?:让我|我来)(?:先)?(?:分析|判断|想想|看看|理一理)"
    r"|^(?:我需要|我应该|接下来我|首先|其次|然后|因此|所以我)"
    r".{0,80}"
    r"(?:分析|判断|考虑|决定|策略|回复用户|生成回复)",
    re.I | re.S,
)

#: 只有成段推理里同时出现这些元对象，才认为它是在讲「怎么处理这条消息」。
_META_OBJECT_RE = re.compile(
    r"用户|对方|消息|回复|策略|这句|这条|是否|该不该|要不要|怎么回|状态|意图"
)

#: 文末出现这些标记时，只保留标记后的正文。
_FINAL_RE = re.compile(
    r"^(?:最终回答|最终回复|最终决定|所以回复|回答|回复)\s*[:：]\s*(.+)$"
)

#: 句级切分：每块把句末标点和后面的换行一起带上，
#: 这样「嗯，我在呢。\n」连写三次能按同一个 key 比较。
_UNIT_RE = re.compile(
    r"[^。！？!?…\n]+[。！？!?…]*\n*"
    r"|[。！？!?…]+\n*"
    r"|\n+"
)


def looks_like_meta_reasoning(text):
    """整段是否含明确成段推理开头（极窄判定）。"""
    for line in str(text or "").split("\n"):
        body = line.strip()
        if _META_PREFIX_RE.search(body) and _META_OBJECT_RE.search(body):
            return True
    return False


def strip_meta_reasoning_lines(text):
    """删掉成段推理行；返回 ``(text, removed_lines, hit)``。"""
    kept = []
    removed = 0
    hit = False
    for line in str(text or "").split("\n"):
        s = line.strip()
        if not s:
            kept.append("")
            continue
        if _META_PREFIX_RE.search(s) and _META_OBJECT_RE.search(s):
            hit = True
            removed += 1
            continue
        kept.append(s)
    return "\n".join(kept), removed, hit


def extract_final_reply_line(text):
    """模型把答案写在「最终回答：」后面时，只保留那一行；返回 ``(text, hit)``。"""
    lines = str(text or "").split("\n")
    for idx in range(len(lines) - 1, -1, -1):
        m = _FINAL_RE.match(lines[idx].strip())
        if m and m.group(1).strip():
            return m.group(1).strip(), True
    return str(text or ""), False


def collapse_repeats(text):
    """把连续 ≥3 次完全相同的句子折叠成一句；返回 ``(text, collapsed)``。"""
    units = _UNIT_RE.findall(str(text or ""))
    out = []
    collapsed = 0
    i = 0
    n = len(units)
    while i < n:
        key = units[i].strip()
        j = i + 1
        while key and j < n and units[j].strip() == key:
            j += 1
        run = j - i
        if key and run >= 3:
            out.append(units[i])
            collapsed += run - 1
        else:
            out.extend(units[i:j])
        i = j
    return "".join(out), collapsed


__all__ = [
    "MAX_OUTPUT_CHARS",
    "looks_like_meta_reasoning",
    "strip_meta_reasoning_lines",
    "extract_final_reply_line",
    "collapse_repeats",
]
