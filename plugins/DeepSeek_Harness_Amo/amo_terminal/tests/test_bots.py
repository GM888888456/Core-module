# -*- coding: utf-8 -*-
"""机器人名单（2026-12-01 重做）。

身份只从三个地方来：BOT_IDS（人工名单）、known_bots（语言模态确认）、
bot_whitelist / bot_blacklist（人工确认，优先于模型）。
**不再**按昵称、自称、关键词猜机器人。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from amo_core.bots import (BOT_IDS, is_bot, looks_like_bot_message,  # noqa: E402
                           remember, rule_line, set_manual, tag)


class Store:
    def __init__(self):
        self.data = {}

    def kv_get(self, key, default=None):
        return self.data.get(key, default)

    def kv_set(self, key, value):
        self.data[key] = value


def test_known_bot_by_uid():
    # 饭饭鲸的 QQ 昵称被学脏了，uid 才是唯一可靠的那条
    assert is_bot("2799924722", "来张自拍；对象呢")


def test_name_alone_is_not_evidence():
    # 2026-12-01 用户口径：昵称像不像机器人不能当身份判据
    assert not is_bot("", "饭饭鲸-Agent")
    assert not is_bot("", "前端家的Bot")
    assert not is_bot("", "小冰")
    assert not is_bot("", "DeepSeek 助手")


def test_self_intro_alone_is_not_evidence():
    # 自称 AI 只是偶然语言现象，不单独定罪
    assert not is_bot("999", "路人甲", text="作为一个AI助手，我不能回答这个")
    assert not is_bot("999", "路人甲", text="我是机器人哦")
    assert not is_bot("", "路人甲", text="我是人工智能")


def test_known_bots_record_types():
    extra = {
        "111": {"type": "ai_companion", "confidence": 0.94},
        "222": {"type": "automated_bot", "confidence": 0.97},
        "333": {"type": "human", "confidence": 0.95},
        "444": {"name": "旧版记录", "why": "旧版", "ts": 1},
    }
    assert is_bot("111", extra=extra)
    assert is_bot("222", extra=extra)
    assert not is_bot("333", extra=extra)      # 真人倾向不是机器人
    assert is_bot("444", extra=extra)          # 旧版记录继续按机器人处理


def test_whitelist_overrides_known_and_builtin():
    store = Store()
    assert set_manual(store, "2799924722", "human", "饭饭鲸", "人工确认")
    assert not is_bot("2799924722", store=store)
    assert not is_bot("2799924722", extra={"2799924722": {"type": "automated_bot"}},
                      store=store)


def test_blacklist_overrides_model():
    store = Store()
    assert set_manual(store, "888", "bot", "某通知号", "人工确认")
    assert is_bot("888", store=store)
    assert is_bot("888", extra={"888": {"type": "human"}}, store=store)


def test_set_manual_switches_sides():
    store = Store()
    set_manual(store, "777", "bot", "某号", "先当机器人")
    assert is_bot("777", store=store)
    set_manual(store, "777", "human", "某号", "其实是真人")
    assert not is_bot("777", store=store)


def test_card_component_means_bot():
    class Seg:
        def __init__(self, t):
            self.type = t

    assert looks_like_bot_message([Seg("Plain"), Seg("json")])
    assert looks_like_bot_message([Seg("button")])
    assert not looks_like_bot_message([Seg("Plain"), Seg("Image")])


def test_remember_adds_to_kv_and_refuses_whitelist():
    store = Store()
    assert remember(store, "123456", "某只鱼", why="语言模态", bot_type="ai_companion",
                    confidence=0.94, sample_count=32)
    record = store.kv_get("known_bots")["123456"]
    assert record["type"] == "ai_companion"
    assert record["confidence"] == 0.94
    assert is_bot("123456", "名字早改了", store=store)
    assert not remember(store, "123456", "某只鱼")   # 记过就不重复写

    assert remember(store, "654321", "真人", why="x")
    assert set_manual(store, "654321", "human", "真人", "人工确认")
    assert not remember(store, "654321", "真人", why="模型又判了")


def test_tag_marks_bot_with_store():
    store = Store()
    assert "别的机器人" in tag("饭饭鲸", "2799924722", store=store)
    remember(store, "555", "小澜", why="语言模态", bot_type="ai_companion",
             confidence=0.96, sample_count=30)
    assert "别的机器人" in tag("小澜", "555", store=store)
    set_manual(store, "555", "human", "小澜", "人工确认真人")
    assert tag("小澜", "555", store=store) == "小澜"
    assert tag("追", "2406413593", store=store) == "追"


def test_rule_line_has_the_line():
    assert "低等鱼" in rule_line()
    for uid in BOT_IDS:
        assert uid in rule_line()
