# -*- coding: utf-8 -*-
"""拍照元话剥离（2026-12-07 用户口径）。

用户原话：「拍照不用发送给你拍的这个元话」——发照片就发照片，
别在正文里带「给你拍的／拍好了／给你发」这类**拍照元话**（描述"我在给你拍照"
这个动作本身的话）。照片本身照发，只剥元话那句。

确定性规则、不调模型、fail-open（出错用原文）。
"""
import re

# 拍照元话模式：描述「拍照/发照片」这个动作本身的客套话。
# 只认"给你拍的/拍好了/给你发(照片)/拍了(一张)/给你看"这类元话，
# 不碰正文里其他含"拍/照片"的正常句子（如"这张照片是在贵阳拍的"保留）。
_PHOTO_META_RE = re.compile(
    r"给你拍的(?:一张)?(?:照片|图)?"
    r"|拍好了(?:给你看|发你)?"
    r"|给你发(?:一张|个)?(?:照片|图)"
    r"|拍了(?:一张|个)(?:照片|图)(?:给你|发你)?"
    r"|照片给你拍好了"
    r"|给你看(?:看)?(?:照片|图)"
)

# 剥完元话可能留下的孤标点/空格，收一下。
_TRAIL_PUNCT_RE = re.compile(r"[，,、；;]\s*(?=[。！？!?])")


def strip_photo_meta(text):
    """剥掉拍照元话。返回 (新文本, 命中的元话列表)。fail-open：出错返回原文。"""
    try:
        if not text or not isinstance(text, str):
            return text, []
        hits = _PHOTO_META_RE.findall(text)
        if not hits:
            return text, []
        new = _PHOTO_META_RE.sub("", text)
        # 元话常独立成句（「给你拍的。」），剥掉后收孤标点/空格。
        new = _TRAIL_PUNCT_RE.sub("", new)
        new = re.sub(r"[，,、；;]\s*[，,、；;]+", "，", new)
        new = re.sub(r"^[，,、；;\s]+", "", new)
        new = re.sub(r"[，,、；;\s]+$", "", new)
        # 整句被剥空（这句就是元话）→ 返回空，调用方据此不发这句正文。
        return new.strip(), hits
    except Exception:
        return text, []


__all__ = ["strip_photo_meta"]