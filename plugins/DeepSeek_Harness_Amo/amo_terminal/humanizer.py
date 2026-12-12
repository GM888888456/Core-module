# -*- coding: utf-8 -*-
"""活人感出站润色（挖矿自 astrbot_plugin_humanizer，2026-12-06）。

与 amo_core/voice_guard.py 的分工：voice_guard 按 clause **删**整条套话；
本模块补它没有的三件事——

  1. PROTECT 保护段：代码围栏、行内代码、URL、平台组件标签先切出来，
     规则只套在普通正文上，代码示例和链接一个字节都不动；
  2. 书面词 → 口语词**替换**（因此→所以、较为→比较、非常→挺…），每对词
     带边界反向证据，防「非常规→挺规」「是否定句→是不是定句」这类构词拆坏；
  3. 聊天痕迹清理：成对加粗标记、行首 # 标题、复述型尾巴、顺带一提型插入语、
     整条消息末尾的句号（问号保留）、空泛升华尾句。

纯函数、零依赖；humanize() 是入口，scrub_* 系列可单测。
"""

from __future__ import annotations

import re

# ---------------------------------------------------------------- 保护段
# 顺序有意义：围栏代码要整体吃掉，否则里面的 ` 和 # 会被后面的规则误伤。
PROTECT = re.compile(
    r"```[\s\S]*?```"
    r"|`[^`\n]*`"
    r"|https?://[^\s<>\"'）)）】》〉”’，。！？；：、……～~「」『』]+"
    r"|<[A-Za-z/][^>\n]*>"
)

# 成对加粗标记：标记内侧不能挨空白（否则 `2 ** 10` 被拆）、
# 首尾不能紧贴 ASCII 字母数字（否则 `x**2**3`、`**kwargs` 被误吃）。
BOLD_PAIR = re.compile(
    r"(?<![0-9A-Za-z*])\*{2,3}(?=\S)([^*\n]+?)(?<=\S)\*{2,3}(?![0-9A-Za-z*])"
)

# ---------------------------------------------------------------- 规则表
# 开场套话：只认开头，删掉整段，不碰后文。
OPENERS = [
    re.compile(r"^\s*(?:这|那)(?:确实|真)?(?:是|算)?(?:一个|个)?(?:很|挺|特别|非常|相当)?(?:好|不错|棒|有意思)(?:的)?(?:问题|疑问)[。！？!?，,、\s]*"),
    re.compile(r"^\s*(?:好问题|问得好|这个问题问得好)[。！？!?，,\s]*"),
    re.compile(r"^\s*作为(?:一个|一名)?(?:AI|人工智能|语言模型|大模型|智能助手|AI助手)[^。！？\n]{0,12}[，,。！？!?\s]*"),
    re.compile(r"^\s*(?:那么[，,]?)?(?:让|我们)们?(?:一起)?(?:来)?(?:看看|来看看|聊聊|聊一聊|说说|谈谈|深入了解一下|分析一下)[^。！？\n]{0,6}[。！？：:，,\s]*"),
    re.compile(r"^\s*在(?:当今|如今|现在这个)(?:社会|时代|快节奏的?时代)[^。！？\n]{0,12}[，,]\s*"),
    re.compile(r"^\s*众所周知[，,]?\s*"),
    re.compile(r"^\s*不可否认(?:的是)?[，,]\s*"),
    re.compile(r"^\s*(?:近年来|近些年来|这几年)[，,]\s*"),
    re.compile(r"^\s*随着[^。！？\n]{0,24}?的(?:不断)?(?:发展|进步|普及|深入)[，,]\s*"),
    re.compile(r"^\s*在[^。！？\n]{0,12}?的(?:大背景|浪潮|大潮)下[，,]\s*"),
]

# 收尾套话：只认结尾。
CLOSERS = [
    re.compile(r"\s*(?:希望|愿)(?:这|以上|这些|上面|我的回答|本回答|回答)?(?:能|可以|对)?(?:帮|帮助|对)(?:到)?(?:你|您)(?:有所|有)?(?:帮助|用)?[^。！？\n]{0,12}[。！？!?～~]*\s*$"),
    re.compile(r"\s*(?<![倘假如设])(?:如果|倘若|假若|如若|若)(?:你|您)(?:还)?(?:有|需要)(?:其他|其它|任何|别的)?(?:问题|疑问|帮助|需要)[^。！？\n]{0,15}[。！？!?～~]*\s*$"),
    re.compile(r"\s*如有(?:其他|其它|任何)?(?:问题|疑问)[^。！？\n]{0,15}[。！？!?～~]*\s*$"),
    re.compile(r"\s*(?:欢迎|随时)(?:随时)?(?:提问|交流|追问|继续问|联系)[^。！？\n]{0,10}[。！？!?～~]*\s*$"),
]

