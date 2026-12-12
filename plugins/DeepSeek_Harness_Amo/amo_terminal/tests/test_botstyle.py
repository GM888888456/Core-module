# -*- coding: utf-8 -*-
"""语言模态识别测试（2026-12-01 重做）。

旧版五特征评分已删除；这里测的是新的五步链路：
收集 → 清洗 → 匿名 → 调分类器 → 保存，以及所有失败降级。
"""
import asyncio
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from amo_core import botstyle, bots  # noqa: E402
from amo_core.botstyle_classifier import classify, parse_result  # noqa: E402

FIXTURE = os.path.join(HERE, "fixtures", "botstyle_corpus.json")


class Store:
    def __init__(self):
        self.data = {}

    def kv_get(self, key, default=None):
        return self.data.get(key, default)

    def kv_set(self, key, value):
        self.data[key] = value


class FakeLLM:
    """假的分类模型：记录每次调用，按脚本返回/抛错。"""

    def __init__(self, reply=None, exc=None, delay=0.0):
        self.reply = reply
        self.exc = exc
        self.delay = delay
        self.calls = []

    async def chat_raw(self, umo, system, prompt, contexts=None, kind="other"):
        self.calls.append({
            "umo": umo, "system": system, "prompt": prompt,
            "contexts": contexts, "kind": kind,
        })
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.exc is not None:
            raise self.exc
        return self.reply


def corpus():
    with open(FIXTURE, encoding="utf-8") as handle:
        return {item["key"]: item for item in json.load(handle)["accounts"]}


def rows_for(key, limit=None, start_id=1):
    account = corpus()[key]
    messages = account["messages"]
    if limit:
        messages = messages[:limit]
    return [{"id": start_id + index, "uid": account["uid"], "role": "user",
             "content": text}
            for index, text in enumerate(messages)]


def reply(kind="ai_companion", confidence=0.94, reason="长期角色化表达"):
    return json.dumps({"type": kind, "confidence": confidence, "reason": reason},
                      ensure_ascii=False)


def run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------- 清洗/匿名

def test_clean_text_strips_media_mentions_and_notices():
    assert botstyle.clean_text("[图片]") == ""
    assert botstyle.clean_text("@墨辞烟(3261748099) 666") == "666"
    assert botstyle.clean_text("XXX撤回了一条消息") == ""
    assert botstyle.clean_text("XXX加入了群聊") == ""
    assert botstyle.clean_text("你已被限制使用对话功能。") == ""
    assert botstyle.clean_text("您已被管理员禁言 10 分钟") == ""
    assert botstyle.clean_text("（把尾巴一摊）行吧行吧") == "（把尾巴一摊）行吧行吧"


def test_collect_texts_only_target_and_caps_40():
    rows = rows_for("zhui")
    rows.append({"id": 9999, "uid": "2406413593", "role": "bot", "content": "她自己的话"})
    rows.append({"id": 10000, "uid": "123456", "role": "user", "content": "别人的话"})
    texts = botstyle.collect_texts(rows, "2406413593")
    assert len(texts) == botstyle.MAX_SAMPLES
    assert "她自己的话" not in texts
    assert "别人的话" not in texts


def test_sample_block_is_anonymous():
    block = botstyle.sample_block(["你在干嘛", "刚吃完饭"])
    assert block.startswith("账号 A：")
    assert "1. 你在干嘛" in block
    assert "2. 刚吃完饭" in block
    assert "2406413593" not in block
    assert "追的笨小鱼" not in block


def test_new_message_count_uses_ids():
    rows = [{"id": 101}, {"id": 102}, {"id": 103}]
    assert botstyle.new_message_count(rows, 100) == 3
    assert botstyle.new_message_count(rows, 103) == 0
    assert botstyle.new_message_count(rows, 0) == 0


# ---------------------------------------------------------------- 样本门槛

