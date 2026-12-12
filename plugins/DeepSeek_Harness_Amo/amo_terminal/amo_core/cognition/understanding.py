# -*- coding: utf-8 -*-
"""认知系统 · ③ 信息理解（2026-12-07，蓝图 B1「01 认知」）。

把感知文本解析成结构化线索：**人物 / 意图 / 事件 / 因果**。
当前是确定性规则层（分句+词表+句式），不调模型——对齐蓝图自主
循环原则「规则可决的不调模型」；模型理解可作为后续注入的
``model_hook``（本层不依赖它，hook 结果只作补充线索）。

产出（全部可溯源到原文分句，不造新事实）：

- ``persons``  认识的人名命中 + 他/她/你/我 代词指向
- ``intent``   question/request/share/complaint/greeting/...
- ``events``   「谁 做了什么了/过」候选（带原文分句）
- ``causes``   因为/所以/导致 类因果对（cause→effect 原文分句）
- ``topics``   话题锚点候选（回填给注意力层）

fail-open：解析失败返回空结构，不抛异常、不编造。
"""

from __future__ import annotations

import re

INTENT_QUESTION = "question"
INTENT_REQUEST = "request"
INTENT_SHARE = "share"
INTENT_COMPLAINT = "complaint"
INTENT_GREETING = "greeting"
INTENT_UNKNOWN = ""

_QUESTION_MARKS = ("？", "?", "吗", "呢", "什么", "怎么", "为什么", "多少",
                   "哪", "谁", "几点", "是不是", "有没有")
_REQUEST_WORDS = ("帮我", "能不能", "可不可以", "想要", "我想你", "来陪",
                  "陪陪", "给我", "帮我查", "提醒我")
_COMPLAINT_WORDS = ("烦", "累", "讨厌", "难受", "不想", "委屈", "生气",
                    "难过", "崩溃", "压力")
_GREETING_WORDS = ("早", "晚安", "在吗", "在么", "吃了吗", "你好", "哈喽")

_CAUSE_HEAD = ("因为", "由于", "原因是")
_EFFECT_HEAD = ("所以", "导致", "才会", "结果")

_EVENT_RE = re.compile(r"(?P<actor>我|你|他|她|[\u4e00-\u9fff]{2,4})"
                       r"(?P<verb>[\u4e00-\u9fff]{1,4}?)(?P<asm>了|过)")
_PRONOUNS = ("我", "你", "他", "她")

_SPLIT_RE = re.compile(r"[，。！？、；：\n｜,!?;:]")


def _clauses(text: str):
    parts = [c.strip() for c in _SPLIT_RE.split(str(text or "")) if c and c.strip()]
    return parts


def detect_persons(text: str, known_names=()):
    """认识的人名命中 + 代词指向。只标「文里出现了谁」，不猜身份。"""
    out = []
    body = str(text or "")
    for n in known_names or ():
        n = str(n or "").strip()
        if n and n in body:
            out.append({"name": n, "known": True})
    for pr in _PRONOUNS:
        if pr in body:
            out.append({"name": pr, "known": False, "pronoun": True})
    # 去重（人名优先于代词）
    seen, uniq = set(), []
    for row in out:
        key = row["name"]
        if key not in seen:
            seen.add(key)
            uniq.append(row)
    return uniq


def detect_intent(text: str) -> str:
    body = str(text or "")
    if any(w in body for w in _GREETING_WORDS) and len(body) <= 12:
        return INTENT_GREETING
    if any(m in body for m in _QUESTION_MARKS):
        return INTENT_QUESTION
    if any(w in body for w in _REQUEST_WORDS):
        return INTENT_REQUEST
    if any(w in body for w in _COMPLAINT_WORDS):
        return INTENT_COMPLAINT
    if re.search(r"(?:我[^，。！？]{0,8}(?:了|过))", body):
        return INTENT_SHARE
    return INTENT_UNKNOWN


def detect_events(text: str, known_names=()):
    """「谁+动作+了/过」候选事件；带原文分句，可回溯。"""
    out = []
    for clause in _clauses(text):
        for m in _EVENT_RE.finditer(clause):
            actor = m.group("actor")
            if actor in ("因为", "由于", "所以", "导致", "结果", "就是", "不过"):
                continue
            out.append({
                "actor": actor,
                "action": m.group("verb") + m.group("asm"),
                "clause": clause,
            })
    return out


def detect_causes(text: str):
    """因果对：含原因标记的分句 → 含结果标记的分句（就近配对）。"""
    causes = []
    clauses = _clauses(text)
    cause_buf = None
    for clause in clauses:
        has_cause = any(mk in clause for mk in _CAUSE_HEAD)
        has_effect = any(mk in clause for mk in _EFFECT_HEAD)
        if has_cause and has_effect:
            # 「因为下雨所以没去」这类同一分句里因果俱全
            causes.append({"cause": clause, "effect": clause})
            cause_buf = None
        elif has_cause:
            cause_buf = clause
        elif cause_buf is not None and has_effect:
            causes.append({"cause": cause_buf, "effect": clause})
            cause_buf = None
        elif has_effect:
            # 只见结果不见原因：也记下来（缺原因本身就是线索）
            causes.append({"cause": "", "effect": clause})
    return causes


def detect_topics(text: str, known_names=()):
    """话题锚点候选：去掉标点/代词后的实词片段（回填注意力层）。"""
    body = re.sub(r"[\W_]+", " ", str(text or ""))
    words = [w for w in body.split() if len(w) >= 2]
    out = []
    for w in words:
        if any(pr in w for pr in _PRONOUNS) and len(w) <= 3:
            continue
        if any(str(n) in w for n in known_names or () if n):
            continue
        out.append(w)
    return out[:6]


def understand(perception, *, known_names=()) -> dict:
    """解析一条感知记录 → 理解结果。perception 可为 dict 或纯文本。"""
    try:
        p = perception if isinstance(perception, dict) else {"text": perception}
        text = str(p.get("text") or "")
        payload = p.get("payload") if isinstance(p.get("payload"), dict) else {}
        names = list(known_names or ()) + [
            str(n) for n in (payload.get("known_names") or ()) if n]
        return {
            "persons": detect_persons(text, names),
            "intent": detect_intent(text),
            "events": detect_events(text, names),
            "causes": detect_causes(text),
            "topics": detect_topics(text, names),
            "source": str(p.get("source") or ""),
        }
    except Exception:
        return {"persons": [], "intent": INTENT_UNKNOWN, "events": [],
                "causes": [], "topics": [], "source": ""}


__all__ = [
    "INTENT_QUESTION", "INTENT_REQUEST", "INTENT_SHARE", "INTENT_COMPLAINT",
    "INTENT_GREETING", "INTENT_UNKNOWN",
    "detect_persons", "detect_intent", "detect_events", "detect_causes",
    "detect_topics", "understand",
]