# 只起转场作用的短语。
CONNECTIVES = [
    re.compile(r"(?:总的来说|总而言之|综上所述|简而言之|概括来说|简单来说就是)[，,：:]?\s*"),
    re.compile(r"(?:需要注意的是|值得(?:一提|注意)的是|需要指出的是|需要说明的是|要注意的是)[，,：:]?\s*"),
    re.compile(r"(?m)^\s*首先[，,]\s*"),
    re.compile(r"(?m)^\s*(?:其次|再次|最后|然后)[，,]\s*"),
]

# 书面词 → 口语词：每对带边界反向证据，防构词拆坏。
REPLACEMENTS = [
    (r"(?:^|(?<=[，。；：！？、,.;:!?\s~～(（\[【《“'\"`]))因此", "所以"),
    (r"(?:^|(?<=[，。；：！？、,.;:!?\s~～(（\[【《“'\"`]))然而", "不过"),
    (r"(?<!此)此外", "另外"),
    (r"与此同时", "同时"),
    (r"并且", "而且"),
    (r"是否(?!是|定(?![期时]))", "是不是"),
    # 「即可」：句末/标点前是补语→「就行」；后面还跟动词是连动→「就能」。
    (r"(?<!立)即可(?=[，。；：！？、,.;:!?～~」』）)】》〉”’]|(?:\s*[\r\n]|\s*$))", "就行"),
    (r"(?<!立)即可", "就能"),
    # 「务必」：排除「事务/服务…」复合名词后缀与「必须/必定」连用。
    (r"(?<![事服财务业劳法政医警税])务必(?!须|定|然|将|备)", "一定"),
    (r"较为", "比较"),
    (r"极其", "特别"),
    (r"非常(?![规态见识]|时(?![尚]))", "挺"),
    (r"以及(?!时(?![间候段长]))", "和"),
    # 「若」只换两种高置信位置：整词「倘若/若是」，与分句开头的「若+主语/否定」。
    (r"(?:倘若|假若|如若|设若)是?", "要是"),
    (r"若是", "要是"),
    (r"(?:^|(?<=[，。；：！？、,.;:!?\s但而]))若(?=[你我您他她它咱们各位不])", "要是"),
]
REPLACEMENT_PATTERNS = [(re.compile(a), b) for a, b in REPLACEMENTS]

# AI 陈词：同义反复 / 填充短语 / 营销腔 / 互联网黑话。只收删掉后信息量不变的。
CLICHES = [
    (r"目前现状", "现状"),
    (r"免费赠送", "赠送"),
    (r"必须要", "必须"),
    (r"人为的故意", "故意"),
    (r"从本质上(?:来说|讲)[，,]?", ""),
    (r"从根本上(?:来说|讲|说)[，,]?", ""),
    (r"归根结底[，,]?", ""),
    (r"客观(?:来看|地说)[，,]?", ""),
    (r"严格(?:来说|意义上讲)[，,]?", ""),
    (r"致力于打造", "做"),
    (r"深入探讨", "聊"),
    (r"深入剖析", "分析"),
    (r"全面提升(?=[^，。！？\n]{0,8}(?:效率|质量|能力|水平|体验|速度))", "提高"),
    (r"((?:竞争|商业|技术|品牌|产品|成本))护城河", r"\1优势"),
    (r"第二增长曲线", "新的增长点"),
    (r"全链路", "全流程"),
    (r"破圈", "出圈"),
    (r"引爆点", "爆点"),
    (r"抓手", "办法"),
    (r"心智", "认知"),
]
CLICHE_PATTERNS = [(re.compile(a), b) for a, b in CLICHES]

# 句末空泛升华：「A，为 B 奠定了基础。」只宣布重要性，删到句号为止。
EMPTY_TAIL = re.compile(
    r"[，,；;]\s*(?:这|该|此|它)?[^，。！？；\n]{0,8}?为[^，。！？；\n]{1,20}?"
    r"(?:奠定了基础|指明了方向|开辟了新的篇章|打开了新的大门|注入了新的活力|"
    r"留下了深刻的启示|敲响了警钟)[。！!]?\s*$"
)

# 元叙事标签：「直觉：」「直观理解：」这类先宣布要说什么的引导词。
META_LABEL = re.compile(
    r"(?m)^[ \t]*(?:直觉|直观理解|核心观察是|核心思想是|基本想法是|关键性质|关键等式)[：:][ \t]*"
)

# 聊天口癖：整条消息末尾的句号/感叹号去掉（问号保留），句中不动。
TAIL_PUNCT = re.compile(r"[。！!～~]+$")

# 复述型尾巴：「……，也就是说 XXX」换个说法重复前面，删掉不丢信息。
RESTATEMENT = re.compile(r"[，,]\s*(?:也就是说|换句话说|说白了|简单来说|简单说|具体来说)[^。！？\n]*")

