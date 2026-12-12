
def strip_action_library_leak(text: str) -> str:
    """剥除混在回复中的内部接话动作库泄漏行或模板"""
    if not text:
        return ""
    lines = text.split("\n")
    cleaned = []
    pat_template = re.compile(r"^(?:半信半疑|吃瓜追问|追问细节|接软的|起哄|跟着骂|撒娇)\s*[（(][^）)]*[）)]\s*$", re.I)
    pat_label = re.compile(r"^\s*【?\s*(?:接话动作|吃瓜追问|追问细节|半信半疑|接软的|起哄|跟着骂|撒娇)\s*】?\s*$", re.I)
    pat_rule = re.compile(r"(?:【接话动作】|·\s*他[^\n\r]+→|回之前先挑一个动作)", re.I)
    for line in lines:
        l_str = line.strip()
        if pat_template.match(l_str) or pat_label.match(l_str) or pat_rule.search(l_str):
            continue
        cleaned.append(line)
    return "\n".join(cleaned).strip()

import re
import sqlite3
import threading
import time
import uuid
from datetime import date, datetime, timedelta, timezone

try:
    from astrbot.api import logger
except Exception:  # pragma: no cover
    import logging

    logger = logging.getLogger("amo_terminal")

from .deps import *  # noqa: F401,F403  用到：json, re, strip_pseudo_tags
__all__ = [
    "POS_WORDS",
    "NEG_WORDS",
    "ANGRY_WORDS",
    "SAD_WORDS",
    "AFFECTION_WORDS",
    "INSULT_WORDS",
    "truncate",
    "has_question",
    "sentiment",
    "_WORD_RE",
    "_CJK_RE",
    "tokens",
    "overlap",
    "json_extract_list",
    "json_extract",
    "CHAT_FORMAT_NOISE",
    "strip_chat_format",
    "clean_reply",
    "strip_invisible",
]

POS_WORDS = ("开心", "高兴", "哈哈", "笑死", "好耶", "喜欢", "爱你", "可爱", "棒", "不错",
             "太好了", "谢谢", "嘿嘿", "嘻嘻", "么么", "抱抱", "亲亲", "好吃", "好看")
NEG_WORDS = ("难过", "伤心", "哭", "烦", "累", "讨厌", "滚", "闭嘴", "无语", "失望",
             "委屈", "孤单", "想死", "崩溃", "气死", "不开心")
ANGRY_WORDS = ("滚", "闭嘴", "傻", "废物", "烦死", "气死", "去死", "恶心", "别烦", "有病")
SAD_WORDS = ("难过", "伤心", "想哭", "委屈", "孤单", "没人", "算了", "失望", "哭")
AFFECTION_WORDS = ("喜欢", "爱你", "想你", "抱抱", "亲亲", "贴贴", "宝贝", "老婆", "宝宝", "么么")
INSULT_WORDS = ("傻逼", "智障", "废物", "垃圾", "去死", "恶心", "滚")
def truncate(text, limit=120):
    text = str(text or "").replace("\n", " ").strip()
    if len(text) <= limit:
        return text
    return text[:limit] + "…"
def has_question(text):
    if "?" in text or "？" in text:
        return True
    return any(word in text for word in (
        "吗", "呢", "怎么", "为什么", "啥", "什么", "哪", "多少", "几",
        "是不是", "能不能", "可不可以", "如何", "几点", "谁",
    ))
def sentiment(text):
    text = text or ""
    pos = sum(1 for word in POS_WORDS if word in text)
    neg = sum(1 for word in NEG_WORDS if word in text)
    angry = sum(1 for word in ANGRY_WORDS if word in text)
    sad = sum(1 for word in SAD_WORDS if word in text)
    aff = sum(1 for word in AFFECTION_WORDS if word in text)
    total = pos + neg
    score = 0.0 if total == 0 else (pos - neg) / float(total)
    return {
        "pos": pos, "neg": neg, "angry": angry, "sad": sad,
        "aff": aff, "insult": any(w in text for w in INSULT_WORDS),
        "score": score,
    }
_WORD_RE = re.compile(r"[a-zA-Z0-9_]{2,}")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")
def tokens(text):
    text = (text or "").lower()
    out = set()
    for word in _WORD_RE.findall(text):
        out.add(word)
    for run in _CJK_RE.findall(text):
        if len(run) == 1:
            out.add(run)
        for i in range(len(run) - 1):
            out.add(run[i:i + 2])
        for i in range(len(run) - 2):
            out.add(run[i:i + 3])
    return out
