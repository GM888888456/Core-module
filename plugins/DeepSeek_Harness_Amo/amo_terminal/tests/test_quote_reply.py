# -*- coding: utf-8 -*-
"""引用回复落点回归：多段只挂第 1 段、单段挂链首、同一条链不挂两次。

锁的是 2026-12-04 生产热修（main.py）的引用逻辑。发送链路
``_split_multiline_reply()`` / ``_send()`` 依赖真实 AstrMessageEvent，不好直接单测，
所以热修落地时把「引用挂哪条」抽成 ``amo_core/reply.py`` 里两个纯函数，那里只做
链操作、行为与热修一致；本文件锁这两个落点：
- 多段：只有第 1 段带 Comp.Reply，后面几条不带（真人不会句句引用）；
- 单段：引用挂在 result.chain 链首；
- 同一条链绝不挂第二个引用——event 上的 ``amo_quote_used`` 防重复，落到链上就是这条。
私聊从不引用由调用方 ``quote_enabled`` 决定（_send 先摘掉链里的 Reply），不在本文件范围。

需要 astrbot 的 Comp.Reply，在容器里跑：
    docker exec DeepSeek-Amo sh -c \\
        'cd /AstrBot/data/plugins/DeepSeek_Harness_Amo_Terminal && \\
         python -m pytest tests/test_quote_reply.py -q'
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from astrbot.api.message_components import Plain, Reply  # noqa: E402
from amo_core.reply import attach_quote_to_chain, attach_quote_to_segment  # noqa: E402


def _chain(*texts):
    return [Plain(text) for text in texts]


def test_multisegment_quote_only_on_first():
    chains = [_chain("钱我收了。"), _chain("腿没有。"), _chain("下次吧。")]
    hits = [attach_quote_to_segment(chain, "msg-42", idx)
            for idx, chain in enumerate(chains)]
    assert hits == [True, False, False]
    assert isinstance(chains[0][0], Reply)
    assert chains[0][0].id == "msg-42"
    assert [comp.text for comp in chains[0][1:]] == ["钱我收了。"]
    for chain in chains[1:]:
        assert not any(isinstance(comp, Reply) for comp in chain)


def test_multisegment_no_quote_without_quote_id():
    chain = _chain("在呢")
    assert attach_quote_to_segment(chain, None, 0) is False
    assert attach_quote_to_segment(chain, "", 0) is False
    assert len(chain) == 1


def test_single_segment_quote_at_head():
    chain = _chain("在呢")
    assert attach_quote_to_chain(chain, 42) is True
    assert isinstance(chain[0], Reply)
    assert chain[0].id == "42"
    assert chain[1].text == "在呢"


def test_single_segment_never_attaches_twice():
    chain = _chain("在呢")
    assert attach_quote_to_chain(chain, "m1") is True
    # amo_quote_used 防重复：第二次进来链里已有 Reply，不许再插一个
    assert attach_quote_to_chain(chain, "m2") is False
    assert sum(isinstance(comp, Reply) for comp in chain) == 1
    assert chain[0].id == "m1"


def test_single_segment_no_quote_without_quote_id():
    chain = _chain("在呢")
    assert attach_quote_to_chain(chain, None) is False
    assert attach_quote_to_chain(chain, "") is False
    assert len(chain) == 1


def test_multisegment_then_single_never_double_quote():
    # 多段第 1 段挂过引用后，即便单段分支再跑一次也不能挂第二个
    first = _chain("钱我收了。")
    assert attach_quote_to_segment(first, "m1", 0) is True
    assert attach_quote_to_chain(first, "m1") is False
    assert sum(isinstance(comp, Reply) for comp in first) == 1


def test_quote_ids_are_stringified():
    # Comp.Reply(id=...) 只收字符串：数字 id 也得转
    chain = _chain("在呢")
    assert attach_quote_to_chain(chain, 10086) is True
    assert chain[0].id == "10086"
