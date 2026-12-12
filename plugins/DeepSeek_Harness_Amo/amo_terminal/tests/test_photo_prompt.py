# -*- coding: utf-8 -*-
"""拍照提示词：日程管内容、母图管身份、模型管动作（2026-12-01 用户方案）。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from amo_core.media_image.photo_prompt import (  # noqa: E402
    DEFAULT_HAIRSTYLE, assemble_photo_prompt, build_photo_prompt,
)


def test_three_blocks_from_schedule():
    text = build_photo_prompt("青城山", "白色T恤、浅蓝牛仔裤", "自然披肩发", "normal")
    assert "【场景】青城山" in text
    assert "白色T恤" in text
    assert "【发型】自然披肩发" in text


def test_missing_fields_use_defaults_not_empty():
    text = build_photo_prompt("", "", "", "normal")
    assert "【场景】" in text and "【服装】" in text
    assert ("【发型】" + DEFAULT_HAIRSTYLE) in text


def test_identity_lock_covers_face_eyes_glasses():
    text = build_photo_prompt("青城山", "白T", "披肩发")
    assert "母图" in text
    assert "眼镜" in text
    assert "禁止换脸" in text
    # 衣服不能被母图锁死
    assert "不要改颜色" in text


def test_selfie_mode_banishes_phone():
    text = build_photo_prompt("青城山", "白T", "披肩发", "selfie")
    for word in ("前置摄像头", "手机本体不可见", "最多出现一只可见的手", "自拍杆"):
        assert word in text
    assert "第二只" in text


def test_normal_mode_is_third_person():
    text = build_photo_prompt("青城山", "白T", "披肩发", "normal")
    assert "第三视角" in text
    assert "手机本体不可见" not in text


def test_pose_is_free_but_present():
    text = build_photo_prompt("青城山", "白T", "披肩发")
    assert "【姿态】" in text
    assert "自由" in text or "不要每张都摆同一个姿势" in text


def test_assemble_blocks_in_order():
    text = assemble_photo_prompt(
        scene="青城山", outfit="白T、浅蓝牛仔裤", hairstyle="自然披肩发",
        photo_mode="normal", pose="站在石阶上回头", activity="爬山", activity_place="青城山",
        identity="【人物锁定】脸部参考母图", gender="女生", persona="沈心沫",
        lighting="下午的侧光", extra="她笑着说走不动了",
    )
    order = ["【场景】", "【服装】", "【发型】", "【人物锁定】", "【姿态】", "【正在做】", "【光线】"]
    positions = [text.index(tag) for tag in order]
    assert positions == sorted(positions)
    assert "【拍摄·他拍】" in text
    assert "不许改上面的场景/服装/发型/长相" in text


def test_assemble_selfie_has_hard_constraints():
    text = assemble_photo_prompt("车上", "白T", "披肩发", "selfie")
    assert "【拍摄·自拍】" in text
    assert "手机本体不可见" in text
    assert "最多出现一只可见的手" in text


def test_assemble_defaults_when_empty():
    text = assemble_photo_prompt("", "", "")
    assert "【场景】" in text and "【服装】" in text
    assert ("【发型】" + DEFAULT_HAIRSTYLE) in text
