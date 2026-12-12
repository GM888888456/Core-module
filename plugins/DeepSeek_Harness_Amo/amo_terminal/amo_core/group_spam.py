# -*- coding: utf-8 -*-
"""群聊广告识别（2026-12-04）。

场景：哔哩哔哩互助群 00:26「https://b23.tv/xxxx 互赞二连三连截图看到秒回」，
她本来在睡觉，还是被这条拉起来写了回话（然后漏了一句「不回应这条」）。

判据刻意窄，宁可漏也不吞正常聊天：

- 强词（互赞/互粉/求三连/点赞截图/看到秒回…）出现即算广告；
- 弱词（点赞/投币/关注/转发/截图/三连…）要 ≥2 个、且带链接才算；
- 超过 120 字的长消息一律不当广告（那是在真说话）。

调用方还要自己排除两种情况：私聊、@/点名她的消息、以及恋人本人发的——
那三种哪怕长得像广告也得进主模型。
"""

from __future__ import annotations

import re

#: 长过这个字数就不是广告，是真在说话。
MAX_LEN = 120

STRONG_WORDS = (
    "互赞", "互关", "互粉", "互推", "求赞", "求三连", "求关注", "求转发",
    "一键三连", "点赞截图", "看到秒回", "截图秒回", "已赞求回", "互评",
)
WEAK_WORDS = (
    "点赞", "投币", "收藏", "关注", "转发", "截图", "三连", "二连",
    "b23.tv", "bilibili.com", "复制打开", "小程序",
)
_LINK_RE = re.compile(r"(?:https?://|b23\.tv|bilibili\.com|www\.)", re.I)
#: 「求一波三连」「帮我点个赞」这类讨要句式（只管求量，不碰「给你点个赞」）。
_ASK_RE = re.compile(
    r"(?:求|麻烦|拜托|帮)[^，。！？\n]{0,4}(?:三连|点赞|点个赞|关注|转发|投币)"
)


def looks_like_spam(text):
    """返回命中原因；``""`` 表示不是广告。"""
    body = str(text or "").strip()
    if not body or len(body) > MAX_LEN:
        return ""
    for word in STRONG_WORDS:
        if word in body:
            return "互赞/求关注"
    if _ASK_RE.search(body):
        return "求赞/求三连"
    weak = sum(1 for word in WEAK_WORDS if word in body)
    if _LINK_RE.search(body) and weak >= 2:
        return "广告链接"
    return ""


__all__ = ["looks_like_spam", "MAX_LEN", "STRONG_WORDS", "WEAK_WORDS"]
