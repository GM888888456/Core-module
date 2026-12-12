# -*- coding: utf-8 -*-
"""Output Sanitizer 第 5 层：安全结构标签。

这些标签**只删标签，保留内容**：

    <final>你好呀</final>  →  你好呀

覆盖：final / response / answer / reply / message / output / content。

``<assistant>`` 特殊：只有出现在结构位置（整条包一层、或单独占一行）时
才当污染；正常聊天里提到 assistant 这个词、或者讨论 XML，一律不动。

未知标签一律不删：``我刚刚看到一个 XML：<foo>bar</foo>`` 原样保留。
"""

from __future__ import annotations

import re

#: 只删标签、保留内容的标签名。
SAFE_TAGS = ("final", "response", "answer", "reply", "message", "output", "content")

_SAFE_RE = re.compile(
    r"<\s*/?\s*(?:%s)\b[^<>]*>" % "|".join(SAFE_TAGS),
    re.I,
)

#: 整条消息就是 <assistant>...</assistant>
_ASSISTANT_WHOLE_RE = re.compile(
    r"^\s*<\s*assistant\b[^<>]*>(.*)<\s*/\s*assistant\s*>\s*$",
    re.I | re.S,
)
#: <assistant> 单独出现在行首（可以后面直接跟正文）
_ASSISTANT_OPEN_LINE_RE = re.compile(
    r"^[ \t]*<\s*assistant\b[^<>]*>[ \t]*(?:\n)?",
    re.I | re.M,
)
#: 整条开头就是 <assistant>
_ASSISTANT_OPEN_START_RE = re.compile(r"^\s*<\s*assistant\b[^<>]*>", re.I)
#: </assistant> 单独占一行
_ASSISTANT_CLOSE_LINE_RE = re.compile(
    r"^[ \t]*<\s*/\s*assistant\s*>[ \t]*(?:\n)?",
    re.I | re.M,
)
#: 已经确认是结构标签后，任何位置的 </assistant> 都算残留
_ASSISTANT_CLOSE_ANY_RE = re.compile(r"<\s*/\s*assistant\s*>", re.I)


def _tidy(text):
    """删完标签后的收尾：去掉空出来的首尾行与多余空行。"""
    s = re.sub(r"^\s*\n", "", str(text or ""))
    s = re.sub(r"\n\s*$", "", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def strip_structural_tags(text):
    """删除安全结构标签；返回 ``(text, info)``。"""
    s = str(text or "")
    hits = []

    m = _ASSISTANT_WHOLE_RE.match(s)
    if m:
        s = m.group(1)
        hits.append("assistant")
    else:
        new = _ASSISTANT_OPEN_LINE_RE.sub("", s)
        if new != s:
            hits.append("assistant")
            s = new
        new = _ASSISTANT_CLOSE_LINE_RE.sub("", s)
        if new != s:
            hits.append("assistant")
            s = new
        m = _ASSISTANT_OPEN_START_RE.match(s)
        if m:
            s = s[m.end():]
            hits.append("assistant")

    if hits:
        # 已经确认 <assistant> 是结构标签，残留的 close 一起删掉
        s = _ASSISTANT_CLOSE_ANY_RE.sub("", s)

    new = _SAFE_RE.sub("", s)
    if new != s:
        hits.append("结构标签")
        s = new

    if hits:
        s = _tidy(s)
    return s, {"tags": hits}


__all__ = ["SAFE_TAGS", "strip_structural_tags"]
