# -*- coding: utf-8 -*-
"""Output Sanitizer 第 0 层：provider 原生 reasoning 字段隔离。

这些字段不是正文，任何情况下都不拼进聊天、不写进历史：

- ``reasoning_content`` / ``reasoning`` / ``thinking`` / ``redacted_thinking``

只做隔离，不做语义判断。
"""

from __future__ import annotations

_REASONING_ATTRS = ("reasoning_content", "reasoning", "thinking", "redacted_thinking")
_CONTEXT_KEYS = ("reasoning_content", "reasoning", "reasoning_signature", "thinking")


def clear_reasoning_fields(resp):
    """清空 provider 返回对象上的 reasoning 字段，返回被清掉的字段名。"""
    cleared = []
    if resp is None:
        return cleared
    for attr in _REASONING_ATTRS:
        try:
            value = getattr(resp, attr, None)
        except Exception:
            continue
        if isinstance(value, str) and value.strip():
            cleared.append(attr)
        try:
            setattr(resp, attr, "" if attr == "thinking" else None)
        except Exception:
            pass
    return cleared


def strip_reasoning_from_contexts(contexts):
    """从送模型的 contexts 里删掉 reasoning 字段；返回删掉的条数。"""
    hits = 0
    if not isinstance(contexts, list):
        return hits
    for msg in contexts:
        if not isinstance(msg, dict):
            continue
        for key in _CONTEXT_KEYS:
            if key in msg:
                msg.pop(key, None)
                hits += 1
        content = msg.get("content")
        if isinstance(content, list):
            for part in content:
                if not isinstance(part, dict):
                    continue
                for key in _CONTEXT_KEYS:
                    if key in part:
                        part.pop(key, None)
                        hits += 1
    return hits


__all__ = ["clear_reasoning_fields", "strip_reasoning_from_contexts"]
