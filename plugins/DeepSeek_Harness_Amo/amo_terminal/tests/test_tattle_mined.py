# -*- coding: utf-8 -*-
"""tattle 挖矿逻辑单测（违规封禁 / 提示冷却 / 闸门判定 / 模板渲染）。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tattle import (  # noqa: E402
    ViolationTracker,
    addressing_bot,
    format_hours,
    gate_decision,
    parse_receivers,
    render_ban,
    render_complaint,
)


class FakeEvent:
    def __init__(self, text="", group_id="g1", is_at=False, is_at_all=False,
                 quote=None):
        self.message_str = text
        self.group_id = group_id
        self.is_at = is_at
        self.is_at_all = is_at_all
        self.quote = quote


class FakeQuote:
    def __init__(self, is_bot_quoted=False):
        self.is_bot_quoted = is_bot_quoted


def make_tracker(t=0.0, **kw):
    kw.setdefault("window_hours", 24.0)
    kw.setdefault("max_violations", 3)
    kw.setdefault("duration_hours", 1.0)
    return ViolationTracker(now=lambda: t[0], **kw)


def test_violation_window_and_ban():
    t = [1000.0]
    tr = make_tracker(t)
    assert tr.record("u1") is None
    assert tr.record("u1") is None
    t[0] += 3600  # 1 小时后第三次
    duration = tr.record("u1")
    assert duration == 1.0  # 窗口内第 3 次 → 封 1 小时
    assert tr.is_banned("u1")
    assert 0.9 < tr.ban_remaining("u1") <= 1.0


def test_violations_outside_window_dont_count():
    t = [1000.0]
    tr = make_tracker(t)
    tr.record("u1")
    t[0] += 25 * 3600  # 超出 24h 窗口
    assert tr.record("u1") is None  # 旧的已出窗，这是新窗第 1 次
    assert not tr.is_banned("u1")


def test_ban_expires_and_lift():
    t = [1000.0]
    tr = make_tracker(t)
    for _ in range(3):
        tr.record("u1")
    assert tr.is_banned("u1")
    t[0] += 3601  # 封禁到期
    assert not tr.is_banned("u1")
    # 人工解封
    for _ in range(3):
        tr.record("u1")
    assert tr.is_banned("u1")
    assert tr.lift("u1") is True
    assert not tr.is_banned("u1")


def test_notice_cooldown_slot():
    t = [1000.0]
    tr = make_tracker(t, notice_cooldown_minutes=10.0)
    assert tr.claim_notice("u1") is True
    assert tr.claim_notice("u1") is False  # 冷却内
    t[0] += 601
    assert tr.claim_notice("u1") is True   # 冷却过
    # 换人不受影响
    assert tr.claim_notice("u2") is True


def test_complain_only_counts_sender_at_fault():
    t = [1000.0]
    tr = make_tracker(t)
    # 求助/报错/替人说话：不算违规
    duration, stop = tr.complain("u1", sender_at_fault=False)
    assert duration is None and stop is False
    # 字符串 "true"（部分模型这么发）也算
    duration, stop = tr.complain("u1", sender_at_fault="true")
    assert duration is None and stop is False  # 这才第 1 次
    tr.complain("u1", sender_at_fault=True)
    duration, stop = tr.complain("u1", sender_at_fault=True)
    assert duration == 1.0 and stop is True


def test_addressing_bot():
    assert addressing_bot(FakeEvent("在吗", group_id="")) is True  # 私聊
    assert addressing_bot(FakeEvent("随便聊聊", group_id="g1")) is False
    assert addressing_bot(FakeEvent("/命令", group_id="g1")) is True
    assert addressing_bot(FakeEvent("！", group_id="g1")) is True
    assert addressing_bot(FakeEvent("哈哈", group_id="g1", is_at=True)) is True
    assert addressing_bot(FakeEvent("哈哈", group_id="g1",
                                    is_at_all=True)) is True
    assert addressing_bot(FakeEvent("接这句", group_id="g1",
                                    quote=FakeQuote(is_bot_quoted=True))) is True


def test_gate_decision_three_ways():
    assert gate_decision(None, True, True) == ("pass", None)
    assert gate_decision(0.5, False, True) == ("silent", None)   # 没冲 Bot 来
    assert gate_decision(0.5, True, True) == ("notify", 0.5)     # 回提示
    assert gate_decision(0.5, True, False) == ("silent", None)   # 冷却内静默


def test_parse_receivers():
    assert parse_receivers(["1", "2", "1", ""]) == ["1", "2"]
    assert parse_receivers("1,2;3\n4") == ["1", "2", "3", "4"]
    assert parse_receivers("") == []
    assert parse_receivers(None) == []


def test_render_complaint_and_ban():
    body = render_complaint("他又越界了", accused="某人", reason="骚扰",
                            evidence="聊天记录×3")
    assert "他又越界了" in body and "某人" in body and "骚扰" in body \
        and "聊天记录×3" in body
    minimal = render_complaint("说个事")
    assert "未说明" in minimal  # accused/reason 缺省补「未说明」
    ban = render_ban(1.5)
    assert "小时" in ban or "分钟" in ban
    assert format_hours(0.5) == "30分钟"
    assert format_hours(2.0) == "2小时"