# -*- coding: utf-8 -*-
"""睡觉不戴眼镜/发饰 + 地点说人话（2026-12-03）。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from amo_core.media_image.photo_prompt import (  # noqa: E402
    SLEEP_IDENTITY_LOCK, assemble_photo_prompt, is_sleep_talk,
)
from amo_core.place_label import speak_place  # noqa: E402


def test_sleep_prompt_drops_glasses_and_hair_accessories():
    prompt = assemble_photo_prompt(scene="卧室", outfit="寝衣", hairstyle="散着",
                                   activity="睡觉", sleeping=True)
    assert "禁止摘掉眼镜" not in prompt
    assert SLEEP_IDENTITY_LOCK in prompt
    assert "摘了" in prompt or "摘掉" in prompt


def test_day_prompt_keeps_identity_lock():
    prompt = assemble_photo_prompt(scene="公司", outfit="衬衫", hairstyle="扎起",
                                   activity="批文件")
    # 2026-12-06 无眼镜定稿：眼镜锁定改成「不戴眼镜＋禁止画出眼镜」双向往锁
    # （旧文案「禁止摘掉眼镜」是戴眼镜旧角色的残留，随回退退役）
    assert "不戴眼镜" in prompt
    assert "禁止画出眼镜" in prompt
    # 锁脸句完整性：脸部/五官/身材＋眼镜锁定都在 prompt 里
    for word in ("母图", "155cm", "六头身", "禁止换脸", "镜框"):
        assert word in prompt, word


def test_is_sleep_talk():
    assert is_sleep_talk("睡觉")
    assert is_sleep_talk("躺床上刷手机")
    assert not is_sleep_talk("在批文件")


def test_home_place_is_spoken_as_home():
    assert speak_place("云顶山庄·沈家庄园") == "家"
    assert speak_place("东莞·商场·餐厅") == "餐厅"
    assert speak_place("市人民医院") == "市人民医院"
    assert speak_place("") == "家"
