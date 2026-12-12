# -*- coding: utf-8 -*-
"""Amo 的 LLM Output Sanitizer（确定性清洗，0 LLM 调用、0 token）。

两道闸门，职责分开：

    LLM ──► llm_guard（错误旁路：400/402/403/429/timeout/closed…）
              │ SUCCESS
              ▼
          output_sanitizer（本包：隐藏块/结构标签/角色前缀/工具泄漏/系统泄漏）
              │ send / send_cleaned / silent
              ▼
            Final Send Guard ──► QQ

不要在这里做：
- LLM 调用失败处理（amo_core.llm_guard 负责，错误文本不进入本包）
- 回复决策（该不该回、要不要插话）
- 二次调模型「润色」
- 语义关键词表（除了系统提示泄漏的明确结构句）

向外保留的接口：
- ``sanitize(text, group=True) -> SanitizeResult``
- ``sanitize_reply(text, group=True) -> (text, info)``（旧接口，兼容）
- ``clear_reasoning_fields`` / ``strip_reasoning_from_contexts``
- ``strip_reasoning_tags`` / ``looks_like_meta_reasoning``
"""

from __future__ import annotations

import logging

from .abnormal import MAX_OUTPUT_CHARS, looks_like_meta_reasoning
from .hidden_blocks import strip_hidden_blocks, strip_reasoning_tags
from .reasoning import clear_reasoning_fields, strip_reasoning_from_contexts
from .sanitizer import (
    ACTION_SEND,
    ACTION_SEND_CLEANED,
    ACTION_SILENT,
    SanitizeResult,
    sanitize,
    sanitize_reply,
)
from .tool_leak import is_tool_json_output

logger = logging.getLogger("astrbot")


def log_result(result, *, stage="output", provider=""):
    """记录清洗结果。只记原因/长度，不把被删的污染内容打进日志。"""
    if result is None:
        return
    if result.action == ACTION_SILENT:
        logger.warning(
            "[OUTPUT_SANITIZER] stage=%s provider=%s action=SILENT severity=%d "
            "reasons=%s len=%d",
            stage,
            provider or "-",
            result.severity,
            ",".join(result.reasons) or "-",
            result.raw_len,
        )
        return
    if result.changed or result.reasons:
        logger.info(
            "[OUTPUT_SANITIZER] stage=%s provider=%s action=%s severity=%d "
            "changed=%s reasons=%s len=%d->%d",
            stage,
            provider or "-",
            result.action,
            result.severity,
            str(bool(result.changed)).lower(),
            ",".join(result.reasons) or "-",
            result.raw_len,
            len(result.text),
        )


__all__ = [
    "ACTION_SEND",
    "ACTION_SEND_CLEANED",
    "ACTION_SILENT",
    "MAX_OUTPUT_CHARS",
    "SanitizeResult",
    "sanitize",
    "sanitize_reply",
    "log_result",
    "clear_reasoning_fields",
    "strip_reasoning_from_contexts",
    "strip_reasoning_tags",
    "strip_hidden_blocks",
    "looks_like_meta_reasoning",
    "is_tool_json_output",
]