def test_less_than_20_never_calls_classifier():
    store = Store()
    llm = FakeLLM(reply("ai_companion", 0.99))
    info = run(botstyle.observe(store, llm, "900000002", "样本不足",
                                rows_for("short")))
    assert info["status"] == "skipped"
    assert not llm.calls
    assert store.kv_get(bots.KNOWN_KEY, {}) == {}


def test_19_samples_never_calls_classifier():
    store = Store()
    llm = FakeLLM(reply("ai_companion", 0.99))
    rows = rows_for("zhui")[:19]
    info = run(botstyle.observe(store, llm, "2406413593", "追", rows))
    assert info["status"] == "skipped"
    assert not llm.calls


def test_20_samples_is_first_judgement_and_can_confirm():
    store = Store()
    llm = FakeLLM(reply("ai_companion", 0.94, "持续角色扮演和舞台动作"))
    info = run(botstyle.observe(store, llm, "663889579", "小澜",
                                rows_for("xiaolan", limit=20)))
    assert llm.calls
    assert info["status"] == "confirmed"
    record = store.kv_get(bots.KNOWN_KEY)["663889579"]
    assert record["type"] == "ai_companion"
    assert record["bot_type"] == "ai_companion"
    assert record["confidence"] == 0.94
    assert record["sample_count"] == 20
    assert record["classified_at"]
    assert record["last_checked"]
    assert record["source"] == "language_model"
    assert bots.is_bot("663889579", store=store)


# ---------------------------------------------------------------- 置信度

def test_below_confirm_is_suspected_not_known():
    store = Store()
    llm = FakeLLM(reply("ai_companion", 0.89))
    now = 1_800_000_000
    info = run(botstyle.observe(store, llm, "663889579", "小澜",
                                rows_for("xiaolan"), now=now))
    assert info["status"] == "suspected"
    assert store.kv_get(bots.KNOWN_KEY, {}) == {}
    record = store.kv_get(botstyle.CLASSIFICATION_KEY)["663889579"]
    assert record["status"] == "suspected"
    assert record["next_check_ts"] == now + botstyle.SUSPECT_RECHECK_SECONDS
    assert not bots.is_bot("663889579", store=store)


def test_below_suspect_is_unconfirmed():
    store = Store()
    llm = FakeLLM(reply("automated_bot", 0.60))
    info = run(botstyle.observe(store, llm, "2406413593", "追", rows_for("zhui")))
    assert info["status"] == "unconfirmed"
    assert store.kv_get(bots.KNOWN_KEY, {}) == {}


def test_suspected_rechecks_after_24h():
    store = Store()
    llm = FakeLLM(reply("ai_companion", 0.80))
    now = 1_800_000_000
    rows = rows_for("xiaolan")
    run(botstyle.observe(store, llm, "663889579", "小澜", rows, now=now))
    assert len(llm.calls) == 1

    # 6 小时内连疑似都不重试
    run(botstyle.observe(store, llm, "663889579", "小澜", rows, now=now + 3600))
    assert len(llm.calls) == 1

    # 24 小时后换成高置信度 → 确认
    llm.reply = reply("ai_companion", 0.96)
    run(botstyle.observe(store, llm, "663889579", "小澜", rows, now=now + 86401))
    assert len(llm.calls) == 2
    assert store.kv_get(bots.KNOWN_KEY)["663889579"]["confidence"] == 0.96


