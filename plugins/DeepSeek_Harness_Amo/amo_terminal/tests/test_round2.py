# -*- coding: utf-8 -*-
"""2026-12-04 第二轮：通勤不等于失能 + AKC 原文入口 + 三雷达并排。"""
from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from amo_core import opportunity as OP  # noqa: E402
from amo_core import world_state as W  # noqa: E402
from amo_core.knowledge import classifier  # noqa: E402


COMMUTE = {"category": "commute", "zone": "road", "activity": "坐老周的车去贵安"}
ROAD_NO_ZONE = {"category": "commute", "activity": "在路上"}
WORK = {"category": "work", "zone": "office"}


# ---------------------------------------------------------------------------
# 通勤 / 路上
# ---------------------------------------------------------------------------
def test_commute_is_not_disabled():
    row = W.behavior_for(COMMUTE)
    assert row["available"] is True
    assert row["proactive"] is True, "她在后排坐着，能主动找他说话"
    assert row["photo"] is True, "车里自拍一张不算失能"
    assert row["social"] is True


def test_work_is_still_busy():
    row = W.behavior_for(WORK)
    assert row["proactive"] is False and row["photo"] is False


def test_commute_has_chat_and_social_chances():
    weights = OP.weights_for(COMMUTE)
    assert weights[OP.KIND_CHAT] > 0.2
    assert weights[OP.KIND_SOCIAL] > 0.05
    assert weights[OP.KIND_QUIET] < 0.6
    # zone=road 和 category=commute 走同一套判断，不会因为没 zone 就掉回 quiet
    no_zone = OP.weights_for(ROAD_NO_ZONE)
    assert no_zone[OP.KIND_CHAT] > 0.2


def test_commute_opportunities_come_sooner_than_work():
    assert OP.mean_minutes(COMMUTE, 45) < OP.mean_minutes(WORK, 45)


def test_commute_opportunities_allowed():
    row = W.opportunities({**COMMUTE, "outfit": "JK·樱雪｜白衬衫"})
    assert row["chat"] is True
    assert row["proactive"] is True


# ---------------------------------------------------------------------------
# AKC 原文入口
# ---------------------------------------------------------------------------
TECH_SELF = "我觉得 SQLite 的 WAL 模式读写并发时写入不会阻塞读取"
PERSON_LONG = "他今天去公司加班了，晚上十点才回家"


def test_raw_message_keeps_person_gate_for_short_facts():
    assert classifier.reject_reason("他上班", "chat_message") in ("too_short", "person_fact")
    assert classifier.reject_reason(PERSON_LONG, "chat_message") == "person_fact"


def test_raw_message_allows_long_tech_sentence():
    # 记忆那一路照旧：以人称开头的聊天句子仍按人物事实拦
    assert classifier.reject_reason(TECH_SELF, "private_chat") == "person_fact"
    # 原文入口放宽：人称 + 私事领域词同时出现才拦
    assert classifier.reject_reason(TECH_SELF, "chat_message") == ""


def test_raw_message_blocks_questions_and_fillers():
    assert classifier.reject_reason("你知道 WAL 是什么吗？", "chat_message") == "question"
    assert classifier.reject_reason("哈哈哈哈", "chat_message") == "too_short"


def test_definition_sentence_of_16_chars_is_knowledge():
    text = "WAL 模式指的是预写日志"  # 够短但有术语
    assert classifier.looks_like_knowledge(text) is True
    assert classifier.reject_reason("缓存指的是把数据放在内存里", "chat_message") == ""


# ---------------------------------------------------------------------------
# 面板：三张雷达并排
# ---------------------------------------------------------------------------
def test_three_radars_share_one_grid():
    html = open(os.path.join(ROOT, "views", "dashboard", "index.html"), encoding="utf-8").read()
    for canvas in ("radarInner", "radarAttention", "radarSchedule"):
        assert canvas in html
    assert "radar-pair" not in html
    assert "grid-template-columns: repeat(3, minmax(0, 1fr))" in html
