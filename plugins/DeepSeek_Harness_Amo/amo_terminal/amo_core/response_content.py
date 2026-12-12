# -*- coding: utf-8 -*-
"""LLM 响应 → 用户可见文本的唯一提取层（2026-12-02，V3.1）。

内部推理和最终回答必须分道走：

- 只认 content 通道：``result_chain`` / ``completion_text``；
  这两个字段在 AstrBot 的适配器里已经和 thinking 拆开
  （``openai_source.py`` 会把 ``reasoning_content``、``<think>`` 单独放到
  ``LLMResponse.reasoning_content``）。
- ``reasoning_content`` / ``reasoning`` / ``thinking`` / ``redacted_thinking``
  一律不读，也不拼进正文。
- 绝不 ``str(response)``：把整个响应对象转成字符串是泄漏的老路。
- 只有 reasoning、没有正文 → 返回空串（这一轮没有可发的话）。

另外提供两个结构判定，给出口闸门用（都是轻量括号扫描器，不用正则）：

- ``is_bracket_only_text``：整条文本只有括号块。
- ``should_drop_internal_note``：只在「群聊 + 这一轮没点她名」时，把纯括号
  旁白判成内部推理丢掉；私聊、点名轮次、括号外还有正文的一律放行，保住正常 RP。
"""

from __future__ import annotations

#: 这些字段是推理通道，任何情况下都不进正文。
REASONING_ATTRS = ("reasoning_content", "reasoning", "thinking", "redacted_thinking")

#: 允许的括号对。半角/全角分开配对，不互相顶替（`（a]` 判为不合法）。
_BRACKET_PAIRS = {"（": "）", "(": ")", "【": "】", "[": "]"}
_BRACKET_CLOSERS = frozenset(_BRACKET_PAIRS.values())


def is_bracket_only_text(text):
    """整条文本只有括号块（动作/心理/第三方说明/旁观）→ True。

    - 括号外只允许空白；出现任何自然语言 → False
    - 支持嵌套、连续多块、块与块之间的空格
    - 未闭合或括号配错 → False
    - 只有空括号（`（）` / `【 】`）→ False：空括号不是有效内容
    """
    s = str(text or "").strip()
    if not s:
        return False
    stack = []
    has_content = False
    for ch in s:
        if stack:
            if ch == stack[-1]:
                stack.pop()
            elif ch in _BRACKET_PAIRS:
                stack.append(_BRACKET_PAIRS[ch])
            elif ch in _BRACKET_CLOSERS:
                return False
            elif not ch.isspace():
                has_content = True
            continue
        if ch.isspace():
            continue
        if ch in _BRACKET_PAIRS:
            stack.append(_BRACKET_PAIRS[ch])
            continue
        return False
    return not stack and has_content


def _chain_is_reasoning(chain):
    """AstrBot 的推理链用 ``MessageChain(type="reasoning")`` 标记。"""
    try:
        return str(getattr(chain, "type", "") or "").lower() == "reasoning"
    except Exception:
        return False


def extract_user_visible_content(resp):
    """只取用户可见正文；推理通道一律不读。返回值永远是 str。"""
    if resp is None:
        return ""
    if isinstance(resp, str):
        return resp.strip()

    # result_chain 优先：适配器把 content 放在这里，推理链单独标记。
    chain = getattr(resp, "result_chain", None)
    if chain is not None and not _chain_is_reasoning(chain):
        try:
            text = chain.get_plain_text()
        except Exception:
            text = ""
        if isinstance(text, str) and text.strip():
            return text.strip()

    # 其次 completion_text（属性或字段）；text/content 只做旧对象兼容。
    for attr in ("completion_text", "text", "content"):
        if attr in REASONING_ATTRS:
            continue
        try:
            value = getattr(resp, attr, None)
        except Exception:
            value = None
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def should_drop_internal_note(text, *, ambient_group_turn=False):
    """出口闸门：群聊、没点她名的轮次，纯括号旁白＝内部推理，不发。"""
    if not ambient_group_turn:
        return False
    return is_bracket_only_text(text)


def is_ambient_group_turn(event):
    """这一轮是不是「群聊里没点她名」的自决轮次。

    ``amo_speak_ask`` 是 on_message 给群聊挂的「自己决定要不要开口」标记；
    ``amo_real_wake`` 只有真 @ / 真叫名字才为 True。两者一起看，别把点她名的
    RP 轮次误判成旁白。
    """
    try:
        if event.is_private_chat():
            return False
    except Exception:
        return False
    try:
        if not bool(event.get_extra("amo_speak_ask")):
            return False
        # on_message 里 amo_real_wake 是挂在事件属性上的（不是 extra），两处都看。
        if bool(getattr(event, "amo_real_wake", False)):
            return False
        if bool(event.get_extra("amo_real_wake")):
            return False
    except Exception:
        return False
    return True


__all__ = [
    "REASONING_ATTRS",
    "extract_user_visible_content",
    "is_bracket_only_text",
    "should_drop_internal_note",
    "is_ambient_group_turn",
]