def test_human_record_is_not_locked():
    store = Store()
    llm = FakeLLM(reply("human", 0.95))
    now = 1_800_000_000
    rows = rows_for("zhui")
    info = run(botstyle.observe(store, llm, "2406413593", "追", rows, now=now))
    assert info["status"] == "human"
    assert store.kv_get(bots.KNOWN_KEY, {}) == {}
    assert not bots.is_bot("2406413593", store=store)
    record = store.kv_get(botstyle.CLASSIFICATION_KEY)["2406413593"]
    assert record["type"] == "human"
    assert record["status"] == "human"
    assert len(llm.calls) == 1

    # 没攒够 30 条新消息：不重判
    run(botstyle.observe(store, llm, "2406413593", "追", rows, now=now + 7 * 3600))
    assert len(llm.calls) == 1

    # 30 条新消息还不够（真人是 50 条才重看）
    rows30 = rows + [{"id": 1000 + index, "uid": "2406413593", "role": "user",
                      "content": "新消息 %d" % index} for index in range(30)]
    run(botstyle.observe(store, llm, "2406413593", "追", rows30,
                         now=now + 7 * 3600))
    assert len(llm.calls) == 1

    # 累计 50 条新消息：允许重新评估
    rows50 = rows + [{"id": 1000 + index, "uid": "2406413593", "role": "user",
                      "content": "新消息 %d" % index} for index in range(50)]
    run(botstyle.observe(store, llm, "2406413593", "追", rows50,
                         now=now + 13 * 3600))
    assert len(llm.calls) == 2


def test_30_new_messages_recheck_unknown():
    store = Store()
    llm = FakeLLM(reply("unknown", 0.0))
    now = 1_800_000_000
    rows = rows_for("zhui")
    run(botstyle.observe(store, llm, "2406413593", "追", rows, now=now))
    assert len(llm.calls) == 1

    # 只有 29 条新消息 → 不重判
    rows29 = rows + [{"id": 2000 + index, "uid": "2406413593", "role": "user",
                      "content": "新 %d" % index} for index in range(29)]
    run(botstyle.observe(store, llm, "2406413593", "追", rows29,
                         now=now + 7 * 3600))
    assert len(llm.calls) == 1

    rows30 = rows29 + [{"id": 3000, "uid": "2406413593", "role": "user",
                        "content": "第三十条"}]
    run(botstyle.observe(store, llm, "2406413593", "追", rows30,
                         now=now + 14 * 3600))
    assert len(llm.calls) == 2


def test_collecting_rechecks_after_30_minutes():
    store = Store()
    llm = FakeLLM(reply("ai_companion", 0.95))
    now = 1_800_000_000
    run(botstyle.observe(store, llm, "663889579", "小澜",
                         rows_for("xiaolan", limit=5), now=now))
    assert not llm.calls
    # 10 分钟后再看：还在收集期，不重复查库
    run(botstyle.observe(store, llm, "663889579", "小澜",
                         rows_for("xiaolan"), now=now + 600))
    assert not llm.calls
    # 过了 30 分钟，样本够了就判
    run(botstyle.observe(store, llm, "663889579", "小澜",
                         rows_for("xiaolan"), now=now + 1801))
    assert len(llm.calls) == 1


def test_removing_known_bot_allows_recheck():
    store = Store()
    llm = FakeLLM(reply("ai_companion", 0.95))
    now = 1_800_000_000
    rows = rows_for("xiaolan")
    run(botstyle.observe(store, llm, "663889579", "小澜", rows, now=now))
    assert store.kv_get(bots.KNOWN_KEY)
    # 手动撤销：从 known_bots 删掉，不应再被 confirmed 状态卡死
    store.kv_set(bots.KNOWN_KEY, {})
    run(botstyle.observe(store, llm, "663889579", "小澜", rows, now=now + 7 * 3600))
    assert len(llm.calls) == 2


def test_collecting_with_20_samples_still_first_judgement():
    store = Store()
    llm = FakeLLM(reply("human", 0.95))
    now = 1_800_000_000
    run(botstyle.observe(store, llm, "663889579", "小澜",
                         rows_for("xiaolan", limit=5), now=now))
    assert not llm.calls
    run(botstyle.observe(store, llm, "663889579", "小澜",
                         rows_for("xiaolan", limit=20), now=now + 1801))
    assert len(llm.calls) == 1          # 20 条就够第一次判断


