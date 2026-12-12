# -*- coding: utf-8 -*-
"""阶段二回归：正常人格表达不得被旧 Meta/风格清理误伤。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from amo_core.facts import extract_health_signal  # noqa: E402
from amo_core.output_sanitizer import sanitize_reply  # noqa: E402
from amo_core.voice_guard import scrub_reply_detailed  # noqa: E402
from text_clean import strip_meta_monologue  # noqa: E402

NORMAL = (
    "我刚才还在想你是不是又熬夜了。",
    "我看到你还没睡，就过来看看。",
    "我看到你还在群里聊天。",
    "我都睡觉了，你还在群里聊这个，我就看一眼嘛。",
    "我有点半信半疑。",
    "吃瓜也挺有意思的。",
    "我想回复你，但是刚才有点忙。",
    "我得回去了。",
    "我要回家。",
    "我要回去上班了。",
    "这次我要去杭州。",
    "他问我路怎么走，我只能说不知道。",
    "我记住了。",
    "我不拦你。",
    "不添乱就行。",
    "接这条就行。",
    "你睡吧，我陪着你。",
    "你这句话，我可记着了。",
    "（他说“晚安”）",
)


def test_normal_persona_phrases_pass_output_sanitizer():
    for text in NORMAL:
        clean, info = sanitize_reply(text)
        assert clean == text, (text, clean, info)


def test_normal_persona_phrases_pass_meta_monologue():
    for text in NORMAL:
        clean, hits = strip_meta_monologue(text)
        assert clean == text, (text, clean, hits)


def test_normal_persona_phrases_pass_voice_guard():
    for text in NORMAL:
        clean, bad, dropped = scrub_reply_detailed(text)
        assert clean == text, (text, clean, bad, dropped)
        assert not bad
        assert not dropped


def test_health_signal_is_transient_only():
    assert extract_health_signal("我有点感冒")
    assert extract_health_signal("今天头疼得厉害")
    assert not extract_health_signal("我今天加班")
    assert not extract_health_signal("晚安")


# ---------------------------------------------------------------- action leak

def test_action_library_templates_are_blocked_but_normal_words_pass():
    from amo_core.llm_guard import is_action_library_leak

    for text in ("半信半疑（真的假的）", "吃瓜追问（还有吗）", "【接话动作】", "【对话反应指南】"):
        assert is_action_library_leak(text), text

    for text in ("我有点半信半疑。", "吃瓜也挺有意思的。", "我想回复你，但是刚才有点忙。"):
        assert not is_action_library_leak(text), text


def test_parenthetical_internal_note_is_action_library_leak():
    from amo_core.llm_guard import is_action_library_leak

    text = "（追说\"鱼八股\"，我在睡觉，看一眼就行。）"
    assert is_action_library_leak(text)
    assert not is_action_library_leak("（他说“晚安”）")


def test_internal_meta_phrases_still_blocked():
    for text in (
        "我该接他这句",
        "他说的故障我只能回一句我这边正常",
        "（他在跟别人打招呼呢，我就不插话了）",
    ):
        clean, hits = strip_meta_monologue(text)
        assert clean == "", (text, clean, hits)
        assert hits
