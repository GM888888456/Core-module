# -*- coding: utf-8 -*-
"""群广告识别（2026-12-04）。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from amo_core.group_spam import looks_like_spam  # noqa: E402


def test_b23_buzz_spam_is_detected():
    # 2026-12-04 00:26 群里实发（哔哩哔哩互助群）
    src = "https://b23.tv/dF1oV6s\n互赞二连三连截图看到秒回"
    assert looks_like_spam(src)


def test_strong_word_alone_is_spam():
    assert looks_like_spam("求一波三连，谢谢家人们")


def test_plain_link_is_not_spam():
    # 只发个链接、没求什么：可能是朋友分享，照旧进主模型
    assert looks_like_spam("https://b23.tv/abc123 你看这个") == ""


def test_normal_chat_is_not_spam():
    assert looks_like_spam("这周好累，周末想睡一天") == ""
    assert looks_like_spam("我给他点了个赞，别告诉他") == ""


def test_long_message_is_never_spam():
    src = "互赞" + "这是一段很长的正常聊天内容。" * 12
    assert len(src) > 120
    assert looks_like_spam(src) == ""