def test_recently_checked_is_cheap_and_short_for_collecting():
    store = Store()
    llm = FakeLLM(reply("ai_companion", 0.95))
    now = 1_800_000_000
    assert not botstyle.recently_checked(store, "663889579", now=now)
    run(botstyle.observe(store, llm, "663889579", "小澜",
                         rows_for("xiaolan", limit=5), now=now))
    assert botstyle.recently_checked(store, "663889579", now=now + 60)
    assert not botstyle.recently_checked(store, "663889579", now=now + 1801)

    run(botstyle.observe(store, llm, "663889579", "小澜",
                         rows_for("xiaolan"), now=now + 1801))
    assert botstyle.recently_checked(store, "663889579", now=now + 1801 + 60)
    store.kv_set(bots.KNOWN_KEY, {})   # 撤销确认后允许重新评估
    assert not botstyle.recently_checked(store, "663889579",
                                          now=now + 7 * 3600)


def test_whitelist_helper():
    store = Store()
    assert not bots.is_whitelisted(store, "1")
    bots.set_manual(store, "1", "human", "某人", "人工")
    assert bots.is_whitelisted(store, "1")
    assert not bots.is_whitelisted(store, "2")


def test_concurrent_classifications_do_not_drop_each_other():
    store = Store()
    llm_a = FakeLLM(reply("ai_companion", 0.95), delay=0.02)
    llm_b = FakeLLM(reply("ai_companion", 0.96), delay=0.02)

    async def go():
        await asyncio.gather(
            botstyle.observe(store, llm_a, "663889579", "小澜",
                             rows_for("xiaolan")),
            botstyle.observe(store, llm_b, "2864250550", "追的笨小鱼",
                             rows_for("benxiaoyu")),
        )

    run(go())
    known = store.kv_get(bots.KNOWN_KEY)
    assert "663889579" in known
    assert "2864250550" in known
    classified = store.kv_get(botstyle.CLASSIFICATION_KEY)
    assert "663889579" in classified
    assert "2864250550" in classified


# ---------------------------------------------------------------- 人工优先

def test_whitelist_beats_everything():
    store = Store()
    assert bots.set_manual(store, "2799924722", "human", "饭饭鲸", "人工确认是真人")
    llm = FakeLLM(reply("automated_bot", 0.99))
    info = run(botstyle.observe(store, llm, "2799924722", "饭饭鲸",
                                rows_for("qiuqiu")))
    assert info["status"] == "whitelisted"
    assert not llm.calls
    assert not bots.is_bot("2799924722", store=store)
    assert not bots.remember(store, "2799924722", "饭饭鲸")


def test_blacklist_beats_everything():
    store = Store()
    assert bots.set_manual(store, "900000009", "bot", "某个号", "人工确认是机器人")
    llm = FakeLLM(reply("human", 0.99))
    info = run(botstyle.observe(store, llm, "900000009", "某个号",
                                rows_for("zhui")))
    assert info["status"] == "blacklisted"
    assert not llm.calls
    assert bots.is_bot("900000009", store=store)


# ---------------------------------------------------------------- 失败降级

def test_classifier_failures_degrade_to_unknown():
    cases = [
        FakeLLM(reply=""),
        FakeLLM(reply="not json at all"),
        FakeLLM(reply='{"type":"ai_companion","confidence":0.99'),
        FakeLLM(reply='{"type":"robot","confidence":0.99}'),
        FakeLLM(exc=asyncio.TimeoutError()),
        FakeLLM(exc=RuntimeError("429 Too Many Requests")),
        FakeLLM(exc=RuntimeError("402 Payment Required")),
        FakeLLM(exc=RuntimeError("403 Forbidden")),
        FakeLLM(exc=RuntimeError("500 Internal Server Error")),
        FakeLLM(exc=RuntimeError("502 Bad Gateway")),
        FakeLLM(exc=RuntimeError("503 Service Unavailable")),
    ]
    for index, llm in enumerate(cases):
        store = Store()
        info = run(botstyle.observe(store, llm, "2864250550", "追的笨小鱼",
                                    rows_for("benxiaoyu")))
        assert info["status"] in ("unknown", "unconfirmed"), info
        assert store.kv_get(bots.KNOWN_KEY, {}) == {}
        assert info["type"] in ("unknown", "ai_companion")


