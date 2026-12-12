# -*- coding: utf-8 -*-
"""回复文本的切分与比较（原来散在 main.py 顶上，2026-11-28 拆出来）。

这些东西和插件状态无关，全是纯函数：

- 语音伪标签：`_strip_voice_tags` / `split_voice_tag`（模型偶尔直接吐 <astrbot_speak>）
- 句子比较：`_norm_sentence` / `_bigrams` / `_cover_ratio` / `same_sentence`（防复读）
- 分段：`segment_text` 及其掩码/切分工具（标点、括号、引用不能被切坏）
- 打字停顿：`typing_delay_ms`

拆出来的理由：main.py 的类已经 3200 行，这几十个纯函数塞在最前面，改切分规则要在
4000 行文件里翻。行为一个字都没改——回归用 `tests/test_text_split.py` 对着
`tests/golden_text_split.json`（重构前从旧 main.py 现算出来的输出）逐条比对。

注意：`__all__` 里带下划线的名字是给 `from .amo_core.text_split import *` 用的，
main.py 当年就是这么用的（`_strip_voice_tags` 等在模块里被直接引用），别删。
"""

from __future__ import annotations

import difflib
import random
import re

# 这两个是仓库里既有的纯函数，不复制一份：
# - strip_pseudo_tags：剥模型当正文吐出来的控制标签（text_clean.py，纯标准库）
# - to_int：`segment_text` 解析参数用（amo_core/util.py）
try:  # 包内加载（AstrBot 的正常方式）
    from ..text_clean import strip_pseudo_tags
except ImportError:  # 插件根在 sys.path 上时
    from text_clean import strip_pseudo_tags  # type: ignore
try:
    from .numutil import to_int
except ImportError:
    from amo_core.numutil import to_int  # type: ignore

__all__ = [
    "_PAIRS",
    "_STRONG",
    "_TRIM",
    "_VOICE_TAG_OPEN_RE",
    "_VOICE_TAG_RE",
    "_WEAK",
    "_bigrams",
    "_cover_ratio",
    "_cut",
    "_is_pure_ellipsis",
    "_mask_with_placeholders",
    "_norm_sentence",
    "_protect_mask",
    "_protected_ranges",
    "_split_regex",
    "_strip_voice_tags",
    "same_sentence",
    "segment_text",
    "split_voice_tag",
    "strip_tail_weak",
    "typing_delay_ms",
    "typing_gap_ms",
    "typing_gap_seconds",
]


_VOICE_TAG_OPEN_RE = re.compile(r"<(?:astrbot_speak|amo_speak)\b([^>]*)>", re.I)


_VOICE_TAG_RE = re.compile(r"</?(?:astrbot_speak|amo_speak)\b[^>]*>", re.I)


def _strip_voice_tags(text: str) -> str:
    """模型偶尔不调 amo_speak 工具，直接输出 <astrbot_speak text="..."> 这种伪标签。
    这里只取要念的那句话，别把标签念出来，也别让整条回复消失。"""
    body = str(text or "")
    m = _VOICE_TAG_OPEN_RE.search(body)
    if m:
        attr = m.group(1) or ""
        am = re.search(r'text\s*=\s*"([^"]*)"', attr) or re.search(r"text\s*=\s*'([^']*)'", attr)
        if am and am.group(1).strip():
            return strip_pseudo_tags(am.group(1).strip())
        tail = body[m.end():]
        close = re.search(r"</(?:astrbot_speak|amo_speak)>", tail, re.I)
        if close:
            return strip_pseudo_tags(tail[: close.start()].strip())
    return strip_pseudo_tags(_VOICE_TAG_RE.sub("", body))


def split_voice_tag(text: str) -> tuple[str, str]:
    """把模型写出来的 ``<astrbot_speak text="…">`` 伪标签拆成两半。

    返回 ``(要念的那句, 标签以外剩下的正文)``；没有标签时返回 ``("", 原文)``。
    模型偶尔不调 amo_speak 工具，直接把标签写进正文——标签绝不能进聊天
    （群里只会显示成一串代码），但整条回复也不能因此消失。
    """
    body = str(text or "")
    if not _VOICE_TAG_OPEN_RE.search(body):
        return "", body
    return _strip_voice_tags(body), strip_pseudo_tags(_VOICE_TAG_RE.sub("", body)).strip()


