# -*- coding: utf-8 -*-
"""Output Sanitizer 第 7 层：系统提示 / 元话语泄漏。

分成两档，绝不把「AI」两个字单独当罪证：

- hard：明确说出系统提示、把自己当成通用模型（``根据系统提示，我必须…``、
  ``You are an AI assistant``）→ 不可确定恢复，整条静默。
- soft：轻微模型腔（``作为一个AI，我无法…``）→ 只记日志，照常发送。
  这一档不拦，是因为用户可能正好在问「AI 女友和真人有什么区别」，
  一拦就会把她变哑。

另外：``<system>`` / ``<system_prompt>`` / ``<instructions>`` 这类块
出现即 hard（内容整块删掉，整条不发）。
"""

from __future__ import annotations

import re

from .hidden_blocks import strip_blocks

#: 系统提示块；出现即不可恢复。
SYSTEM_TAGS = frozenset({
    "system",
    "system_prompt",
    "system_message",
    "developer",
    "instructions",
})

#: 明确系统提示泄漏：必须带「系统/平台/开发者」这类结构词，或英文 prompt。
_HARD_RES = (
    re.compile(
        r"(?:根据|按照|依据)[^\n]{0,6}"
        r"(?:system\s*prompt|系统提示词?|系统指令|系统设定|平台指令|开发者指令)"
        r"[^\n]{0,40}(?:我|必须|要求|不能|不许|应当|需要)",
        re.I,
    ),
    re.compile(
        r"(?:我的|你的|本模型|本助手|这个模型)\s*(?:的)?\s*"
        r"(?:system\s*prompt|系统提示词|系统提示|系统指令|系统设定)",
        re.I,
    ),
    re.compile(r"我的系统指令|我的系统设定|我被设定为", re.I),
    re.compile(
        r"\byou\s+are\s+(?:chatgpt|claude|an?\s+(?:helpful\s+)?"
        r"(?:ai|assistant|language\s+model))",
        re.I,
    ),
    re.compile(r"\bas\s+an?\s+(?:ai|language\s+model)\b", re.I),
    re.compile(r"\bi\s+(?:am|'m)\s+(?:an?\s+)?(?:ai|language\s+model)\b", re.I),
)

#: 轻微模型腔：只记录，不拦。
_SOFT_RE = re.compile(
    r"(?:作为|身为)(?:一个|一名)?\s*(?:AI|人工智能|语言模型|AI助手|智能助手)"
    r"|我是一个?(?:AI|人工智能|语言模型)"
    r"|我只是一个?(?:AI|语言模型|助手)"
    r"|我无法(?:访问|看到|知道)你的(?:系统|提示|设置)",
    re.I,
)


def strip_system_blocks(text):
    """删除系统提示块；返回 ``(text, removed)``。"""
    out, info = strip_blocks(text, SYSTEM_TAGS)
    return out, bool(info.get("blocks") or info.get("unclosed"))


def detect_meta_leak(text):
    """返回 ``("hard"|"soft"|"", reason)``。"""
    s = str(text or "")
    if not s.strip():
        return "", ""
    for rx in _HARD_RES:
        if rx.search(s):
            return "hard", "SYSTEM_PROMPT_LEAK"
    if _SOFT_RE.search(s):
        return "soft", "META_LEAK_SOFT"
    return "", ""


__all__ = ["SYSTEM_TAGS", "strip_system_blocks", "detect_meta_leak"]
