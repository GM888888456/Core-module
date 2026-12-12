# -*- coding: utf-8 -*-
"""发动态/评论前的隐私闸门。

默认口径（开发方案）：用户私密信息、私人聊天内容，默认禁止公开。

宁可少发一条，也不要把他/她的住址、钱、联系方式、私聊内容发到 QQ 空间。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable

_URL_RE = re.compile(r"(https?://|www\.)", re.I)
_CONTACT_RE = re.compile(r"(?<!\d)\d{6,}(?!\d)")          # QQ / 群号 / 手机号 / 证件
_MONEY_RE = re.compile(r"([¥￥]\s*\d|\d+(?:\.\d+)?\s*(?:元|块钱?|万|千|角))")
_ADDRESS_RE = re.compile(r"(家庭住址|住址|门牌|小区名|我家在|住在.{0,8}[路街号栋室])")
_PRIVATE_SOURCE_RE = re.compile(r"(他跟我说|他发我|私聊|私信|聊天记录|微信里|群里说|他让我)")
_SECRET_RE = re.compile(r"(密码|验证码|身份证|银行卡|token|api[_-]?key)", re.I)
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

MAX_LENGTH = 1000


@dataclass(frozen=True)
class PrivacyResult:
    ok: bool
    reason: str = ""

    def __bool__(self) -> bool:
        return bool(self.ok)


class PrivacyFilter:
    def __init__(self, extra_words: Iterable[str] = ()):
        self.extra_words = [str(item).strip() for item in (extra_words or ())
                            if str(item).strip()]

    def check(self, text, *, source_is_private=False) -> PrivacyResult:
        body = str(text or "").strip()
        if not body:
            return PrivacyResult(False, "内容是空的")
        if len(body) > MAX_LENGTH:
            return PrivacyResult(False, "太长了（超过 %d 字）" % MAX_LENGTH)
        if source_is_private:
            return PrivacyResult(False, "来源是私聊内容，不能公开")
        if _CONTROL_RE.search(body):
            return PrivacyResult(False, "含控制字符")
        if _URL_RE.search(body):
            return PrivacyResult(False, "不要发链接")
        if _CONTACT_RE.search(body):
            return PrivacyResult(False, "含 QQ/群号/手机号这类长串数字")
        if _MONEY_RE.search(body):
            return PrivacyResult(False, "含具体金额（钱的事不公开）")
        if _ADDRESS_RE.search(body):
            return PrivacyResult(False, "含住址信息")
        if _PRIVATE_SOURCE_RE.search(body):
            return PrivacyResult(False, "像是私人聊天里的内容")
        if _SECRET_RE.search(body):
            return PrivacyResult(False, "含密码/证件/密钥这类敏感词")
        for word in self.extra_words:
            if word in body:
                return PrivacyResult(False, "含配置里禁发的词：%s" % word)
        return PrivacyResult(True, "")