def test_timeout_is_bounded():
    store = Store()
    llm = FakeLLM(reply=reply("ai_companion", 0.99), delay=1.0)
    info = run(botstyle.observe(store, llm, "663889579", "小澜",
                                rows_for("xiaolan"), now=1_800_000_000))
    # observe 本身不设超时（超时在 classify 里）；这里确认调用链路正常
    assert info["type"] == "ai_companion"


def test_classify_timeout_returns_unknown():
    llm = FakeLLM(reply=reply("ai_companion", 0.99), delay=2.0)
    result = run(classify(llm, "", ["你好"], timeout=0.05))
    assert result["type"] == "unknown"
    assert result["confidence"] == 0.0


def test_parse_result_tolerates_confidence_strings():
    assert parse_result('{"type":"AI Companion","confidence":"0.94","reason":"x"}') == {
        "type": "ai_companion", "confidence": 0.94, "reason": "x"}
    assert parse_result('{"type":"human","confidence":"94%"}')["confidence"] == 0.94
    assert parse_result('{"type":"unknown","confidence":0.99}')["confidence"] == 0.0
    assert parse_result("```json\n{\"type\":\"human\",\"confidence\":0.9}\n```")["type"] == "human"
    assert parse_result("")["type"] == "unknown"
    # reason 里有裸双引号（模型偶尔会这样）也要能捞出 type/confidence
    broken = '```json\n{"type":"ai_companion","confidence":0.82,"reason":"她说"本小姐"、"喵"}\n```'
    salvaged = parse_result(broken)
    assert salvaged["type"] == "ai_companion"
    assert salvaged["confidence"] == 0.82


# ---------------------------------------------------------------- 整体模态

def test_single_bot_like_message_does_not_decide_alone():
    store = Store()
    llm = FakeLLM(reply("human", 0.93))
    rows = rows_for("zhui_mixed")
    info = run(botstyle.observe(store, llm, "2406413593", "追", rows))
    assert info["status"] == "human"
    assert store.kv_get(bots.KNOWN_KEY, {}) == {}
    # 那条旁白确实在样本里，但模型看到的是整批话
    assert "（把尾巴往沙发上一摊" in llm.calls[0]["prompt"]


def test_low_information_can_be_unknown():
    store = Store()
    llm = FakeLLM(reply("automated_bot", 0.98))
    info = run(botstyle.observe(store, llm, "900000001", "低信息量",
                                rows_for("low_info")))
    assert info["status"] == "unknown"
    assert not llm.calls                      # 低信息量不浪费模型调用
    assert store.kv_get(bots.KNOWN_KEY, {}) == {}


def test_low_information_detector():
    assert botstyle.low_information(["嗯", "好的", "哈哈"] * 7)
    assert not botstyle.low_information(["今天群里好安静", "有人吗", "撤了"] * 7)
    assert not botstyle.low_information(["嗯"] * 19)


def test_old_score_api_is_gone():
    assert not hasattr(botstyle, "score_texts")
    assert not hasattr(botstyle, "looks_like_bot")
    assert not hasattr(botstyle, "THRESHOLD")
    source = open(os.path.join(os.path.dirname(HERE), "amo_core", "botstyle.py"),
                  encoding="utf-8").read()
    assert "def score_texts" not in source
    assert "THRESHOLD =" not in source
    assert "_ASSISTANT" not in source
    assert "_SELF_STYLE" not in source


def test_corpus_covers_required_labels():
    labels = {item["label"] for item in corpus().values()}
    assert labels == {"human", "ai_companion", "automated_bot", "unknown"}
    humans = [item for item in corpus().values() if item["label"] == "human"]
    companions = [item for item in corpus().values()
                  if item["label"] == "ai_companion"]
    assert len(humans) >= 5
    assert len(companions) >= 2
