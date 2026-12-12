# -*- coding: utf-8 -*-
"""「我不插话，让他和涟漪聊」这类宣告不接话的句子要被整行丢掉。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from text_clean import strip_meta_monologue  # noqa: E402


def test_stand_aside_is_dropped():
    text, hits = strip_meta_monologue("我不插话，让他和涟漪聊")
    assert text.strip() == ""
    assert "不接话宣言" in hits


def test_normal_lines_pass():
    for line in ("啥修一下？", "又来这句，你都刷一晚上", "你说谁"):
        text, hits = strip_meta_monologue(line)
        assert text.strip() == line
        assert hits == []


def test_quoted_speech_passes():
    text, _ = strip_meta_monologue("他说「我不插话」")
    assert text.strip()
