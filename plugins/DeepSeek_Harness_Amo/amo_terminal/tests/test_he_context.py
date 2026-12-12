# -*- coding: utf-8 -*-
"""he_context：跨会话近况（2026-12-02）

用户口径：他在群里说「我已经吃饭了」还发了食堂照片，私聊还在问要不要吃饭。
这里锁住三件事：
1. 群里说的也算；
2. 他问「你吃了吗」不算他吃过；
3. meal_line / render 会把「已经吃过」说出来。
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from amo_core import he_context  # noqa: E402


class FakeDB:
    def __init__(self):
        self.data = {}

    def kv_get(self, key, default=None):
        return self.data.get(key, default)

    def kv_set(self, key, value):
        self.data[key] = value


def test_group_meal_is_remembered():
    db = FakeDB()
    got = he_context.note(db, "u1", "我已经吃饭了，食堂今天有红烧肉",
                          umo="aiocqhttp:GroupMessage:1055679275")
    assert got["kind"] == "meal"
    assert got["group"] is True
    assert "已经吃过" in he_context.meal_line(db, "u1")


def test_question_is_not_his_state():
    db = FakeDB()
    assert he_context.note(db, "u1", "你吃了吗") == {}
    assert he_context.note(db, "u1", "吃了没") == {}
    assert he_context.meal_line(db, "u1") == ""


def test_cafeteria_photo_counts_as_meal():
    db = FakeDB()
    caption = "[图片] <image_caption>图片展示了餐厅或食堂的用餐场景。木质纹理桌面上放着分隔餐盘"
    assert he_context.note(db, "u1", caption,
                           umo="aiocqhttp:GroupMessage:1055679275")["kind"] == "meal"
    assert "已经吃过" in he_context.meal_line(db, "u1")


def test_private_meal_also_works():
    db = FakeDB()
    assert he_context.note(db, "u1", "我吃过了",
                           umo="aiocqhttp:FriendMessage:3261748099")["kind"] == "meal"
    assert he_context.latest(db, "u1", "meal")


def test_render_warns_not_to_ask_again():
    db = FakeDB()
    he_context.note(db, "u1", "吃食堂", umo="aiocqhttp:GroupMessage:1")
    text = he_context.render(db, "u1")
    assert "他刚说过的话" in text
    assert "别再问" in text


def test_no_meal_cancels_meal():
    db = FakeDB()
    he_context.note(db, "u1", "我吃过了")
    time.sleep(0.01)
    he_context.note(db, "u1", "还没吃呢")
    line = he_context.meal_line(db, "u1")
    assert "还没吃" in line and "已经吃过" not in line
    assert "还没吃" in he_context.render(db, "u1")


def test_sleep_and_work():
    db = FakeDB()
    assert he_context.note(db, "u1", "我先睡了")["kind"] == "sleep"
    assert he_context.note(db, "u1", "在上班")["kind"] == "work"
