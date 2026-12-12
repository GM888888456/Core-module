# -*- coding: utf-8 -*-
"""深夜不拍照的闸门（2026-12-04）。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from amo_core.photo_gate import sleep_photo_blocked  # noqa: E402


def test_sleeping_blocks_photo():
    assert sleep_photo_blocked("拍张照看看", sleeping=True)


def test_schedule_sleep_blocks_photo():
    assert sleep_photo_blocked("拍张照看看", sleeping=False, activity_text="睡觉")


def test_insist_wins():
    assert sleep_photo_blocked("就拍一张嘛", sleeping=True) == ""
    assert sleep_photo_blocked("非看不可", sleeping=True, activity_text="睡觉") == ""


def test_daytime_is_allowed():
    assert sleep_photo_blocked("拍张照看看", sleeping=False, activity_text="在批文件") == ""
    assert sleep_photo_blocked("", sleeping=False) == ""
