# -*- coding: utf-8 -*-
"""括号旁白/括号动作的出口判定（2026-12-01）。

事故：群里被 @「你好」，她发出
    （他在跟别人打招呼呢，我就不插话了） (๑•̀ㅂ•́)و✧
模型把「这轮说不说话」的决定写成括号旁白当正文发了。

判据：整行没有括号外的中文时，括号里讲的是「他跟别人…、我不插话」→ 旁白丢；
括号里只剩 ≤6 个中文字 → 动作括号丢；其余整句括号放行（别把她变哑）。
括号外还有中文（「（笑）好嘛我错了」）一律不碰。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from text_clean import strip_meta_monologue  # noqa: E402


def test_paren_narration_is_dropped():
    text, hits = strip_meta_monologue("（他在跟别人打招呼呢，我就不插话了） (๑•̀ㅂ•́)و✧")
    assert text == ""
    assert "括号旁白" in hits


def test_paren_narration_prefix_keeps_the_real_words():
    text, hits = strip_meta_monologue("（他在跟别人打招呼呢，我就不插话了）行吧")
    assert text == "行吧"
    assert "括号旁白" in hits


def test_short_paren_action_is_dropped():
    text, hits = strip_meta_monologue("(๑•̀ㅂ•́)و✧")
    assert text == ""
    assert "括号动作" in hits


def test_paren_with_words_outside_is_untouched():
    src = "（笑）好嘛我错了"
    text, hits = strip_meta_monologue(src)
    assert text == src
    assert hits == []


def test_full_sentence_in_parens_is_not_eaten():
    src = "（真懈那张赛博猫娘就是现成的大佬）"
    text, hits = strip_meta_monologue(src)
    assert text == src
    assert hits == []


def test_normal_reply_is_untouched():
    src = "他说他妈在住院，我先不问"
    text, hits = strip_meta_monologue(src)
    assert text == src
    assert hits == []


def test_paren_address_judgement_is_dropped():
    # 2026-12-01 14:29 群里实发：（清风在回追的话，不是问我）
    text, hits = strip_meta_monologue("（清风在回追的话，不是问我）")
    assert text == ""
    assert "括号旁白" in hits


def test_paren_self_state_is_dropped():
    # 2026-12-01 12:43 群里实发：（继续吃饭，没太当回事）
    text, hits = strip_meta_monologue("（继续吃饭，没太当回事）")
    assert text == ""
    assert "括号旁白" in hits


def test_paren_with_second_person_is_kept():
    src = "（你们俩先聊着，我去弄点吃的）"
    text, hits = strip_meta_monologue(src)
    assert text == src
    assert hits == []


def test_bare_address_judgement_is_dropped():
    # 2026-12-01 17:24 群里实发：他在跟小叽说话，不是在叫我
    text, hits = strip_meta_monologue("他在跟小叽说话，不是在叫我")
    assert text == ""
    assert "旁观判定" in hits


def test_bare_talk_without_notme_is_kept():
    src = "他在跟小叽说话"
    text, hits = strip_meta_monologue(src)
    assert text == src
    assert hits == []


def test_no_reply_declaration_is_dropped():
    # 2026-12-04 00:29 群里实发：她把「这轮不接」说成了正文
    text, hits = strip_meta_monologue("我正在睡觉，不回应这条。")
    assert text == ""
    assert "不回宣言" in hits


def test_no_reply_with_second_person_is_kept():
    src = "你别回这条消息了"
    text, hits = strip_meta_monologue(src)
    assert text == src
    assert hits == []


def test_go_home_is_not_mistaken_for_no_reply():
    src = "太晚了我就不回去了"
    text, hits = strip_meta_monologue(src)
    assert text == src
    assert hits == []