# 顺带一提型插入语：只删引导语，后面真正的内容留着。
ASIDE_LEAD = re.compile(
    r"(?:^|(?<=[。！？\n]))\s*(?:顺便(?:说一下|说一句|提一下|提一句|一提)|顺带(?:一提|说一句))[，,]\s*"
)

SENTENCE_SPLIT = re.compile(r"[^。！？\n]+[。！？]?")


# ---------------------------------------------------------------- 分段保护
def _segments(text):
    """把文本切成 [(是否受保护, 片段)]，受保护段原样保留。"""
    out, pos = [], 0
    for m in PROTECT.finditer(text):
        if m.start() > pos:
            out.append((False, text[pos:m.start()]))
        out.append((True, m.group(0)))
        pos = m.end()
    if pos < len(text):
        out.append((False, text[pos:]))
    return out


# ---------------------------------------------------------------- 规则应用
def scrub_openers_closers(text, at_start=True, at_end=True):
    """开场/收尾套话与转场短语（只在普通正文段上跑）。

    开场只认开头、命中一条就停；收尾只认结尾、命中一条就停
    （与上游 humanizer 同口径：一次只吃一条，不重复扫）。
    """
    if at_start:
        for pat in OPENERS:
            text, hit = pat.subn("", text, count=1)
            if hit:
                break
    if at_end:
        for pat in CLOSERS:
            text, hit = pat.subn("", text, count=1)
            if hit:
                break
    for pat in CONNECTIVES:
        text = pat.sub("", text)
    return text


def scrub_replacements(text):
    """书面词 → 口语词（带边界保护）。"""
    for pat, repl in REPLACEMENT_PATTERNS:
        text = pat.sub(repl, text)
    return text


def scrub_cliches(text):
    """AI 陈词 / 黑话表。"""
    for pat, repl in CLICHE_PATTERNS:
        text = pat.sub(repl, text)
    return text


def scrub_tails(text):
    """空泛升华尾句（换成句号收住）/ 复述尾巴 / 顺带一提插入语 / 元叙事标签。"""
    text = EMPTY_TAIL.sub("。", text)
    text = RESTATEMENT.sub("", text)
    text = ASIDE_LEAD.sub("", text)
    text = META_LABEL.sub("", text)
    return text


def clean_markdown(text):
    """markdown 痕迹：行首 # 标题、成对加粗标记、长破折号、多余空行。"""
    text = re.sub(r"(?m)^[ \t]*#{1,6}[ \t]+", "", text)
    text = BOLD_PAIR.sub(r"\1", text)
    text = re.sub(r"—{2,}", "——", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text


def drop_tail_punct(text, keep_prob=0.15):
    """整条消息末尾标点 probabilistically 保留（真人也会收句号）。"""
    import random

    if TAIL_PUNCT.search(text) and random.random() >= keep_prob:
        return TAIL_PUNCT.sub("", text)
    return text


def clip_sentences(text, limit):
    """只留前 limit 句（句子按 。！？ 或换行切）。limit<=0 不裁。"""
    if limit <= 0:
        return text
    parts = [p for p in SENTENCE_SPLIT.findall(text) if p.strip()]
    if len(parts) <= limit:
        return text
    return "".join(parts[:limit]).rstrip()


def humanize(text, tail_punct=True, clip=0, keep_prob=0.15, allow_empty=False):
    """入口：保护段切出来 → 规则只套普通正文 → 拼回。

    开场套话只认第一段正文的开头，收尾套话只认最后一段正文的结尾
    （与上游 at_start/at_end 同口径）；代码块、行内代码、URL、
    组件标签逐字节保留。规则把整条吃空时默认回落原文
    （宁可不改也不发空消息），allow_empty=True 时允许为空
    （消息链里还有别的组件的场景）。
    """
    if not text or not text.strip():
        return text
    parts = _segments(text)
    prose_idx = [i for i, (protected, _) in enumerate(parts) if not protected]
    if not prose_idx:
        return text
    first, last = prose_idx[0], prose_idx[-1]
    for i in prose_idx:
        protected, seg = parts[i]
        seg = scrub_openers_closers(seg, at_start=(i == first), at_end=(i == last))
        seg = scrub_replacements(seg)
        seg = scrub_cliches(seg)
        seg = scrub_tails(seg)
        seg = clean_markdown(seg)
        if clip:
            seg = clip_sentences(seg, clip)
        parts[i] = (protected, seg)
    result = "".join(seg for _, seg in parts)
    result = re.sub(r"\n{3,}", "\n\n", result).strip()
    if tail_punct:
        result = drop_tail_punct(result, keep_prob=keep_prob)
    if result.strip():
        return result
    return "" if allow_empty else text