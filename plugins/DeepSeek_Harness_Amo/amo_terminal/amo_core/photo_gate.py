# -*- coding: utf-8 -*-
"""深夜/睡觉时要不要给她拍照（2026-12-04）。

用户口径：「这点拍什么照啊」——凌晨 1 点他在私聊里要照片，她本来已经睡了，
不该再生成一张。这里只做一件事：判断「这会儿该不该拍」，两个入口共用。

放行的唯一例外：他明确表示就要一张（`就拍一张 / 就一张 / 非看不可 / 我不管 / 求你了`），
那就拍，免得她显得不近人情。
"""

from __future__ import annotations

#: 他非看不可的说法：命中就照拍。
INSIST_WORDS = (
    "就拍一张", "只拍一张", "拍一张就", "就一张", "就这一次", "最后一张",
    "非看不可", "非要看", "我不管", "必须拍", "求你了", "就要看",
)

#: 日程里出现这些就是躺下了。
SLEEP_WORDS = ("睡", "躺床", "床上", "被窝", "午睡", "刚醒", "赖床", "眯一会", "起夜")

#: 她自己嘴里说出这些＝此刻在睡/刚醒/午觉（2026-12-06 用户实测 bug：
#: 说「等我睡醒午觉再说」「我刚睡醒」却发一张睡着的照片——状态、话、照片必须一致）。
#: 词表刻意收紧：不用单字「睡」，避免「睡衣/睡裙/上班摸鱼」这类误伤正常拍照。
REPLY_SLEEP_WORDS = (
    "睡醒", "午觉", "午睡", "睡着", "睡了", "在睡", "睡下", "躺下", "躺床",
    "被窝", "刚醒", "赖床", "眯一会", "打盹", "去睡觉", "睡觉了", "入睡",
)


def _hit(text, words) -> bool:
    body = str(text or "")
    return any(word in body for word in words)


def sleep_photo_blocked(message_text="", sleeping=False, activity_text=""):
    """该不该拦下这次拍照；能拍返回空串，拦下返回原因。"""
    if _hit(message_text, INSIST_WORDS):
        return ""
    if bool(sleeping):
        return "她已经睡下了"
    if _hit(activity_text, SLEEP_WORDS):
        return "日程在睡觉"
    return ""


def reply_sleep_blocked(reply_text=""):
    """她这轮的话里说了在睡/刚醒/午觉 → 不能配照片（命中返回原因，否则空串）。

    「等我睡醒午觉再说」＝还在睡，拍照矛盾（睡觉怎么拍照）；
    「我刚睡醒」＝人是醒的，发睡着照更矛盾。两种都拦。
    """
    body = str(reply_text or "")
    if not body.strip():
        return ""
    if _hit(body, REPLY_SLEEP_WORDS):
        return "她刚说了睡觉/刚醒的话"
    return ""


__all__ = ["INSIST_WORDS", "SLEEP_WORDS", "REPLY_SLEEP_WORDS",
           "sleep_photo_blocked", "reply_sleep_blocked"]
