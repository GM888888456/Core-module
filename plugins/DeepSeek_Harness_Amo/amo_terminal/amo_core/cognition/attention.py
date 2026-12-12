# -*- coding: utf-8 -*-
"""认知系统 · ② 注意力分配（2026-12-07，蓝图 B1「01 认知」）。

蓝图现状：「检索/知识/幻觉闸强，缺元认知标注与**注意力模型**」。
注意力层决定「什么值得关注」：每条感知进来先打分，分成三档——

    FOCUS      值得进入理解/推理（甚至触发判断）
    BACKGROUND 记一笔，暂不深处理
    IGNORE     刷屏/重复，不进任何后续管线

打分沿用 ``group_attention.py`` 的口径：**只用硬信号，不调模型**。
权重表 ``ATTENTION`` 是纯数据，改权重不改代码逻辑：

- direct_address   被点名/@/回复她/恋人说话（最强信号）
- topic_anchor     与当前话题锚点重合（她在聊的事还在延续）
- emotional        带明显情绪价（强情绪的事值得关注）
- schedule_urgency 日程/提醒/截止逼近
- novelty          新话题/新人物（锚点里没有）
- repetition_decay 同样内容反复出现 → 减分（潜水态刷屏不越积越重要）

同一输入两次打分结果一致（确定性，无随机分量——对齐平台「情绪无随机
分量」原则）。fail-open：任何异常给 BACKGROUND，不抛。
"""

from __future__ import annotations

import re

LEVEL_FOCUS = "focus"
LEVEL_BACKGROUND = "background"
LEVEL_IGNORE = "ignore"

#: 权重表（纯数据）：正分=加分项，负分=减分项。
ATTENTION = {
    "direct_address": 0.45,   # @她/叫名字/回复她/恋人说话
    "topic_anchor": 0.20,     # 与话题锚点重合
    "emotional": 0.15,        # 明显情绪价
    "schedule_urgency": 0.15, # 日程逼近/提醒
    "novelty": 0.10,          # 新话题/新人物
    "repetition_decay": -0.25,  # 重复内容衰减（每项乘重复次数-1）
}

#: 感知类型基线：用户的话至少值得「听一句」（background），
#: 日程天然比普通对话更值得关注；刷屏重复靠 decay 压下去。
BASELINE = {
    "dialogue": 0.15,
    "schedule": 0.30,
    "environment": 0.05,
    "system": 0.0,
}

THRESHOLD_FOCUS = 0.55
#: background 阈值 = dialogue 基线：普通对话至少进 background，
#: 重复一次（decay -0.25）即跌到 ignore。
THRESHOLD_BACKGROUND = 0.15

#: 硬信号词（对齐 group_attention：@/叫名字/回复/恋人说话才开窗）。
_AT_RE = re.compile(r"[@＠]")
_HIM_SPEAK = ("他说", "她说", "恋人", "老公", "主人")
_EMOTION_WORDS = ("开心", "难过", "生气", "烦", "累", "想", "喜欢", "讨厌",
                  "难过", "委屈", "兴奋", "害怕", "担心", "哭", "笑死")
_URGENT_WORDS = ("提醒", "截止", "马上", "立刻", "别忘了", "快点", "要迟到了")
_SPLIT_RE = re.compile(r"[，。！？、；：\n｜,!?;:]")

_NAME_RE_CACHE: dict = {}


def _name_hit(text: str, names) -> bool:
    for n in names or ():
        n = str(n or "").strip()
        if n and n in text:
            return True
    return False


def _bigrams(text: str):
    t = re.sub(r"\s+", "", str(text or ""))
    return {t[i:i + 2] for i in range(len(t) - 1)} if len(t) > 1 else {t} if t else set()


def score(perception, *, focus_topics=(), known_names=(), recent_texts=(),
          now=None) -> dict:
    """给一条感知打注意力分。

    ``focus_topics``  当前话题锚点（引擎维护，理解层回填）
    ``known_names``   认识的人（点名信号用）
    ``recent_texts``  最近处理过的感知文本（重复衰减用）
    返回 {score, level, reasons[], signals{}}；reasons 可解释。
    """
    try:
        p = perception if isinstance(perception, dict) else {}
        text = str(p.get("text") or "")
        payload = p.get("payload") if isinstance(p.get("payload"), dict) else {}
        kind = str(p.get("kind") or "")
        signals = {}
        reasons = []
        total = float(BASELINE.get(kind, 0.0))
        if total:
            reasons.append("baseline:%s" % kind)

        # --- direct_address：@/点名/回复/恋人说话 -------------------------
        direct = bool(_AT_RE.search(text)) or _name_hit(text, known_names) \
            or bool(payload.get("reply_to")) or bool(payload.get("mentioned"))
        him = any(w in text for w in _HIM_SPEAK) or bool(payload.get("from_him"))
        if direct or him:
            signals["direct_address"] = True
            total += ATTENTION["direct_address"]
            reasons.append("direct_address" if direct else "him_speaking")

        # --- schedule_urgency ----------------------------------------------
        urgent = kind == "schedule" or any(w in text for w in _URGENT_WORDS) \
            or bool(payload.get("urgent"))
        if urgent:
            signals["schedule_urgency"] = True
            total += ATTENTION["schedule_urgency"]
            reasons.append("schedule_urgency")

        # --- emotional ------------------------------------------------------
        valence = payload.get("valence")
        emo = (valence is not None and abs(float(valence)) >= 0.5) \
            or any(w in text for w in _EMOTION_WORDS)
        if emo:
            signals["emotional"] = True
            total += ATTENTION["emotional"]
            reasons.append("emotional")

        # --- topic_anchor / novelty ------------------------------------------
        grams = _bigrams(text)
        anchors = {str(t) for t in focus_topics or () if t}
        anchor_hit = any(a and a in text for a in anchors) or bool(grams & anchors)
        if anchors and anchor_hit:
            signals["topic_anchor"] = True
            total += ATTENTION["topic_anchor"]
            reasons.append("topic_anchor")
        elif text and anchors:
            signals["novelty"] = True
            total += ATTENTION["novelty"]
            reasons.append("novelty")

        # --- repetition_decay：和最近处理过的内容重复 ------------------------
        dup = 0
        for prev in recent_texts or ():
            pg = _bigrams(str(prev))
            if grams and pg and len(grams & pg) / max(1, len(grams)) >= 0.6:
                dup += 1
        if dup:
            signals["repetition"] = dup
            total += ATTENTION["repetition_decay"] * dup
            reasons.append("repeated_x%d" % dup)

        # --- 环境/系统兜底：无信号的事件类默认 BACKGROUND ---------------------
        if not reasons and kind in ("environment", "system"):
            total = max(total, 0.0)

        level = (LEVEL_FOCUS if total >= THRESHOLD_FOCUS
                 else LEVEL_BACKGROUND if total >= THRESHOLD_BACKGROUND
                 else LEVEL_IGNORE)
        return {"score": round(total, 3), "level": level,
                "reasons": reasons, "signals": signals}
    except Exception:
        return {"score": 0.0, "level": LEVEL_BACKGROUND,
                "reasons": ["fail_open"], "signals": {}}


__all__ = [
    "LEVEL_FOCUS", "LEVEL_BACKGROUND", "LEVEL_IGNORE", "ATTENTION",
    "THRESHOLD_FOCUS", "THRESHOLD_BACKGROUND", "score",
]