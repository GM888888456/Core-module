# -*- coding: utf-8 -*-
"""Output Sanitizer 第 4 层：工具调用泄漏。

两种形态，分开处理：

1. 标签块：
   ``<tool_call>{...}</tool_call>`` / ``<function=send_message>`` … 整块删除。

2. 裸 JSON：
   只有当**整条消息就是一个工具调用结构**时才判 ABNORMAL_TOOL_OUTPUT；
   正常聊天里引用一段 JSON（「我刚刚看到这个 JSON：{...}」）不动。

判不准一律放行。
"""

from __future__ import annotations

import json
import re

from .hidden_blocks import strip_blocks

#: 工具/函数调用标签；整块删除。
TOOL_TAGS = frozenset({
    "tool_call",
    "tool_calls",
    "function_call",
    "tool_use",
    "tool_result",
    "tool_response",
    "function_result",
    "tool",
    "function",
    "invoke",
    "execute",
})

#: 整条消息像工具结构的 JSON 键。
_STRUCT_KEYS = {
    "tool_calls",
    "tool_call",
    "function_call",
    "tool_use",
    "tool_uses",
}
_NAME_KEYS = {"name", "tool_name", "function_name"}
_ARG_KEYS = {"arguments", "parameters", "args", "input"}

_FENCE_RE = re.compile(r"^\s*```[A-Za-z0-9_-]*\s*\n(.*)\n```\s*$", re.S)


def strip_tool_blocks(text):
    """删除工具调用标签块；返回 ``(text, info)``。"""
    return strip_blocks(text, TOOL_TAGS)


def _unwrap_fence(text):
    s = str(text or "").strip()
    m = _FENCE_RE.match(s)
    if m:
        return m.group(1).strip()
    return s


def _is_tool_payload(data):
    """结构判定，不看关键词。"""
    if isinstance(data, list):
        return bool(data) and all(_is_tool_payload(item) for item in data)
    if not isinstance(data, dict):
        return False

    lowered = {str(k).lower(): v for k, v in data.items()}
    keys = set(lowered)

    if keys & _STRUCT_KEYS:
        return True

    if "name" in keys and keys & _ARG_KEYS:
        return True

    fn = lowered.get("function")
    if isinstance(fn, str) and keys & _ARG_KEYS:
        return True
    if isinstance(fn, dict):
        inner = {str(k).lower() for k in fn.keys()}
        if inner & _NAME_KEYS and inner & (_ARG_KEYS | {"name"}):
            return True
    return False


def is_tool_json_output(text):
    """整条消息是否就是一个工具调用 JSON（可带一层 ``` 围栏）。"""
    s = _unwrap_fence(text)
    if not s or s[0] not in "{[":
        return False
    try:
        data = json.loads(s)
    except Exception:
        return False
    return _is_tool_payload(data)


__all__ = ["TOOL_TAGS", "strip_tool_blocks", "is_tool_json_output"]
