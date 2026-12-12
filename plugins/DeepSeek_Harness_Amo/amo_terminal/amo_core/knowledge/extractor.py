# -*- coding: utf-8 -*-
"""取料与清洗：把「一条材料」变成知识候选。

P3 的定位很重要：**这里不重新抽取聊天**。现有链路（``extract_facts`` /
``extract_state_changes``）已经把聊天提炼成短句，我们只是接手它的输出，
做清洗、拆分和长度控制；模型调用只在 P5 之后「规则拿不准」时才可选开启。

``extract_with_llm`` 是给将来的网页/文档研究用的（call 由调用方注入），
带有限重试，sleep 可注入以便测试。
"""

from __future__ import annotations

import re

__all__ = ["MAX_CHARS", "MIN_CHARS", "extract_with_llm", "from_fact", "normalize",
           "split_sentences"]

#: 一条知识正文的上限：太长的不进库（P2 的摘要/正文都是按短知识设计的）
MAX_CHARS = 600
#: 低于这个长度的短句不当作知识（"好的""在吗"）
MIN_CHARS = 8

_ZERO_WIDTH = dict.fromkeys(map(ord, "\u200b\u200c\u200d\ufeff\u2060"), None)
_SPACES = re.compile(r"[ \t\u3000]+")
_SENTENCE = re.compile(r"(?<=[。！？!?；;])\s*|\n+")


def normalize(text: str) -> str:
    """去零宽字符、折空白、去首尾引号。"""
    body = str(text or "").translate(_ZERO_WIDTH)
    body = body.replace("\r\n", "\n").replace("\r", "\n")
    body = _SPACES.sub(" ", body)
    body = re.sub(r"\n{2,}", "\n", body).strip()
    return body.strip(" \t\"'“”‘’")


def split_sentences(text: str, *, min_chars: int = MIN_CHARS, max_chars: int = MAX_CHARS) -> list:
    """把一段文字拆成候选句；过短的丢掉，过长的截断。"""
    body = normalize(text)
    if not body:
        return []
    parts = [_SPACES.sub(" ", part).strip() for part in _SENTENCE.split(body)]
    out = []
    for part in parts:
        if len(part) < int(min_chars):
            continue
        out.append(part[:int(max_chars)])
    return out


def from_fact(fact, *, max_chars: int = MAX_CHARS) -> dict:
    """接住现有 ``extract_facts`` 的输出：``{"content","kind","tier"}``。"""
    if isinstance(fact, str):
        content, kind = fact, "fact"
    else:
        content = str((fact or {}).get("content") or "")
        kind = str((fact or {}).get("kind") or "fact")
    return {"content": normalize(content)[:int(max_chars)], "kind": kind}


def extract_with_llm(call, text: str, *, retries: int = 2, sleep=None,
                     min_chars: int = MIN_CHARS) -> list:
    """用外部注入的 ``call(text) -> list[dict]`` 抽取，失败有限重试。

    注意：默认没有任何调用方会走这里（P3 不新增模型调用）。它在这儿是为了
    P5 的网页/文档研究链路，以及让「失败重试」这件事可测。
    """
    import time as _time

    body = normalize(text)
    if not body:
        return []
    attempts = max(0, int(retries)) + 1
    for index in range(attempts):
        try:
            raw = call(body)
        except Exception:
            if index + 1 >= attempts:
                raise
            if sleep is not None:
                sleep(0.0)
            else:  # pragma: no cover - 真实路径才会睡
                _time.sleep(0.2)
            continue
        items = []
        for item in raw or ():
            candidate = from_fact(item)
            if len(candidate["content"]) >= int(min_chars):
                items.append(candidate)
        return items
    return []