def _norm_sentence(value) -> str:
    """比较用：去掉标点、空白和表情，只留字。"""
    return re.sub(r"[\W_]+", "", str(value or ""))


def _bigrams(text: str) -> set:
    value = _norm_sentence(text)
    if len(value) < 2:
        return {value} if value else set()
    return {value[index:index + 2] for index in range(len(value) - 1)}


def _cover_ratio(short: str, longer: str) -> float:
    """短句的 bigram 有多少出现在长句里（0~1）。"""
    a, b = _bigrams(short), _bigrams(longer)
    if not a or not b:
        return 0.0
    return len(a & b) / float(len(a))


def same_sentence(a, b, threshold=0.8) -> bool:
    """两句是不是同一句。

    2026-11-18 16:00：她调 amo_speak 念了「还在跟同事扯接口…」，四秒后守护
    又把同一句当文字发了一遍，群里就是语音 + 同一条文字。语音插件念过的句子，
    正文不该再发；只做去重判断，不改变任何说话逻辑。
    """
    na, nb = _norm_sentence(a), _norm_sentence(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    short, longer = (na, nb) if len(na) <= len(nb) else (nb, na)
    # 太短的一句（「好」「嗯」）不做包含/相似判断，免得把真回复误吞
    if len(short) < 8:
        return False
    if short in longer:
        return True
    # 换了个说法的同一句：语音念「小k这名字叫着倒顺口，你俩是早就认识的呀」，
    # 正文写「小k这名字叫着倒挺顺口」—— difflib 只有 0.67，但短句几乎被完全覆盖。
    if len(short) >= 6 and _cover_ratio(short, longer) >= 0.75:
        return True
    try:
        return difflib.SequenceMatcher(None, na, nb).ratio() >= threshold
    except Exception:
        return False


_PAIRS = {
    "《": "》", "〈": "〉", "“": "”", "‘": "’", "「": "」", "『": "』",
    "（": "）", "(": ")", "【": "】", "〔": "〕", "[": "]", "{": "}",
}


# 2026-11-26（用户口径）：破折号也是断句点——「……再给你拍——也就你有这个面子」
# 该切成两条发，而不是憋在一个气泡里。
_STRONG = "。！？!?…\n—–"


_WEAK = "，,、；;：:~～"


_TRIM = " \t\r\n。！？!?…，,、；;：:~～"


# 2026-12-06（Agent8：气泡断句）：真人发消息不在气泡尾留逗号/分号/冒号——
# 留着就像句子被拦腰切断、没说完。句末语气标点（。！？!?…）和语气符（~～）不在此列。
_TAIL_STRIP = "，,、；;：:"


def strip_tail_weak(text):
    """去掉 clause 尾部的逗号/顿号/分号/冒号（可重复，「好吧，，」→「好吧」）。

    句末的 。！？!?… 和语气符 ~～ 一律不动——问号感叹号是有语义的，
    波浪号是语气；只清「书面标点被硬切后留下的尾巴」。
    """
    s = str(text or "")
    while s and s[-1] in _TAIL_STRIP:
        s = s[:-1]
    return s


# 2026-12-06（用户反馈：省略号单独气泡）：真人打字「……」「…」是单独一个气泡
# （打字顿一下再发），不是跟在句末（「当没听见，……」）。… 本来就是强断句点，
# 但切出来的纯省略号碎片会被「纯标点碎片挂回上一句」规则粘回前一条，于是
# 「……」永远跟在句尾。这里让纯省略号段独立成条、句末省略号单列。
_ELLIPSIS_TAIL_RE = re.compile(r"…+$")


def _is_pure_ellipsis(seg):
    """是不是纯省略号气泡：「…」「……」「………」单独成段（不含其他字符）。"""
    s = str(seg or "").strip()
    return bool(s) and all(ch == "…" for ch in s)


def _protect_mask(text):
    length = len(text)
    mask = [False] * length

    def mark(start, end):
        for index in range(max(0, start), min(length, end)):
            mask[index] = True

    for match in re.finditer(r"```.*?```", text, re.S):
        mark(match.start(), match.end())
    for match in re.finditer(r"`[^`\n]+`", text):
        mark(match.start(), match.end())
    for match in re.finditer(r"https?://[^\s]+", text):
        mark(match.start(), match.end())

    index = 0
    while index < length:
        char = text[index]
        closer = _PAIRS.get(char)
        if closer:
            depth = 1
            scan = index + 1
            while scan < length:
                if text[scan] == char:
                    depth += 1
                elif text[scan] == closer:
                    depth -= 1
                    if depth == 0:
                        break
                scan += 1
            if scan < length:
                mark(index, scan + 1)
                index = scan + 1
                continue
            mark(index, length)
            break
        index += 1
    return mask


def _cut(text, mask, delimiters, min_keep=0):
    parts = []
    start = 0
    for index, char in enumerate(text):
        if mask[index]:
            continue
        if char in delimiters and (index + 1 - start) >= min_keep:
            parts.append(text[start:index + 1])
            start = index + 1
    parts.append(text[start:])
    return parts


def _protected_ranges(text):
    mask = _protect_mask(text)
    ranges = []
    start = None
    for index, flag in enumerate(mask):
        if flag and start is None:
            start = index
        elif not flag and start is not None:
            ranges.append((start, index))
            start = None
    if start is not None:
        ranges.append((start, len(mask)))
    return ranges


def _mask_with_placeholders(text):
    ranges = _protected_ranges(text)
    if not ranges:
        return text, {}
    pieces = []
    placeholders = {}
    last = 0
    for index, (start, end) in enumerate(ranges):
        pieces.append(text[last:start])
        token = "\x00%d\x00" % index
        placeholders[token] = text[start:end]
        pieces.append(token)
        last = end
    pieces.append(text[last:])
    return "".join(pieces), placeholders


def _split_regex(text, pattern, protect_pairs=True):
    if not pattern:
        return None
    masked, placeholders = _mask_with_placeholders(text) if protect_pairs else (text, {})
    try:
        compiled = re.compile(pattern)
    except re.error:
        return None
    pieces = []
    last = 0
    for match in compiled.finditer(masked):
        end = match.end()
        if end <= last:
            continue
        pieces.append(masked[last:end])
        last = end
    pieces.append(masked[last:])
    restored = []
    for piece in pieces:
        value = piece
        for token, original in placeholders.items():
            value = value.replace(token, original)
        value = value.strip()
        if value:
            restored.append(value)
    return restored


def segment_text(text, keep_punc=True, min_len=6, max_len=42, max_segments=4,
                 mode="punct", split_chars="", regex_pattern="", protect_pairs=True,
                 strip_tail=False):
    """按标点符号或正则分段；成对符号、代码块、URL 内部不会被切开。

    mode="punct" 时按 segment_split_chars + 内置标点分段；
    mode="regex" 时按 segment_regex 分段，失败自动回退到标点模式。

    strip_tail=True（真人微信模式，main.py 的气泡切分用）：
    - 「；;」升格为强断句点——分号是书面标点，口语里见到就该断开；
    - 长句按逗号兜底切时放宽 min_keep（max_len//4），宁可多切几条
      完整自然的小句，不拖一条带逗号的中段；
    - 每条收尾的逗号/顿号/分号/冒号去掉（strip_tail_weak），
      气泡不再以「，」「；」结尾；句末 。！？!?… 与 ~～ 保留。
    默认 False，旧行为逐字不变（golden 基线）。
    """
    text = (text or "").replace("\r\n", "\n").strip()
    if not text:
        return []
    min_len = max(1, to_int(min_len, 6))
    max_len = max(min_len + 1, to_int(max_len, 42))
    max_segments = max(1, to_int(max_segments, 4))
    _strong_base = _STRONG + ("；;" if strip_tail else "")
    _weak_keep = max(4, max_len // 4) if strip_tail else max(4, max_len // 2)

    pieces = None
    if str(mode).lower() == "regex" and regex_pattern:
        pieces = _split_regex(text, regex_pattern, protect_pairs)
    if pieces is None:
        extra = "".join(char for char in str(split_chars or "") if char not in "\r\n")
        strong = "".join(dict.fromkeys(_strong_base + extra))
        mask = _protect_mask(text) if protect_pairs else [False] * len(text)
        pieces = []
        for part in _cut(text, mask, strong):
            part = part.strip()
            if not part:
                continue
            if len(part) > max_len:
                sub_mask = _protect_mask(part) if protect_pairs else [False] * len(part)
                pieces.extend(_cut(part, sub_mask, _WEAK, min_keep=_weak_keep))
            else:
                pieces.append(part)

    normalized = []
    for part in pieces or []:
        part = str(part).strip()
        if not part:
            continue
        if len(part) > max_len:
            sub_mask = _protect_mask(part) if protect_pairs else [False] * len(part)
            normalized.extend(_cut(part, sub_mask, _WEAK, min_keep=_weak_keep))
        else:
            normalized.append(part)
    pieces = normalized

    segments = []
    for part in pieces:
        seg = part.strip()
        # 破折号当断句点时，气泡首尾不该留着「——」
        seg = seg.strip("—–").strip()
        if not keep_punc:
            seg = seg.strip(_TRIM)
        if seg:
            segments.append(seg)
    if not segments:
        return []

    # 2026-12-06（用户反馈：省略号单独气泡）：真人打字「……」「…」是单独一个
    # 气泡（打字顿一下再发），不跟在句尾（「当没听见，……」）。… 本来就是强
    # 断句点，但切出来的纯省略号碎片会被下面「纯标点碎片挂回上一句」粘回前
    # 一条，于是「……」永远跟在句尾。按顺序过一遍：
    # - 段尾带省略号、且前头有实义内容、且（头以小句标点收尾 / 省略号一直
    #   延到全文末尾）→ 省略号单列成段：「当没听见，……」→「当没听见，」+「……」；
    #   「他走了……」→「他走了」+「……」；
    # - 句中打顿的省略号（头不带标点、后面还有正文，「我……我不知道」）不拆，
    #   保持旧行为跟前一截粘着；
    # - 纯省略号段：跟在拆出来的省略号后就并进同一气泡（强断句把「……」切成
    #   两个「…」，这里还原）；跟在打顿省略号后就粘回它；全文开头才独立。
    _BOUNDARY_PUNCT = "，,、；;：。！？!?"
    _suffix_pure = [True] * (len(segments) + 1)
    for _cursor in range(len(segments) - 1, -1, -1):
        _suffix_pure[_cursor] = (_is_pure_ellipsis(segments[_cursor])
                                 and _suffix_pure[_cursor + 1])
    out = []
    for _i, _seg in enumerate(segments):
        if _is_pure_ellipsis(_seg):
            if out and _is_pure_ellipsis(out[-1]):
                out[-1] += _seg
            elif out and out[-1].endswith("…"):
                out[-1] += _seg
            else:
                out.append(_seg)
            continue
        _m = _ELLIPSIS_TAIL_RE.search(_seg)
        if _m and _m.start() > 0:
            _head = _seg[:_m.start()]
            if _head.strip(_TRIM) and (
                    _head[-1] in _BOUNDARY_PUNCT or _suffix_pure[_i + 1]):
                out.append(_head)
                out.append(_m.group())
                continue
        out.append(_seg)
    segments = out

    # 纯标点碎片（「真的？！」里被切出来的「！」）挂回上一句，别单独成条。
    # 2026-12-06：纯省略号段除外——「……」是真人单独发的气泡，不挂回去。
    glued = []
    for seg in segments:
        if (glued and all(char in _TRIM for char in seg)
                and not _is_pure_ellipsis(seg)):
            glued[-1] = glued[-1] + seg
            continue
        glued.append(seg)
    segments = glued

    # 2026-12-12（用户口径：「这种和—应该也要分段啊」）：破折号断句点不被
    # 字数下限吞并——「分段不完美，像——这种和——应该也要分段啊？」要切成
    # 三个气泡；否则「这种和」这类短碎片被 min_len 并回，破折号断句白切。
    _dash_gaps = set()
    try:
        _pos = 0
        _spans = []
        for _seg in segments:
            _idx = text.find(_seg, _pos)
            if _idx < 0:
                _spans = None
                break
            _spans.append((_idx, _idx + len(_seg)))
            _pos = _idx + len(_seg)
        if _spans:
            for _i in range(len(_spans) - 1):
                _gap = text[_spans[_i][1]:_spans[_i + 1][0]]
                if "—" in _gap or "–" in _gap:
                    _dash_gaps.add(_i)
    except Exception:
        _dash_gaps = set()

    index = 0
    while len(segments) > 1 and index < len(segments):
        if len(segments[index]) < min_len:
            if _is_pure_ellipsis(segments[index]):
                # 纯省略号气泡虽短但是有意的停顿，不被字数下限吞并
                index += 1
                continue
            if index in _dash_gaps:
                # 与下一条之间原文是破折号断句：保留独立气泡，不并
                index += 1
                continue
            if index + 1 < len(segments):
                if not _is_pure_ellipsis(segments[index + 1]):
                    segments[index + 1] = segments[index] + segments[index + 1]
                    del segments[index]
                    continue
                # 下一条是纯省略号气泡：不往它里并，否则省略号又被粘回句子
                index += 1
                continue
            # 末条太短：并回上一条；上一条是纯省略号气泡时不并（同上）
            if index >= 1 and not _is_pure_ellipsis(segments[index - 1]) \
                    and (index - 1) not in _dash_gaps:
                segments[index - 1] = segments[index - 1] + segments[index]
                del segments[index]
            break
        index += 1

    while len(segments) > max_segments:
        best = 0
        best_len = None
        fallback = 0
        fallback_len = None
        for cursor in range(len(segments) - 1):
            total = len(segments[cursor]) + len(segments[cursor + 1])
            if fallback_len is None or total < fallback_len:
                fallback_len = total
                fallback = cursor
            # 优先并不含纯省略号气泡的相邻对（省略号是独立气泡）；
            # 所有对都含省略号时按原规则并，否则减不到 max_segments 条
            if not (_is_pure_ellipsis(segments[cursor])
                    or _is_pure_ellipsis(segments[cursor + 1])):
                if best_len is None or total < best_len:
                    best_len = total
                    best = cursor
        if best_len is None:
            best = fallback
        segments[best] = segments[best] + segments[best + 1]
        del segments[best + 1]

    if strip_tail:
        # 合并完再去尾：气泡不以「，」「；」「、」「：」结尾（真人不这么发消息）
        segments = [strip_tail_weak(seg) for seg in segments]

    return [seg for seg in segments if seg][:max_segments]


def typing_delay_ms(text, base=700, per_char=400, cap=20000):
    """按回复字数模拟打字时间，越长的回复停顿越久；标点再补一点。"""
    clean = re.sub(r"\s+", "", str(text or ""))
    chars = len(clean)
    pauses = (
        clean.count("。") + clean.count("！") + clean.count("？")
        + clean.count("!") + clean.count("?") + clean.count("…")
    )
    commas = clean.count("，") + clean.count(",") + clean.count("、")
    value = base + chars * per_char + pauses * 70 + commas * 35
    value = min(value, cap)
    value = max(200, value * random.uniform(0.85, 1.2))
    return int(value)


#: 段间打字间隔的默认窗口（毫秒）。多条气泡之间只补一个「像打字」的短停顿，
#: 不用整条延迟（那由 typing_delay_ms / typing_rhythm 管），钳在 1~3 秒。
GAP_MIN_MS = 1000
GAP_MAX_MS = 3000


def typing_gap_ms(text, base=800, per_char=120, cap=GAP_MAX_MS,
                  min_ms=GAP_MIN_MS, max_ms=GAP_MAX_MS):
    """两条气泡之间的打字间隔（毫秒）。

    2026-12-06（用户反馈：多条气泡瞬间连发，很逆天）：发送路径以前没有给
    「段与段之间」补一个可靠的打字停顿。这里按「这一条自己的字数」算间隔，
    再钳进 [min_ms, max_ms]（默认 1~3 秒）——比 typing_delay_ms 的整条延迟短，
    专门给分段发送用；字越多停得越久，但不会超过 max_ms。
    """
    ms = typing_delay_ms(text, base=base, per_char=per_char, cap=cap)
    return int(max(min_ms, min(max_ms, ms)))


def typing_gap_seconds(text, simulate=True, min_s=GAP_MIN_MS / 1000.0,
                       max_s=GAP_MAX_MS / 1000.0):
    """这一条气泡发出前的「打字间隔」下限（秒）。

    ``simulate=False``（配置 typing_simulate 关）时返回 0.0，不加人工间隔；
    否则至少 min_s、至多 max_s（默认 1~3 秒）。发送循环拿它当每段的保底间隔，
    杜绝瞬间连发。纯函数，可在服务器/单测里直接跑。
    """
    if not simulate:
        return 0.0
    try:
        ms = typing_gap_ms(text, cap=int(max_s * 1000), max_ms=int(max_s * 1000))
    except Exception:
        ms = int(min_s * 1000)
    try:
        return max(min_s, min(max_s, float(ms) / 1000.0))
    except Exception:
        return min_s
