# -*- coding: utf-8 -*-
"""V3.1 响应提取 / 内部旁白闸门回归测试（2026-12-02）。

覆盖：
- 只读 content 通道，reasoning_content/reasoning/thinking 一律不读；
- result_chain 的 reasoning 链不读；只有 reasoning 时返回空；
- 工具调用没有正文时返回空；绝不 str(response)；
- 整条括号旁白的结构扫描（嵌套/多块/空括号/未闭合）；
- 出口闸门只在「群聊、没点她名」的轮次丢括号旁白，私聊/点名/带正文全部放行。
"""
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from amo_core.response_content import (  # noqa: E402
    extract_user_visible_content,
    has_reasoning_payload,
    strip_reasoning_chains,
    is_ambient_group_turn,
    is_bracket_only_text,
    should_drop_internal_note,
)


class Chain:
    def __init__(self, text="", chain_type="normal"):
        self.type = chain_type
        self._text = text

    def get_plain_text(self):
        return self._text


class Resp:
    def __init__(self, **kwargs):
        for key, value in kwargs.items():
            setattr(self, key, value)


class FakeEvent:
    def __init__(self, private=False, extras=None):
        self._private = private
        self._extras = dict(extras or {})

    def is_private_chat(self):
        return self._private

    def get_extra(self, key):
        return self._extras.get(key)


def test_extract_prefers_content_over_reasoning():
    resp = Resp(completion_text="你好呀", reasoning_content="（这是他俩的话茬，不关我事儿）")
    assert extract_user_visible_content(resp) == "你好呀"


def test_extract_only_reasoning_returns_empty():
    resp = Resp(reasoning_content="（我在睡觉，不接）", reasoning="x", thinking="y")
    assert extract_user_visible_content(resp) == ""


def test_extract_result_chain():
    resp = Resp(result_chain=Chain("最终的话"))
    assert extract_user_visible_content(resp) == "最终的话"


def test_extract_reasoning_chain_is_ignored():
    resp = Resp(result_chain=Chain("内部推理", chain_type="reasoning"))
    assert extract_user_visible_content(resp) == ""


def test_nested_result_reasoning_chain_is_never_exposed():
    resp = Resp(result=SimpleNamespace(chain=Chain("内部思考", chain_type="reasoning")))
    assert extract_user_visible_content(resp) == ""
    assert has_reasoning_payload(resp) is True


def test_nested_result_content_chain_is_extracted():
    resp = Resp(result=SimpleNamespace(chain=Chain("正常回答")))
    assert extract_user_visible_content(resp) == "正常回答"
    assert has_reasoning_payload(resp) is False


def test_mixed_nested_chain_skips_reasoning_components():
    resp = Resp(result=SimpleNamespace(chain=[
        Chain("不应发送", chain_type="reasoning"),
        SimpleNamespace(type="plain", text="这是正常回答"),
    ]))
    assert extract_user_visible_content(resp) == "这是正常回答"
    assert has_reasoning_payload(resp) is True


def test_reasoning_components_are_removed_from_framework_send_chain():
    visible = SimpleNamespace(type="plain", text="正常回答")
    hidden = Chain("内部推理", chain_type="reasoning")
    resp = Resp(result=SimpleNamespace(chain=[hidden, visible]))
    assert strip_reasoning_chains(resp) == 1
    assert resp.result.chain == [visible]
    assert extract_user_visible_content(resp) == "正常回答"


def test_reasoning_only_framework_chain_is_cleared():
    resp = Resp(result=Chain("内部推理", chain_type="reasoning"))
    assert strip_reasoning_chains(resp) == 1
    assert resp.result.chain == []


def test_reasoning_payload_does_not_hide_separate_final_answer():
    resp = Resp(
        completion_text="最终回答",
        reasoning_content="内部思考",
    )
    assert extract_user_visible_content(resp) == "最终回答"
    assert has_reasoning_payload(resp) is True


def test_extract_tool_call_without_text_returns_empty():
    resp = Resp(completion_text="", tools_call_name=["amo_speak"], tools_call_args=[{}])
    assert extract_user_visible_content(resp) == ""


