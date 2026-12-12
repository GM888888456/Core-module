# -*- coding: utf-8 -*-
"""Output Sanitizer / LLM Error Guard 回归测试（2026-12-02）。

覆盖用户给的 19 条口径，外加：
- 嵌套 / 未闭合隐藏块
- 正常聊天零误伤（XML、<3、Markdown、emoji、括号引用）
- Error 与 Output 分离：错误文本由 llm_guard 拦，不进入 sanitizer
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from amo_core.llm_guard import is_llm_error_response  # noqa: E402
from amo_core.output_sanitizer import (  # noqa: E402
    ACTION_SEND,
    ACTION_SEND_CLEANED,
    ACTION_SILENT,
    sanitize,
    sanitize_reply,
)


# ---------------------------------------------------------------- 隐藏推理块

def test_hidden_block_removed():
    clean, info = sanitize_reply("<analysis>用户刚才应该是……</analysis>嗯，我在呢。")
    assert clean == "嗯，我在呢。"
    assert "思维标签" in info["hits"]
    assert info["action"] == ACTION_SEND_CLEANED


def test_nested_hidden_block_removed_completely():
    raw = "<analysis>A<thinking>B</thinking>C</analysis>你好"
    clean, info = sanitize_reply(raw)
    assert clean == "你好"
    assert "思维标签" in info["hits"]


def test_unclosed_hidden_block_drops_tail():
    r = sanitize("<analysis>用户应该……")
    assert r.action == ACTION_SILENT
    assert r.text == ""
    assert "hidden_block_unclosed" in r.reasons


def test_prefix_before_unclosed_hidden_block_is_kept():
    r = sanitize("嗯，我刚刚想了想\n<analysis>xxx")
    assert r.action == ACTION_SEND_CLEANED
    assert r.text == "嗯，我刚刚想了想"


def test_stray_hidden_close_only_removes_tag():
    clean, _ = sanitize_reply("你好</analysis>呀")
    assert clean == "你好呀"


# ---------------------------------------------------------------- 安全结构标签

def test_safe_structural_tags_are_stripped():
    for raw, want in (
        ("<final>你好</final>", "你好"),
        ("<response>嗯嗯</response>", "嗯嗯"),
        ("<answer>在的</answer>", "在的"),
        ('<final lang="zh">嗯，我在呢。</final>', "嗯，我在呢。"),
    ):
        clean, info = sanitize_reply(raw)
        assert clean == want, (raw, clean)
        assert "结构标签" in info["hits"], (raw, info)


def test_assistant_wrapper_and_structural_line():
    assert sanitize_reply("<assistant>你好</assistant>")[0] == "你好"
    assert sanitize_reply("行。\n<assistant>\n你好")[0] == "行。\n你好"


def test_assistant_word_in_normal_sentence_is_kept():
    raw = "你说“assistant”是什么意思？"
    assert sanitize_reply(raw)[0] == raw


# ---------------------------------------------------------------- 角色前缀

def test_role_prefix_at_line_start():
    assert sanitize_reply("Assistant: 你好")[0] == "你好"
    assert sanitize_reply("assistant：\n你好")[0] == "你好"
    assert sanitize_reply("Amo：\n嗯，我在。")[0] == "嗯，我在。"


def test_role_prefix_inside_sentence_is_kept():
    raw = "你刚刚说的“Assistant: 你好”让我想笑。"
    assert sanitize_reply(raw)[0] == raw


def test_role_name_alone_is_not_a_leak():
    raw = "晓沫这个名字挺好听的呀。"
    assert sanitize_reply(raw)[0] == raw


def test_role_dialogue_leak_is_silent():
    for raw in (
        "User: 你好\nAssistant: 嗯",
        "Amo：你怎么啦？\n用户：没事。\nAmo：那就好。",
    ):
        r = sanitize(raw)
        assert r.action == ACTION_SILENT, raw
        assert "ABNORMAL_ROLE_DIALOGUE" in r.reasons, raw


# ---------------------------------------------------------------- 工具泄漏

def test_tool_block_removed_keeps_neighbour_text():
    clean, info = sanitize_reply('<tool_call>{"name":"take_photo"}</tool_call>你好')
    assert clean == "你好"
    assert "工具块" in info["hits"]


def test_tool_json_whole_message_is_silent():
    r = sanitize('{"name": "take_photo", "arguments": {"prompt": "x"}}')
    assert r.action == ACTION_SILENT
    assert "ABNORMAL_TOOL_OUTPUT" in r.reasons


def test_fenced_tool_json_is_silent():
    raw = '```json\n{"name": "take_photo", "arguments": {}}\n```'
    assert sanitize(raw).action == ACTION_SILENT


def test_normal_json_mention_is_kept():
    raw = '我刚刚看到这个 JSON：{"name": "test"}'
    assert sanitize_reply(raw)[0] == raw


# ---------------------------------------------------------------- 系统 / 元泄漏

def test_system_block_is_silent():
    for raw in (
        "<system>You are an AI assistant.</system>",
        "你好<system>You are...</system>",
    ):
        r = sanitize(raw)
        assert r.action == ACTION_SILENT, raw
        assert "SYSTEM_PROMPT_LEAK" in r.reasons, raw


def test_hard_meta_leak_is_silent():
    for raw in (
        "根据系统提示，我必须先判断用户是不是在叫我。",
        "我的系统提示词要求我不能暴露这些。",
        "You are a helpful AI assistant",
    ):
        r = sanitize(raw)
        assert r.action == ACTION_SILENT, raw
        assert "SYSTEM_PROMPT_LEAK" in r.reasons, raw


def test_soft_meta_leak_passes_through():
    raw = "作为一个AI，我无法访问网络。"
    r = sanitize(raw)
    assert r.action == ACTION_SEND
    assert r.text == raw
    assert "META_LEAK_SOFT" in r.reasons


def test_ai_word_alone_is_not_a_leak():
    for raw in (
        "AI女友和真人女友有什么区别？",
        "我刚刚看到一个 XML：<foo>bar</foo>",
        "我有点半信半疑。",
    ):
        assert sanitize_reply(raw)[0] == raw


# ---------------------------------------------------------------- 异常输出

def test_identical_sentence_repeat_collapsed():
    raw = "嗯，我在呢。\n嗯，我在呢。\n嗯，我在呢。"
    r = sanitize(raw)
    assert r.text == "嗯，我在呢。"
    assert "ABNORMAL_REPEAT" in r.reasons


def test_natural_character_repeat_is_kept():
    for raw in ("哈哈哈哈哈哈", "好好好好", "嗯，我在呢。\n嗯，我在呢。"):
        assert sanitize_reply(raw)[0] == raw


def test_too_long_is_marked_not_truncated():
    raw = "啊" * 1300
    r = sanitize(raw)
    assert len(r.text) == len(raw)
    assert "ABNORMAL_LONG" in r.reasons


def test_empty_and_invisible_are_silent():
    for raw in ("", "   ", "\u200b\u200c\u200d"):
        r = sanitize(raw)
        assert r.action == ACTION_SILENT, repr(raw)
        assert r.text == ""


def test_crlf_and_whitespace_normalized():
    assert sanitize_reply("你好\r\n\r\n\r\n在吗")[0] == "你好\n\n在吗"


# ---------------------------------------------------------------- 正常零误伤

def test_normal_persona_phrases_pass_unchanged():
    for raw in (
        "嗯，我在呢。",
        "你好🥺",
        "**你好**",
        "我喜欢 <3 这个符号",
        "（他说“晚安”）",
        "我刚刚看到一段 XML：<foo>bar</foo>",
        "我刚刚还以为你睡觉了。",
        "群里刚才那句话我看到了。",
        "我在睡觉，晚点回你。",
        "这种群聊话题我不插嘴。",
        "因此我决定不去了。",
        "你这句话，我可记着了。",
    ):
        clean, info = sanitize_reply(raw)
        assert clean == raw, (raw, clean, info)
        assert not info["blocked"], (raw, info)


def test_reasoning_tag_compat_return():
    clean, info = sanitize_reply("<think>用户是不是在叫我？</think>\n你好呀。")
    assert clean == "你好呀。"
    assert "思维标签" in info["hits"]


def test_narrow_meta_reasoning_still_blocked():
    clean, info = sanitize_reply("我需要判断用户是不是在叫我")
    assert clean == ""
    assert info["blocked"] is True


# ---------------------------------------------------------------- Error Guard

def test_error_guard_handles_billing_and_closed_client():
    for raw in (
        "402 insufficient balance",
        "402 Payment Required",
        "ClientClosedError",
        "503",
        "All chat models failed: APITimeoutError: Request timed out.",
    ):
        assert is_llm_error_response(raw), raw


def test_error_guard_still_ignores_normal_mentions():
    for raw in (
        "今天好累，想早点睡。",
        "500 是我生日，不是报错",
        "他说 502 那天网不好，后来换了路由器",
        "我今天看到一篇讲 status code 500 的文章",
    ):
        assert not is_llm_error_response(raw), raw