def overlap(a, b):
    if not a or not b:
        return 0.0
    return len(a & b) / float(max(1, min(len(a), len(b))))
def json_extract_list(text):
    """给“要一个数组”的场景用：json_extract 会先匹配 "{"，
    遇到 `[{...},{...}]` 只返回第一个对象，导致 extract_facts 永远拿到 dict → 返回 []。
    """
    if not text:
        return []
    raw = str(text).strip()
    raw = re.sub(r"^```(?:json)?\s*", "", raw)
    raw = re.sub(r"\s*```$", "", raw)
    start, end = raw.find("["), raw.rfind("]")
    if start >= 0 and end > start:
        chunk = re.sub(r",\s*([}\]])", r"\1", raw[start:end + 1])
        try:
            data = json.loads(chunk)
            if isinstance(data, list):
                return data
        except Exception:
            pass
    data = json_extract(text)
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        return [data]
    return []
def json_extract(text):
    if not text:
        return None
    raw = str(text).strip()
    raw = re.sub(r"^```(?:json)?\s*", "", raw)
    raw = re.sub(r"\s*```$", "", raw)
    for opener, closer in (("{", "}"), ("[", "]")):
        start = raw.find(opener)
        if start < 0:
            continue
        depth = 0
        in_string = False
        escaped = False
        for index in range(start, len(raw)):
            char = raw[index]
            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    in_string = False
                continue
            if char == '"':
                in_string = True
            elif char == opener:
                depth += 1
            elif char == closer:
                depth -= 1
                if depth == 0:
                    chunk = raw[start:index + 1]
                    chunk = re.sub(r",\s*([}\]])", r"\1", chunk)
                    try:
                        return json.loads(chunk)
                    except Exception:
                        break
    return None
CHAT_FORMAT_NOISE = re.compile(
    r"@\s*([^\s（(]+)\s*[（(]\s*QQ\s*[:：]?\s*\d+\s*[）)]"
    r"|[（(]\s*QQ\s*[:：]?\s*\d+\s*[）)]"
    r"|\bQQ\s*[:：]?\s*\d{4,}\b"
    r"|@\s*([^\s，。！？!?、；;：:]+)",
    re.I,
)
def _chat_noise_repl(match):
    """@昵称(QQ:123) → 只留昵称；裸「@名字」原样保留。

    2026-12-03（用户截图「发广告还我，烦死了」）：以前这里把「@」一起吃掉了，
    「发广告还@我」变成「发广告还我」；更要紧的是出口把 @名字 换成真艾特的那一步
    （misc._chain_from_text）永远收不到「@」，她点名的艾特整个失效。
    """
    bare = match.group(2)
    if bare:
        return "@" + bare
    return (match.group(1) or "").strip()


def strip_chat_format(text):
    """去掉模型复述的 QQ 号等后台格式，保留自然称呼与「@名字」。"""
    value = str(text or "")
    value = CHAT_FORMAT_NOISE.sub(_chat_noise_repl, value)
    value = re.sub(r"[（(]\s*[）)]", "", value)
    value = re.sub(r"[ \t]{2,}", " ", value)
    return value.strip()
_INVISIBLE_RE = re.compile("[\u200b-\u200f\u2060\ufeff\u00ad\u180e]")


def strip_invisible(text: str) -> str:
    """剔掉零宽字符（U+200B~200F / U+2060 / U+FEFF / 软连字符）。

    2026-12-02：模型偶尔整条只吐一串零宽字符，QQ 里显示成一个空白气泡。
    Python 的 ``strip()`` 不认这些字符（``'\u200b'.isspace()`` 是 False），
    所以必须在出口单独剔，剔空了当空消息不发。
    """
    if not text:
        return ""
    return _INVISIBLE_RE.sub("", str(text))


def clean_reply(text, limit=300):
    if not text:
        return ""
    text = strip_invisible(text)
    text = strip_action_library_leak(str(text).strip())
    text = strip_chat_format(text)
    text = strip_pseudo_tags(text)
    text = re.sub(r"^(?:Amo|amo|核心|我|助手|assistant|AI|机器人)\s*[:：]\s*", "", text)
    if len(text) >= 2 and text[0] in "\"'“‘" and text[-1] in "\"'”’":
        text = text[1:-1]
    text = text.replace("\r", "")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()[:limit]
