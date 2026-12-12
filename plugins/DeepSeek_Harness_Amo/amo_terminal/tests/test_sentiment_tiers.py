# -*- coding: utf-8 -*-
"""sentiment_tiers 回归：分档顺序 / 否定语境 / 客套归零 / 冷淡独立 / 自述排除。

锁住的是从 humanoid mood.py 抄来的判定顺序与防误判分支——顺序就是正确性。
"""
from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from amo_core import sentiment_tiers as st


def kind_of(text):
    return st.classify_message(text).kind


# ---------------------------------------------------------------------------
# 辱骂分档：顺序固定 severe → moderate → mild
# ---------------------------------------------------------------------------

def test_severe_beats_moderate():
    # 「滚蛋」同时含 severe 的「滚蛋」和 moderate 的「滚」，必须判重档
    assert kind_of("滚蛋") == "辱骂-重"
    assert kind_of("你去死吧") == "辱骂-重"
    assert kind_of("傻逼才这么说") == "辱骂-重"


def test_moderate_and_mild():
    assert kind_of("你真烦") == "辱骂-中"
    assert kind_of("你好笨啊") == "辱骂-中"
    assert kind_of("吵死了") == "辱骂-轻"


def test_single_char_swears_need_compound():
    # 「操心」「妈妈」不该命中辱骂（单字操/妈只留组合形）
    assert kind_of("你操心的事真多") != "辱骂-中"
    assert kind_of("妈妈做的饭") == "中性"
    assert kind_of("操你") == "辱骂-重"
    assert kind_of("去你的吧，妈的") == "辱骂-重"


def test_weight_scales_with_tier():
    severe = st.classify_message("滚蛋")
    moderate = st.classify_message("你真烦")
    assert severe.weight > moderate.weight > 0
    assert severe.event == moderate.event == "被凶"
    # weight 必须落在 MentalState.apply 的夹取区间内
    assert 0 < severe.weight <= 2.5


# ---------------------------------------------------------------------------
# 否定语境：「不好意思」不是夸奖
# ---------------------------------------------------------------------------

def test_negated_positive_not_praise():
    assert kind_of("不好意思") == "客套"          # 整句客套先归零
    assert kind_of("不好意思让你久等了") == "中性"  # 有内容 → 不走客套，但否定划走夸奖
    assert kind_of("你这样说我不喜欢") != "夸奖"
    assert kind_of("我不喜欢你这样") == "中性"
    assert kind_of("你真好看") == "夸奖"
    assert kind_of("谢谢你哦") == "夸奖"


def test_plain_positive_still_praise():
    assert kind_of("好可爱啊") == "夸奖"
    hit = st.classify_message("你好厉害呀")
    assert hit.kind == "夸奖" and hit.event == "被夸" and hit.weight == 1.0


# ---------------------------------------------------------------------------
# 客套/应答归零：整句才算
# ---------------------------------------------------------------------------

def test_smalltalk_zeroed():
    for text in ("你好", "好的", "在吗", "收到", "知道了", "哈哈", "嗯嗯好的"):
        assert kind_of(text) in ("客套", "冷淡", "中性"), text
    assert kind_of("好的") == "客套"
    assert kind_of("在吗？") == "客套"
    # 句里另有内容 → 不是客套
    assert kind_of("好的那我去了") != "客套"


# ---------------------------------------------------------------------------
# 冷淡/敷衍独立成档（我们 affect_event 缺的那一档）
# ---------------------------------------------------------------------------

def test_cold_is_its_own_kind():
    assert kind_of("嗯") == "冷淡"
    assert kind_of("哦") == "冷淡"
    assert kind_of("随便你吧") == "冷淡"
    assert kind_of("不想说了") == "冷淡"
    hit = st.classify_message("随便你")
    assert hit.event == "被冷落"          # 映射到既有事件，不新造
    assert hit.weight <= 0.5              # 轻扣，靠累积
    assert hit.negative


# ---------------------------------------------------------------------------
# 自述状态排除：对方自己的状态，不进她的情绪账
# ---------------------------------------------------------------------------

def test_self_state_not_cold_not_insult():
    assert kind_of("我今天有点烦") == "自述状态"
    assert kind_of("我好累啊") == "自述状态"
    assert kind_of("今天好累") == "自述状态"        # 无主语强状态词
    assert kind_of("烦死了") == "自述状态"
    # 指向对方的不算自述
    assert kind_of("你好烦") == "辱骂-中"


# ---------------------------------------------------------------------------
# 道歉与亲密
# ---------------------------------------------------------------------------

def test_apology_and_intimate():
    assert kind_of("对不起，我错了") == "道歉"
    assert kind_of("我错了") == "道歉"
    hit = st.classify_message("我错了")
    assert hit.event == "道歉" and hit.weight == 1.0
    # 单独的「对不起」按源插件口径是客套（语气词），明确认错才算道歉
    assert kind_of("对不起") == "客套"
    assert kind_of("抱抱你") == "亲密"
    assert kind_of("想你了") == "亲密"
    assert st.classify_message("想你").event == "撒娇"


# ---------------------------------------------------------------------------
# 事件映射完整性：所有映射目标都在我们的事件表里
# ---------------------------------------------------------------------------

def test_event_mapping_matches_inner_state_events():
    from amo_core import inner_state_events as ies
    for kind, (event, _weight) in st.EVENT_MAP.items():
        if event:
            assert ies.known(event), "事件 %s（kind=%s）不在 inner_state_events" % (event, kind)


def test_hits_for_convenience():
    assert st.hits_for("你真好看") == ("被夸", 1.0)
    assert st.hits_for("今天天气不错") == ("", 0.0)
    assert st.hits_for("") == ("", 0.0)