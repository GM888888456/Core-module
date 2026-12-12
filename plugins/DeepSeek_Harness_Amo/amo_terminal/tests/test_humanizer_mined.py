# -*- coding: utf-8 -*-
"""humanizer 挖矿逻辑单测（保护段 / 替换边界 / 陈词 / 尾巴 / 入口）。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from humanizer import (  # noqa: E402
    _segments,
    clean_markdown,
    clip_sentences,
    humanize,
    scrub_cliches,
    scrub_openers_closers,
    scrub_replacements,
    scrub_tails,
)


def test_protected_segments_split():
    segs = _segments("看 `code` 和 ```py\nx=1\n``` 还有 http://a.b/c，好了")
    protected = [s for p, s in segs if p]
    assert "`code`" in protected
    assert "```py\nx=1\n```" in protected
    assert "http://a.b/c" in protected


def test_code_and_url_untouched_by_humanize():
    text = "因此你看这段代码 `if x > 0 and **y** else z`，链接 https://ex.com/a?b=1 就行"
    out = humanize(text, tail_punct=False)
    assert "`if x > 0 and **y** else z`" in out  # 行内代码原样
    assert "https://ex.com/a?b=1" in out          # URL 原样
    assert out.startswith("所以你看")              # 正文段照改


def test_replacements_with_boundary_guards():
    assert scrub_replacements("因此我要去了") == "所以我要去了"
    assert scrub_replacements("然而并没有") == "不过并没有"
    assert scrub_replacements("较为合适") == "比较合适"
    assert scrub_replacements("极其特别") == "特别特别"
    # 构词保护：非常规/非常态/非常时期 不换
    assert scrub_replacements("这种情况非常规") == "这种情况非常规"
    assert scrub_replacements("是否定句") == "是否定句"
    assert scrub_replacements("是否要去") == "是不是要去"
    # 即可：句末 → 就行；后面跟动词 → 就能
    assert scrub_replacements("保存即可。") == "保存就行。"
    assert scrub_replacements("运行脚本即可启动") == "运行脚本就能启动"
    assert scrub_replacements("立即可用") == "立即可用"
    # 务必：复合名词后缀与连用保护
    assert scrub_replacements("务必小心") == "一定小心"
    assert scrub_replacements("事务务必处理") == "事务务必处理"  # 「事务」后缀保护
    assert scrub_replacements("工作务必完成") == "工作一定完成"
    # 以及：以及时止损保留
    assert scrub_replacements("以及以后") == "和以后"
    assert scrub_replacements("以及时止损") == "以及时止损"


def test_openers_and_closers():
    assert scrub_openers_closers("这个问题问得好，我们来看").startswith("我们来看")
    assert scrub_openers_closers("好问题！") == ""
    assert scrub_openers_closers("作为一个AI，我不能这么说。但可以说点别的。") \
        == "但可以说点别的。"
    assert "希望这对你有帮助" not in scrub_openers_closers(
        "今天聊得挺开心，希望这对你有帮助。")
    assert scrub_openers_closers("总而言之，就是这样") == "就是这样"
    # 非首段不认开场（at_start=False）
    assert scrub_openers_closers("好问题！接着说", at_start=False).startswith("好问题")


def test_cliches_and_jargon():
    assert scrub_cliches("目前现状不错") == "现状不错"
    assert scrub_cliches("这个抓手很好") == "这个办法很好"
    assert scrub_cliches("全链路优化") == "全流程优化"
    assert scrub_cliches("从本质上来说，都一样") == "都一样"


def test_tails_restatement_aside_empty():
    assert scrub_tails("他会来，也就是说不用等了") == "他会来"
    assert scrub_tails("顺便说一下，饭点了") == "饭点了"
    assert scrub_tails("直觉：他要来了") == "他要来了"
    # 空泛升华尾句换成句号收住（上游 EMPTY_TAIL.sub("。")）
    assert scrub_tails("项目上线了，为后面的迭代奠定了基础。") == "项目上线了。"


def test_markdown_cleanup():
    assert clean_markdown("# 标题\n内容") == "标题\n内容"
    assert clean_markdown("**加粗**内容") == "加粗内容"
    assert clean_markdown("2 ** 10 是幂运算") == "2 ** 10 是幂运算"  # 不成对不吃
    assert clean_markdown("a\n\n\n\nb") == "a\n\nb"


def test_humanize_end_to_end():
    raw = "好问题。因此你可以试试 `pip install x`，很实用"
    out = humanize(raw, tail_punct=False)
    assert "好问题" not in out
    assert "所以你可以试试" in out
    assert "`pip install x`" in out  # 代码不动


def test_humanize_empty_result_falls_back_to_original():
    # 规则把整条吃空：宁可不改也不发空消息
    assert humanize("好问题！", tail_punct=False) == "好问题！"
    # allow_empty=True（消息链里还有别的组件）时允许为空
    assert humanize("好问题！", tail_punct=False, allow_empty=True) == ""


def test_humanize_tail_punct_random_keeps_question():
    # 问号保留；句号按 keep_prob 保留
    assert humanize("真的吗。", tail_punct=True, keep_prob=1.0) == "真的吗。"
    assert humanize("真的吗?", tail_punct=True, keep_prob=0.0) == "真的吗?"


def test_humanize_empty_and_clip():
    assert humanize("") == ""
    assert clip_sentences("一。二。三。", 2) == "一。二。"
    assert clip_sentences("一。二。", 0) == "一。二。"