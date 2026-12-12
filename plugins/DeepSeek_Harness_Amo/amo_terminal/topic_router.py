# -*- coding: utf-8 -*-
"""话题路由 / 切换判定（挖矿自 astrbot_plugin_topic_router，2026-12-06）。

「这句是接着刚才聊，还是翻篇了？」——零成本启发式先判，拿不准才问模型。
核心原则是**不对称**：判「延续」错了只是少切一次，代价为零；判「新话题」
错了会把用户正在聊的上下文切走（用户觉得机器人失忆），代价最大。所以：

  · similarity()：字符 2-gram Jaccard，normalize 后比较（去空白/标点/数字折叠）；
  · compose_similarity()：新消息同时和「话题名 + 话题摘要 + 上一条用户消息」比，
    取最大值——只跟话题名比会漏「同一件事换个说法」，只跟上一条比会被寒暄干扰；
  · heuristic()：高相似直接延续、极低相似直接新话题；时间间隔只是弱证据，
    **不**凭时间硬切，只触发一次模型咨询；
  · combine()：模型与启发式合并。模型说新话题但启发式反对且模型置信 <0.8 →
    一律按延续；模型说延续 → 相信它（字面不重叠但语义承接正是模型强项）；
    模型不可用 → 失败即延续；
  · derive_label()：模型没参与时也要给话题一个名字，否则状态里话题永远为空，
    下一轮又判新话题，形成每轮翻篇的雪崩；
  · make_hint()：判定为新话题时注入主模型的事实提示（不要复述本条）。

纯逻辑、不 import astrbot；TopicStore 提供内存版状态（持久化由调用方接 amo_db）。
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass

VERDICT_CONTINUE = "continue"
VERDICT_NEW_TOPIC = "new_topic"

_PUNCT_RE = re.compile(r"[\s\W]+", re.UNICODE)
_WS_RE = re.compile(r"\s+")
_DIGIT_RE = re.compile(r"\d+")

# 启发式默认阈值（调用方可按会话调）
SIM_CONTINUE = 0.5      # 相似度到这个线 → 直接判延续
SIM_NEW_TOPIC = 0.12    # 相似度低到这个线 → 直接判新话题
TIME_GAP_MINUTES = 45   # 超过这个间隔只触发模型咨询，不直接定性
MIN_MESSAGE_LENGTH = 6  # 参与判定的最短长度
SHORT_MESSAGE_LENGTH = 25  # 多短算「追问短句」（单凭字面不判新话题）


@dataclass
class HeuristicResult:
    verdict: str
    confidence: float
    similarity: float = 0.0
    needs_llm: bool = False
    reason: str = ""


@dataclass
class Verdict:
    verdict: str
    confidence: float
    source: str = "heuristic"   # heuristic | llm
    similarity: float = 0.0
    reason: str = ""
    topic_label: str = ""
    topic_summary: str = ""

    @property
    def is_new_topic(self):
        return self.verdict == VERDICT_NEW_TOPIC


@dataclass
class TopicState:
    """一个会话的当前话题档案。"""

    label: str = ""
    summary: str = ""
    last_user_text: str = ""
    last_ts: float = 0.0
    llm_checks_last_hour: int = 0
    hour_mark: float = 0.0

    def to_dict(self):
        return {
            "label": self.label,
            "summary": self.summary,
            "last_user_text": self.last_user_text,
            "last_ts": self.last_ts,
            "llm_checks_last_hour": self.llm_checks_last_hour,
            "hour_mark": self.hour_mark,
        }

    @classmethod
    def from_dict(cls, raw):
        raw = raw or {}
        return cls(
            label=str(raw.get("label") or ""),
            summary=str(raw.get("summary") or ""),
            last_user_text=str(raw.get("last_user_text") or ""),
            last_ts=float(raw.get("last_ts") or 0.0),
            llm_checks_last_hour=int(raw.get("llm_checks_last_hour") or 0),
            hour_mark=float(raw.get("hour_mark") or 0.0),
        )


def normalize(text):
    """压成便于比较的形式：去空白、去标点、数字折叠成 0。"""
    cleaned = _PUNCT_RE.sub("", _WS_RE.sub("", text or "").lower())
    return _DIGIT_RE.sub("0", cleaned)


def bigrams(text):
    """字符 2-gram 集合；长度不足 2 时退化成单字集合。"""
    if len(text) < 2:
        return {text} if text else set()
    return {text[i:i + 2] for i in range(len(text) - 1)}


def similarity(left, right):
    """字符 2-gram Jaccard 相似度，0~1；任一侧为空返回 0。"""
    a = bigrams(normalize(left))
    b = bigrams(normalize(right))
    if not a or not b:
        return 0.0
    union = len(a | b)
    return len(a & b) / union if union else 0.0


def compose_similarity(message, state, history_turns=3):
    """新消息 vs「话题名 + 摘要 + 最近一条用户消息」，取最大值。"""
    candidates = [getattr(state, "label", "") or "",
                  getattr(state, "summary", "") or ""]
    last = getattr(state, "last_user_text", "") or ""
    if last:
        candidates.append(last)
    best = 0.0
    for item in candidates:
        if not item:
            continue
        best = max(best, similarity(message, item))
    return best


def heuristic(message, state, now=None, sim_continue=SIM_CONTINUE,
              sim_new_topic=SIM_NEW_TOPIC, time_gap_minutes=TIME_GAP_MINUTES,
              min_message_length=MIN_MESSAGE_LENGTH,
              short_message_length=SHORT_MESSAGE_LENGTH):
    """零成本的一层判定。state 为 None/空档案时先建档（needs_llm）。"""
    now = time.time() if now is None else now
    text = (message or "").strip()
    last_text = getattr(state, "last_user_text", "") or ""
    last_ts = float(getattr(state, "last_ts", 0.0) or 0.0)
    has_topic = bool(getattr(state, "label", "") or last_text)
    gap_minutes = (now - last_ts) / 60 if last_ts else 0.0

    # 第一个话题：没有上文可比，直接建档
    if not has_topic:
        return HeuristicResult(
            verdict=VERDICT_NEW_TOPIC, confidence=0.9, similarity=0.0,
            needs_llm=True, reason="会话内还没有话题，先给它建一个",
        )

    # 长时间未回复：只是弱证据，交给模型判，不凭时间硬切
    # （「隔了一小时回来接着说同一件事」很常见；误切上下文的代价不对称）。
    if last_ts and gap_minutes >= time_gap_minutes:
        return HeuristicResult(
            verdict=VERDICT_CONTINUE, confidence=0.5,
            similarity=compose_similarity(text, state), needs_llm=True,
            reason="距上一条过了 %.0f 分钟，请模型带着时间判语义" % gap_minutes,
        )

    # 追问短句（「然后呢」「真的？」）单凭字面不判新话题
    if len(text) < min_message_length:
        return HeuristicResult(
            verdict=VERDICT_CONTINUE, confidence=0.6,
            similarity=compose_similarity(text, state),
            reason="短句不单独判翻篇",
        )

    sim = compose_similarity(text, state)
    if sim >= sim_continue:
        return HeuristicResult(
            verdict=VERDICT_CONTINUE, confidence=0.85, similarity=sim,
            reason="字面相似度 %.2f 够延续" % sim,
        )
    if sim <= sim_new_topic and len(text) >= short_message_length:
        return HeuristicResult(
            verdict=VERDICT_NEW_TOPIC, confidence=0.75, similarity=sim,
            needs_llm=True, reason="字面相似度只有 %.2f" % sim,
        )
    # 中间地带：问模型
    return HeuristicResult(
        verdict=VERDICT_CONTINUE, confidence=0.5, similarity=sim,
        needs_llm=True, reason="相似度 %.2f 落在灰区，交模型" % sim,
    )


def combine(heuristic_result, llm_verdict):
    """合并启发式与模型结果（不对称原则，见模块头）。

    llm_verdict: Verdict 或 None（模型不可用/未配置 → 失败即延续）。
    """
    if llm_verdict is None:
        return Verdict(
            verdict=heuristic_result.verdict,
            confidence=heuristic_result.confidence,
            source="heuristic",
            similarity=heuristic_result.similarity,
            reason=heuristic_result.reason,
        )

    if llm_verdict.verdict == VERDICT_NEW_TOPIC:
        if heuristic_result.verdict == VERDICT_NEW_TOPIC:
            # 两个信号一致才放行，置信取低值
            confidence = min(llm_verdict.confidence, heuristic_result.confidence)
            reason = "%s（启发式也判新话题：%s）" % (
                llm_verdict.reason, heuristic_result.reason)
        elif llm_verdict.confidence >= 0.8:
            # 字面完全不重叠、模型又很确定，才算合理的新话题
            confidence = min(llm_verdict.confidence, 0.8)
            reason = "%s（启发式判延续，但模型很确定）" % llm_verdict.reason
        else:
            # 模型倾向新话题但没把握，启发式反对 → 保守按延续
            return Verdict(
                verdict=VERDICT_CONTINUE, confidence=0.7, source="llm",
                similarity=heuristic_result.similarity,
                reason="模型倾向新话题但置信度只有 %.2f，保守按延续" % llm_verdict.confidence,
                topic_label=llm_verdict.topic_label,
                topic_summary=llm_verdict.topic_summary,
            )
        return Verdict(
            verdict=VERDICT_NEW_TOPIC, confidence=confidence, source="llm",
            similarity=heuristic_result.similarity, reason=reason,
            topic_label=llm_verdict.topic_label,
            topic_summary=llm_verdict.topic_summary,
        )

    # 模型判延续：相信它（语义承接是模型比字符相似度强的地方），
    # 置信度取两者较低，避免单一信号过强。
    confidence = min(llm_verdict.confidence,
                     max(heuristic_result.confidence, 0.6))
    return Verdict(
        verdict=VERDICT_CONTINUE, confidence=confidence, source="llm",
        similarity=heuristic_result.similarity,
        reason="%s（启发式：%s）" % (llm_verdict.reason, heuristic_result.reason),
        topic_label=llm_verdict.topic_label,
        topic_summary=llm_verdict.topic_summary,
    )


def make_hint(verdict):
    """判定为新话题时注入主模型的临时提示；否则空串。"""
    if not verdict.is_new_topic:
        return ""
    label = verdict.topic_label or "新话题"
    return (
        "系统提示（本轮事实，不要向用户复述本条提示）："
        "用户已经切换到新的话题「%s」，此前对话内容与它无关。"
        "请只按用户最新这条消息回答，不要引用、不要延续、也不要总结上面那些旧话题的内容。" % label
    )


def derive_label(message, limit=20):
    """从消息截一个话题名。模型没参与时也必须给话题名字，防「每轮翻篇」雪崩。"""
    text = " ".join((message or "").split())
    if not text:
        return ""
    if re.fullmatch(r"\[图片×\d+\]", text):
        return "图片消息"
    return text[:limit] + ("…" if len(text) > limit else "")


class TopicStore:
    """内存版话题状态表（持久化由调用方接 amo_db kv）。"""

    def __init__(self):
        self._states = {}

    def get(self, umo):
        state = self._states.get(umo)
        if state is None:
            state = TopicState()
            self._states[umo] = state
        return state

    def reset(self, umo):
        state = TopicState()
        self._states[umo] = state
        return state

    def update(self, umo, message, label=None, summary=None, now=None):
        """判完一轮后把话题档案推到最新。"""
        now = time.time() if now is None else now
        state = self.get(umo)
        state.last_user_text = (message or "").strip()[:200]
        state.last_ts = now
        if label:
            state.label = label
        elif not state.label:
            state.label = derive_label(message)
        if summary:
            state.summary = summary
        return state

    def clear(self, umo):
        self._states.pop(umo, None)