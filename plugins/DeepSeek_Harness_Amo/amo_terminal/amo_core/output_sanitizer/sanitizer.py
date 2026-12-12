# -*- coding: utf-8 -*-
"""Output Sanitizer 主流水线。

LLM 成功返回的文本 → 可发送的人话。整个处理是确定性的：
不调模型、不花 token、不自动重试。

处理顺序（严格按这个顺序，别把层混在一起）：

    1  类型 / 空值检查
    2  Unicode / 控制字符标准化
    3  隐藏推理块整块删除（状态机，支持嵌套 / 未闭合）
    4  系统提示块 / 工具块整块删除
    5  安全结构标签：只删标签、保留内容
    6  角色前缀：只删行首结构前缀；检测角色对话泄漏
    7  系统 / 元话语泄漏：hard 静默，soft 只记日志
    8  异常：成段推理、复读、整条工具 JSON、超长
    9  空白归一
   10  空内容 → 静默

原则：能洗就洗（SEND_CLEANED），不能确定就静默（SILENT）；
判不准一律不动原文。LLM 错误不归这里管，由 amo_core.llm_guard 旁路拦截。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List

from .abnormal import (
    MAX_OUTPUT_CHARS,
    collapse_repeats,
    extract_final_reply_line,
    strip_meta_reasoning_lines,
)
from .hidden_blocks import strip_hidden_blocks
from .meta_leak import detect_meta_leak, strip_system_blocks
from .normalize import normalize_input, normalize_output
from .photo_meta import strip_photo_meta
from .role_prefix import strip_role_prefixes
from .structural_tags import strip_structural_tags
from .tool_leak import is_tool_json_output, strip_tool_blocks

ACTION_SEND = "send"
ACTION_SEND_CLEANED = "send_cleaned"
ACTION_SILENT = "silent"


@dataclass
class SanitizeResult:
    """一次清洗的结果。``action`` 只有 send / send_cleaned / silent。"""

    action: str
    text: str
    changed: bool
    reasons: List[str] = field(default_factory=list)
    severity: int = 0
    removed_lines: int = 0
    raw_len: int = 0
    hits: List[str] = field(default_factory=list)

    @property
    def blocked(self):
        return self.action == ACTION_SILENT


def _silent(raw_len, reasons, severity, hits, removed_lines=0):
    return SanitizeResult(
        action=ACTION_SILENT,
        text="",
        changed=True,
        reasons=list(reasons),
        severity=severity,
        removed_lines=removed_lines,
        raw_len=raw_len,
        hits=list(hits),
    )


def sanitize(text, *, group=True):
    """清洗一条 LLM 输出；返回 :class:`SanitizeResult`。

    ``group`` 只为兼容旧签名保留，当前清洗规则不分群聊/私聊。
    """
    raw = "" if text is None else str(text)
    raw_len = len(raw)
    reasons = []
    hits = []
    severity = 0
    removed_lines = 0

    def add(reason, label, level):
        nonlocal severity
        if reason and reason not in reasons:
            reasons.append(reason)
        if label and label not in hits:
            hits.append(label)
        if level > severity:
            severity = level

    s = normalize_input(raw)
    if s != raw:
        add("unicode_normalized", "字符归一", 0)
    if not s.strip():
        add("empty", "整条为空", 0)
        return _silent(raw_len, reasons, severity, hits)

    # 3) 隐藏推理块
    s, hinfo = strip_hidden_blocks(s)
    if hinfo.get("blocks"):
        add("hidden_block_removed", "思维标签", 1)
    if hinfo.get("unclosed"):
        add("hidden_block_unclosed", "未闭合思维标签", 2)

    # 4a) 系统提示块：出现即不可恢复
    s, sys_removed = strip_system_blocks(s)
    if sys_removed:
        add("SYSTEM_PROMPT_LEAK", "系统提示泄漏", 3)
        return _silent(raw_len, reasons, severity, hits, removed_lines)

    # 4b) 工具块
    s, tinfo = strip_tool_blocks(s)
    if tinfo.get("blocks"):
        add("tool_block_removed", "工具块", 1)
    if tinfo.get("unclosed"):
        add("tool_block_unclosed", "未闭合工具块", 2)
    if tinfo.get("blocks") and not s.strip():
        add("ABNORMAL_TOOL_OUTPUT", "整条都是工具调用", 3)
        return _silent(raw_len, reasons, severity, hits, removed_lines)

    # 4c) 整条消息就是一个工具 JSON
    if is_tool_json_output(s):
        add("ABNORMAL_TOOL_OUTPUT", "整条都是工具调用", 3)
        return _silent(raw_len, reasons, severity, hits, removed_lines)

    # 5) 安全结构标签
    s, sinfo = strip_structural_tags(s)
    if sinfo.get("tags"):
        add("safe_tag_removed", "结构标签", 0)

    # 6) 角色前缀 / 角色对话
    s, rinfo = strip_role_prefixes(s)
    if rinfo.get("prefixes"):
        add("role_prefix_removed", "角色前缀", 0)
    if rinfo.get("dialogue"):
        add("ABNORMAL_ROLE_DIALOGUE", "角色对话泄漏", 3)
        return _silent(raw_len, reasons, severity, hits, removed_lines)

    # 7) 系统提示 / 元话语
    level, reason = detect_meta_leak(s)
    if level == "hard":
        add("SYSTEM_PROMPT_LEAK", "系统提示泄漏", 3)
        return _silent(raw_len, reasons, severity, hits, removed_lines)
    if level == "soft":
        add(reason or "META_LEAK_SOFT", "模型腔", 0)

    # 8a) 「最终回答：……」只取后面正文
    s, extracted = extract_final_reply_line(s)
    if extracted:
        add("final_answer_extracted", "提取最终回复", 0)

    # 8b) 极窄成段推理兜底
    s, removed, meta_hit = strip_meta_reasoning_lines(s)
    removed_lines += removed
    if meta_hit:
        add("meta_reasoning_removed", "成段推理", 2)

    # 8c) 复读（只折叠完全相同、连续 ≥3 次的句子）
    s, collapsed = collapse_repeats(s)
    if collapsed:
        add("ABNORMAL_REPEAT", "复读", 1)

    # 8d) 超长：只标记，不截断
    if len(s) > MAX_OUTPUT_CHARS:
        add("ABNORMAL_LONG", "超长", 1)

    # 8e) 拍照元话术（2026-12-06 用户口径：发照片就发照片，
    #     不带「给你拍的/拍好了/给你发」这类元话术）
    s, pm_n = strip_photo_meta(s)
    if pm_n:
        add("photo_meta_removed", "拍照元话术", 0)

    # 9) 空白归一
    normalized = normalize_output(s)
    if normalized != s:
        add("whitespace_normalized", "空白归一", 0)
    s = normalized

    # 10) 空内容
    if not s:
        add("empty_after_clean", "整条为空", max(severity, 1))
        return _silent(raw_len, reasons, severity, hits, removed_lines)

    changed = s != raw
    return SanitizeResult(
        action=ACTION_SEND_CLEANED if changed else ACTION_SEND,
        text=s,
        changed=changed,
        reasons=reasons,
        severity=severity,
        removed_lines=removed_lines,
        raw_len=raw_len,
        hits=hits,
    )


def sanitize_reply(text, *, group=True):
    """向后兼容旧接口：返回 ``(clean_text, info)``。

    ``info`` 保留旧键 ``hits`` / ``removed_lines`` / ``blocked`` / ``fallback``，
    并新增 ``action`` / ``severity`` / ``reasons`` / ``changed``。
    """
    res = sanitize(text, group=group)
    info = {
        "hits": sorted(set(res.hits + res.reasons)),
        "reasons": list(res.reasons),
        "action": res.action,
        "severity": res.severity,
        "changed": res.changed,
        "removed_lines": res.removed_lines,
        "blocked": res.action == ACTION_SILENT,
        "fallback": False,
    }
    return res.text, info


__all__ = [
    "ACTION_SEND",
    "ACTION_SEND_CLEANED",
    "ACTION_SILENT",
    "SanitizeResult",
    "sanitize",
    "sanitize_reply",
]