def test_extract_unknown_fields_are_ignored():
    resp = Resp(foo="bar", content="正文")
    assert extract_user_visible_content(resp) == "正文"


def test_extract_never_stringifies_the_object():
    class Bad:
        completion_text = "正文"

        def __str__(self):
            raise AssertionError("extract_user_visible_content must not str(response)")

    assert extract_user_visible_content(Bad()) == "正文"


def test_extract_none_and_blank():
    assert extract_user_visible_content(None) == ""
    assert extract_user_visible_content("   ") == ""
    assert extract_user_visible_content(Resp(completion_text="   ")) == ""


#: 整条都是括号：判为内部旁白
BRACKET_BLOCKED = (
    "（这是他俩的话茬，不关我事儿）",
    "（这是他们俩在聊，不是跟我说话）",
    "（他在叫小叽，不是叫我）",
    "(他在跟小叽说话)",
    "【我转身离开】",
    "[他走了]",
    "（我笑了）（然后看向窗外）",
    "（我笑了） （然后看向窗外）",
    "（我笑了）\n（看向窗外）",
    "（（嵌套）的旁白）",
    "（外层（内层）外层）",
    "【旁白（带圆括号）】",
)

#: 有自然语言 / 结构不完整 / 空括号：放行
BRACKET_PASSED = (
    "我想你了",
    "（我笑了）今天怎么样？",
    "今天怎么样？（我笑了）",
    "（他俩正在聊天）我先不打扰了",
    "我觉得这件事（确实有问题）",
    "（）",
    "（   ）",
    "【 】",
    "（我笑了",
    "我笑了）",
    "（我笑了]",
    "(我笑了）",
    "（（我笑了）",
    "",
    "   ",
)


def test_bracket_scanner():
    for text in BRACKET_BLOCKED:
        assert is_bracket_only_text(text) is True, repr(text)
    for text in BRACKET_PASSED:
        assert is_bracket_only_text(text) is False, repr(text)


def test_gate_only_drops_ambient_group_notes():
    note = "（这是他俩的话茬，不关我事儿）"
    assert should_drop_internal_note(note, ambient_group_turn=True) is True
    # 私聊/点名轮次：同样的括号放行（正常 RP）
    assert should_drop_internal_note(note, ambient_group_turn=False) is False
    # 括号外还有正文：放行
    assert should_drop_internal_note("（抱住你）我在这", ambient_group_turn=True) is False
    # 普通中文：放行
    assert should_drop_internal_note("我在呢", ambient_group_turn=True) is False


def test_ambient_turn_detection():
    assert is_ambient_group_turn(
        FakeEvent(extras={"amo_speak_ask": True, "amo_real_wake": False})
    ) is True
    # 点名轮次不算 ambient（extra 形式）
    assert is_ambient_group_turn(
        FakeEvent(extras={"amo_speak_ask": True, "amo_real_wake": True})
    ) is False
    # on_message 实际把 amo_real_wake 挂在属性上，也必须认出来
    named = FakeEvent(extras={"amo_speak_ask": True})
    named.amo_real_wake = True
    assert is_ambient_group_turn(named) is False
    # 私聊不算
    assert is_ambient_group_turn(
        FakeEvent(private=True, extras={"amo_speak_ask": True})
    ) is False
    # 没有自决标记（命令/工具轮）不算
    assert is_ambient_group_turn(FakeEvent(extras={})) is False


def test_gate_wired_and_history_format_changed():
    """代码接线 + 自述格式不再教括号旁白。"""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    source = open(os.path.join(root, "main.py"), encoding="utf-8").read()
    assert "should_drop_internal_note" in source
    assert "is_ambient_group_turn" in source
    assert "strip_reasoning_chains" in source
    assert "reasoning_only_payload" in source
    assert "early_sanitizer_error" in source
    start = source.index("def _flatten_self_history")
    end = source.index("def _turn_ledger_path", start)
    body = source[start:end]
    # 注释里可以提它，但不能再有拼字符串的代码
    assert '"（上一轮说过：" +' not in body
    assert '"上一条我说过：" +' in body
