# -*- coding: utf-8 -*-
"""reply_merge 挖矿逻辑单测（合并窗口 / ambient / 孤儿收编 / 决策标记）。"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from reply_merge import (  # noqa: E402
    AMBIENT_LIMIT,
    MergeWindow,
    claim_orphans,
    format_thought_trajectory,
    merge_key,
    parse_decision,
    render_window,
)


def test_merge_key_is_per_sender_per_session():
    assert merge_key("g1", "u1") != merge_key("g1", "u2")
    assert merge_key("g1", "u1") != merge_key("g2", "u1")
    assert merge_key("g1", "u1") == merge_key("g1", "u1")


def test_window_merges_followups_in_order():
    w = MergeWindow(6.0, 14.0, first_message="在吗", leader_order=(2, 0, 0))
    w.donate((3, 0, 0), "我刚下班")
    w.donate((4, 0, 0), "你呢")
    assert w.unseen == 2
    msgs = w.all_messages()
    assert [m.lines[0] for m in msgs] == ["- 在吗", "- 我刚下班", "- 你呢"]


def test_ambient_does_not_extend_window():
    w = MergeWindow(6.0, 14.0, first_message="在吗")
    before = w.last_activity
    w.add_ambient((1, 0, 0), "群友甲", "这边这边")
    assert w.unseen == 0
    assert w.last_activity == before  # 旁聊不续期
    assert w.ambient_lines() == ["- 群友（群友甲）：这边这边"]


def test_ambient_capped():
    w = MergeWindow(6.0, 14.0)
    for i in range(AMBIENT_LIMIT + 5):
        w.add_ambient((i, 0, 0), "甲", "话%d" % i)
    assert len(w.ambient) == AMBIENT_LIMIT
    assert w.ambient[-1][2] == "话%d" % (AMBIENT_LIMIT + 4)


def test_take_messages_rescues_without_double_answer():
    w = MergeWindow(6.0, 14.0, first_message="在吗")
    w.donate((3, 0, 0), "在呢")
    moved = w.take_messages()
    assert w.rescued is True
    assert w.unseen == 0 and not w.buffer and not w.first_message
    assert len(moved) == 2  # 内容被搬走，旧窗口答不了第二遍
    assert not any(m.has_content() for m in w.all_messages())


def test_attachment_placeholder_folded():
    w = MergeWindow(6.0, 14.0)
    w.donate((1, 0, 0), "", extras=("语音消息",))
    assert w.buffer[0].lines == ["- [语音消息]"]


def test_render_window_includes_ambient():
    w = MergeWindow(6.0, 14.0, first_message="在吗")
    w.donate((1, 0, 0), "在呢")
    w.add_ambient((0, 1, 0), "乙", "插一句")
    text = render_window(w)
    assert "- 在吗" in text and "- 在呢" in text and "群友（乙）" in text


def test_parse_decision_reply_wait_ignore():
    assert parse_decision("想回 <<reply>>")[0] == "reply"
    action, wait, _ = parse_decision("再等等 <<wait 12>>")
    assert action == "wait" and wait == 12.0
    action, wait, reaction = parse_decision("不理 <<ignore>>")
    assert action == "ignore"
    # 无标记 / 垃圾输入：失败即等，不替模型乱回
    assert parse_decision("乱七八糟")[0] == "wait"
    assert parse_decision(None)[0] == "wait"


def test_parse_decision_ignore_reaction_whitelist():
    _, _, reaction = parse_decision("不好玩 <<ignore:鼓掌>>")
    assert reaction == "鼓掌"
    # ok 归一成 OK；白名单外的标签丢掉
    assert parse_decision("x <<ignore:ok>>")[2] == "OK"
    assert parse_decision("x <<ignore:菜刀>>")[2] == "菜刀"
    assert parse_decision("x <<ignore:核弹>>")[2] == ""


def test_parse_decision_wait_bounds():
    # reply 带非法 wait（0/超大）回落到默认安静期
    assert parse_decision("r <<reply>>", default_wait=8.0)[1] == 8.0
    assert parse_decision("r <<reply 99999>>", default_wait=8.0)[1] == 8.0


def test_format_thought_trajectory_dedup_and_arrow():
    assert format_thought_trajectory(["a", "a", "b"]) == "a\n→ b"
    assert format_thought_trajectory(["", "  ", "只有这个"]) == "只有这个"
    assert format_thought_trajectory([]) == ""


def test_claim_orphans_grace_and_max_age():
    now = time.monotonic()
    fresh = MergeWindow(6.0, 14.0, first_message="a")
    fresh.started_at = now - 1.0          # 宽限期内
    old = MergeWindow(6.0, 14.0, first_message="b")
    old.started_at = now - 700.0          # 超过 max_age
    stale = MergeWindow(6.0, 14.0, first_message="c")
    stale.started_at = now - 30.0         # 宽限期外、未 rescued、有 unseen
    stale.unseen = 2
    pending = {"k1": fresh, "k2": old, "k3": stale}
    orphans, dropped = claim_orphans(pending, now=now)
    assert "k3" in orphans
    assert "k2" in dropped
    assert "k1" not in orphans  # 宽限期内不动


def test_window_expiry():
    w = MergeWindow(0.05, 0.1, first_message="x")
    assert not w.is_expired()
    time.sleep(0.12)
    assert w.is_expired()