# -*- coding: utf-8 -*-
"""topic_router 挖矿逻辑单测（相似度 / 启发式 / 不对称合并 / 标签防雪崩）。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from topic_router import (  # noqa: E402
    TopicState,
    TopicStore,
    VERDICT_CONTINUE,
    VERDICT_NEW_TOPIC,
    Verdict,
    combine,
    compose_similarity,
    derive_label,
    heuristic,
    make_hint,
    normalize,
    similarity,
)


def test_normalize_and_similarity():
    assert normalize("Hello，世界！123") == "hello世界0"  # 去标点、小写、数字折叠
    assert normalize("去 吃饭？") == normalize("去吃饭？") == "去吃饭"  # 空白/标点归一
    assert similarity("我今天去吃饭了", "我今天去吃饭了") == 1.0
    assert similarity("吃饭", "打篮球") < 0.2
    assert similarity("", "吃饭") == 0.0


def test_compose_similarity_takes_max():
    state = TopicState(label="火锅", summary="约饭局", last_user_text="周末去吃火锅吧")
    # 只跟话题名比会漏、只跟上一条比会被寒暄干扰 → 取三者最大值
    sim = compose_similarity("周末去吃火锅吧，订个位", state)
    assert sim >= 0.5


def test_heuristic_first_topic_needs建档():
    state = TopicState()
    r = heuristic("随便一句话", state, now=1000.0)
    assert r.verdict == VERDICT_NEW_TOPIC
    assert r.needs_llm is True


def test_heuristic_continue_on_high_similarity():
    state = TopicState(label="火锅", last_user_text="周末去吃火锅吧",
                       last_ts=1000.0)
    r = heuristic("那周末去吃火锅吧订位", state, now=1060.0)  # 1 分钟后
    assert r.verdict == VERDICT_CONTINUE
    assert r.needs_llm is False


def test_heuristic_time_gap_only_asks_model():
    state = TopicState(label="火锅", last_user_text="周末去吃火锅吧",
                       last_ts=1000.0)
    r = heuristic("那个bug我复现了", state, now=1000.0 + 60 * 3600)  # 1 小时后
    # 时间只是弱证据：不硬切，交模型
    assert r.needs_llm is True
    assert r.verdict == VERDICT_CONTINUE  # 失败即延续的默认


def test_heuristic_short_message_not_new_topic():
    state = TopicState(label="火锅", last_user_text="周末去吃火锅吧",
                       last_ts=1000.0)
    r = heuristic("然后呢", state, now=1060.0)
    assert r.verdict == VERDICT_CONTINUE  # 追问短句不单独判翻篇


def test_combine_llm_missing_failsafe_continue():
    state = TopicState(label="火锅", last_user_text="周末去吃火锅吧",
                       last_ts=1000.0)
    h = heuristic("完全不相干的一句话内容啊", state, now=1060.0)
    v = combine(h, None)
    assert v.source == "heuristic"
    assert v.verdict == h.verdict


def test_combine_low_confidence_new_topic_falls_back_continue():
    h_result = type("H", (), {"verdict": VERDICT_CONTINUE, "confidence": 0.8,
                              "similarity": 0.3, "reason": "字面还行"})()
    llm = Verdict(verdict=VERDICT_NEW_TOPIC, confidence=0.5, source="llm",
                  reason="感觉换了")
    v = combine(h_result, llm)
    assert v.verdict == VERDICT_CONTINUE  # 模型没把握 + 启发式反对 → 延续


def test_combine_both_signals_agree_new_topic():
    h_result = type("H", (), {"verdict": VERDICT_NEW_TOPIC, "confidence": 0.75,
                              "similarity": 0.05, "reason": "字面不重叠"})()
    llm = Verdict(verdict=VERDICT_NEW_TOPIC, confidence=0.9, source="llm",
                  reason="确实换了", topic_label="新话题")
    v = combine(h_result, llm)
    assert v.verdict == VERDICT_NEW_TOPIC
    assert v.confidence <= 0.75  # 置信取低值


def test_combine_model_says_continue_trusted():
    h_result = type("H", (), {"verdict": VERDICT_NEW_TOPIC, "confidence": 0.75,
                              "similarity": 0.05, "reason": "字面不重叠"})()
    llm = Verdict(verdict=VERDICT_CONTINUE, confidence=0.9, source="llm",
                  reason="语义承接：那这个呢")
    v = combine(h_result, llm)
    assert v.verdict == VERDICT_CONTINUE  # 字面不重叠但语义承接，信模型


def test_make_hint_only_for_new_topic():
    old = Verdict(verdict=VERDICT_CONTINUE, confidence=0.9, source="heuristic")
    assert make_hint(old) == ""
    new = Verdict(verdict=VERDICT_NEW_TOPIC, confidence=0.9, source="llm",
                  topic_label="换工作")
    hint = make_hint(new)
    assert "换工作" in hint and "不要向用户复述" in hint


def test_derive_label_anti_avalanche():
    assert derive_label("") == ""
    assert derive_label("我想换工作了") == "我想换工作了"
    assert len(derive_label("一二三四五六七八九十一二三四五六七八九十甲乙丙")) <= 21
    assert derive_label("[图片×3]") == "图片消息"


def test_topic_store_roundtrip():
    store = TopicStore()
    s = store.get("umo1")
    assert s.label == ""
    store.update("umo1", "周末去吃火锅吧", now=1000.0)
    s = store.get("umo1")
    assert s.label == "周末去吃火锅吧"  # 没给 label 时用 derive_label 兜底
    assert s.last_ts == 1000.0
    store.update("umo1", "换个说法聊火锅", label="火锅局", now=1060.0)
    assert store.get("umo1").label == "火锅局"
    store.clear("umo1")
    assert store.get("umo1").label == ""


def test_topic_state_dict_roundtrip():
    s = TopicState(label="a", summary="b", last_user_text="c", last_ts=1.0,
                   llm_checks_last_hour=2)
    s2 = TopicState.from_dict(s.to_dict())
    assert s2.label == "a" and s2.last_ts == 1.0
    assert s2.llm_checks_last_hour == 2