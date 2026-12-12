# -*- coding: utf-8 -*-
"""群聊听众闸门（A001–A007 的底座，2026-12-02）。

现在群聊是「每条消息都进主模型，由她写 SPEAK 1/0 自决」。好处是她自己拿主意，
代价是别人之间的闲聊也要花一次主模型调用。这个模块先把「这条到底是不是冲她
来的」按规则算一遍——**纯函数、不调模型、不碰状态**：

    to_me        @ 她 / 回她 / 叫她名字 / 她刚被点名 → 给她
    not_for_me   明确 @ 了别人 → 别人在聊，她不接
    ambient      其余群聊 → 气氛；给不给主模型由调用方（配置）决定

**没有接线**：现网仍然 agent-decides，行为一个字没变。要切换成「先闸门再 LLM」，
在 ``on_message`` 里先调 ``judge(...)``：``not_for_me`` 就 ``should_call_llm(True)``
跳过这一条，``ambient`` 按配置放行。那是产品决定，代码先备好。

设计口径：
- 宁可判 ambient，不轻易判 not_for_me：漏接他的风险比多花一次 token 大；
- 判 to_me 的只有硬信号（@、回复、名字），不做「听起来像在问她」这种猜测；
- 不读人设、不读记忆，输入全部由调用方给。
"""

from __future__ import annotations

import re
from typing import Any

TO_ME = "to_me"
AMBIENT = "ambient"
NOT_FOR_ME = "not_for_me"

#: 问句结尾：判断「这条是在问人」
QUESTION_RE = re.compile(r"(?:[？?]|吗|呢|怎么|为什么|多少|几点|哪[个里儿]|是不是|有没有)\s*$")

#: 这些词说明是「叫她」而不是随便提到名字
SUMMON_WORDS = ("叫", "喊", "找", "问", "看看", "过来", "在吗", "在不在")


def _text(value) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def is_question(text: str) -> bool:
    """这句是不是在问人（不必准，只要别把陈述句当问句）。"""
    body = _text(text)
    if not body:
        return False
    return bool(QUESTION_RE.search(body))


def mentions_name(text: str, names) -> bool:
    """正文里有没有叫到她的名字（名字至少两个字，避免「墨」这种单字误判）。"""
    body = _text(text)
    if not body:
        return False
    for name in names or []:
        value = _text(name)
        if len(value) >= 2 and value in body:
            return True
    return False


def judge(text: str, *, mentions_me: bool = False, replies_to_me: bool = False,
          targets_other: bool = False, names=None, is_laughter: bool = False) -> dict[str, Any]:
    """判定这条群消息的听众。返回 ``{verdict, score, reason}``。

    参数都由调用方给（event/上下文里现成的），这里不做任何 IO。
    """
    body = _text(text)

    if mentions_me:
        return {"verdict": TO_ME, "score": 1.0, "reason": "@了她"}
    if replies_to_me:
        return {"verdict": TO_ME, "score": 0.95, "reason": "回复的是她"}
    if mentions_name(body, names):
        return {"verdict": TO_ME, "score": 0.9, "reason": "叫了她的名字"}
    if targets_other:
        return {"verdict": NOT_FOR_ME, "score": 0.1,
                "reason": "@ 的是别人"}
    if not body:
        return {"verdict": AMBIENT, "score": 0.2, "reason": "空消息"}
    if is_laughter:
        # 「哈哈哈哈」这种是回应上文的情绪，不是找她
        return {"verdict": AMBIENT, "score": 0.15, "reason": "只是在笑"}
    if is_question(body):
        # 没有对象的问句可能是问谁呢——算气氛，别抢答也别删
        return {"verdict": AMBIENT, "score": 0.5, "reason": "没指向的问句"}
    return {"verdict": AMBIENT, "score": 0.3, "reason": "群里的闲聊"}


def should_call_llm(verdict: str, ambient: bool = True) -> bool:
    """闸门结论 → 要不要请主模型。

    ``ambient=True`` 保持现在的行为（气氛消息也进主模型，由她自己决定说不说）；
    想省 token 就传 ``ambient=False``，只让冲她来的消息进主模型。
    """
    if verdict == TO_ME:
        return True
    if verdict == NOT_FOR_ME:
        return False
    return bool(ambient)


def summarise(verdicts) -> dict[str, int]:
    """一批判定的分布（面板/日志用）：{"to_me": 3, "ambient": 40, ...}。"""
    out: dict[str, int] = {}
    for item in verdicts or []:
        key = str((item or {}).get("verdict") or AMBIENT)
        out[key] = out.get(key, 0) + 1
    return out


__all__ = ["TO_ME", "AMBIENT", "NOT_FOR_ME", "QUESTION_RE", "SUMMON_WORDS",
           "is_question", "mentions_name", "judge", "should_call_llm", "summarise"]
