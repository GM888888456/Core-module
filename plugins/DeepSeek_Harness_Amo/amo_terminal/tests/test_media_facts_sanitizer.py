# -*- coding: utf-8 -*-
"""2026-12-01 最小回归：reasoning 隔离 / Media 类型 / 事实抽取。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from amo_core.facts import extract_relative_day, extract_user_city, extract_work_status  # noqa: E402
from amo_core.media_type import MediaType, detect_media  # noqa: E402
from amo_core.output_sanitizer import (  # noqa: E402
    clear_reasoning_fields,
    sanitize_reply,
    strip_reasoning_from_contexts,
)


class _Face:
    def __init__(self, face_id):
        self.id = face_id


class _Image:
    pass


class _Obj:
    pass


def _event(components, raw, text=""):
    event = _Obj()
    message_obj = _Obj()
    message_obj.message = components
    message_obj.raw_message = {"message": raw}
    event.message_obj = message_obj
    event.message_str = text
    return event


# ---------------------------------------------------------------- sanitizer

def test_explicit_think_tag_keeps_final_reply():
    clean, info = sanitize_reply("<think>用户是不是在叫我？</think>\n你好呀。")
    assert clean == "你好呀。"
    assert "思维标签" in info["hits"]


def test_narrow_meta_prefix_is_dropped():
    clean, info = sanitize_reply("我需要判断用户是不是在叫我")
    assert clean == ""
    assert info["blocked"] is True


def test_normal_language_is_not_keyword_filtered():
    for text in (
        "我刚刚还以为你睡觉了。",
        "群里刚才那句话我看到了。",
        "我就插一句，你别嫌我烦。",
        "我在睡觉，晚点回你。",
        "这种群聊话题我不插嘴。",
        "这个分析挺有意思。",
        "因此我决定不去了。",
    ):
        clean, _ = sanitize_reply(text)
        assert clean == text


def test_reasoning_fields_are_cleared():
    class Resp:
        reasoning_content = "内部推理"
        reasoning = "more"
        thinking = "still"
        completion_text = "最终的话"

    resp = Resp()
    assert set(clear_reasoning_fields(resp)) == {"reasoning_content", "reasoning", "thinking"}
    assert resp.completion_text == "最终的话"


def test_reasoning_fields_removed_from_contexts():
    ctx = [{"role": "assistant", "content": "hi", "reasoning_content": "x"}]
    assert strip_reasoning_from_contexts(ctx) == 1
    assert "reasoning_content" not in ctx[0]


# ---------------------------------------------------------------- media

def test_photo_stays_image():
    event = _event([_Image()], [{"type": "image", "data": {"file": "a.jpg", "sub_type": 0}}])
    info = detect_media(event, "看看这张照片")
    assert info.kind == MediaType.IMAGE
    assert info.has_image and not info.reaction_only


def test_qq_sticker_image_is_not_vision():
    event = _event(
        [_Image()],
        [{"type": "image", "data": {"file": "a.gif", "sub_type": 1, "summary": "[动画表情]"}}],
    )
    info = detect_media(event, "[图片]")
    assert info.kind == MediaType.STICKER
    assert info.reaction_only


def test_face_component_is_sticker():
    event = _event([_Face(14)], [{"type": "face", "data": {"id": 14}}], "[表情:14]")
    info = detect_media(event, "[表情:14]")
    assert info.kind == MediaType.STICKER
    assert info.sticker_signal == "开心"


def test_pure_emoji_is_reaction_only():
    event = _event([], [], "😂")
    info = detect_media(event, "😂")
    assert info.reaction_only
    assert info.sticker_signal == "开心"


def test_emoji_with_text_is_text():
    event = _event([], [], "哈哈😂")
    info = detect_media(event, "哈哈😂")
    assert info.kind == MediaType.TEXT
    assert not info.reaction_only


def test_mixed_photo_and_sticker_keeps_photo():
    event = _event(
        [_Face(14), _Image()],
        [
            {"type": "face", "data": {"id": 14}},
            {"type": "image", "data": {"file": "a.jpg", "sub_type": 0}},
        ],
    )
    info = detect_media(event, "[表情:14][图片]")
    assert info.kind == MediaType.MIXED
    assert info.image_kinds == ["image"]


def test_explicit_intent_allows_sticker_vision():
    event = _event(
        [_Image()],
        [{"type": "image", "data": {"file": "a.gif", "sub_type": 1}}],
    )
    info = detect_media(event, "这个表情包什么意思")
    assert info.explicit_image_intent


# ---------------------------------------------------------------- facts

def test_relative_day_and_work_status():
    day = "2026-12-01"
    info = extract_relative_day("明天加班", day)
    assert info["target_day"] == "2026-12-02" and info["future"]
    work = extract_work_status("明天加班", info["target_day"], day)
    assert work == {"status": "overtime", "current": False, "future": True}

    work = extract_work_status("我今天晚上估计还得加会儿班", day, day)
    assert work["status"] == "overtime" and work["current"]


def test_off_work_and_negative_work():
    day = "2026-12-01"
    assert extract_work_status("我下班了", day, day)["status"] == "off_work"
    assert extract_work_status("我今天不上班", day, day)["status"] == ""


def test_user_city_only_explicit():
    assert extract_user_city("我在金华") == "金华"
    assert extract_user_city("我在家") == ""
