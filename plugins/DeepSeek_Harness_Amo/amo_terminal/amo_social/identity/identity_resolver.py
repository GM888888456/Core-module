# -*- coding: utf-8 -*-
"""「这句话里有没有叫她」——只做识别，不做要不要回的决定。

**身份命中 ≠ 受话。** 这里返回 ``kind="call"`` 只是「像是冲她喊」，
最终回不回仍由现有群聊链路（全文进主模型 + 她自己写 SPEAK）决定。

判定口径：

- call：开头呼语（「沫沫，在吗」「沫沫你怎么看」）、@ 她、叫/喊/找 + 名字；
- mention：第三方讨论（「我觉得沫沫很可爱」「她叫沫沫」「沫沫和晓沫谁好看」）；
- none：没命中。

保守优先：拿不准就算 mention，绝不因为出现名字就当成在叫她。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Optional

_INVISIBLE = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff"), None)
_SPACE_RE = re.compile(r"\s+")

_LEAD_PUNCT = "，,、。.!！?？~～…:：;；\"'“”‘’()（）[]【】<>《》 \t\n@＠"

_VOCATIVE_AFTER = re.compile(
    r"^(?:[\s，,、。.!！?？~～…:：;；]|你|您|在吗|在不在|在么|喂|啊|呀|哦|呢|"
    r"出来|过来|来一下|快来|别|帮|给|看看|听听|说说|讲|今天|明天|晚上|早上|中午|"
    r"要不要|一起|怎么|为啥|为什么|觉得|知道|还不|又)"
)

_MENTION_AFTER = re.compile(
    r"^(?:的|是|和|与|跟|比|谁|是不是|挺|很|真|太|好|可爱|好看|漂亮|怎么样|如何|"
    r"以前|从前|原来|这个|那个|她|他)"
)

_DISCUSS_BEFORE = re.compile(
    r"(?:我觉得|我感觉|我认为|我觉着|感觉|认为|听说|他们说|你们觉得|大家觉得|"
    r"以前|从前|原来|曾经|那个名字|这名字|名字|和|与|跟|比|谁|是不是|挺|很|真|太|"
    r"好|可爱|好看|漂亮|怎么样|如何)\s*$"
)

_INTRO_BEFORE = re.compile(
    r"(?:她|他|它|名字|昵称|外号|以前|从前|原来)\s*(?:叫|叫做|是)\s*$"
)

_SUMMON_BEFORE = re.compile(r"(?:@|＠|艾特|叫|喊|找)\s*$")


@dataclass(frozen=True)
class IdentityMatch:
    matched: bool
    matched_alias: Optional[str] = None
    alias_type: Optional[str] = None
    is_current_nickname: bool = False
    match_position: Optional[str] = None
    identity_version: int = 1
    kind: str = "none"          # call / mention / none
    reason: str = ""
    same_name_risk: bool = False

    @property
    def is_call(self) -> bool:
        return self.kind == "call"

    @property
    def is_mention(self) -> bool:
        return self.kind == "mention"

    def __bool__(self) -> bool:
        return bool(self.matched)

    def to_dict(self) -> dict[str, Any]:
        return {
            "matched": self.matched,
            "matched_alias": self.matched_alias,
            "alias_type": self.alias_type,
            "is_current_nickname": self.is_current_nickname,
            "match_position": self.match_position,
            "identity_version": self.identity_version,
            "kind": self.kind,
            "reason": self.reason,
            "same_name_risk": self.same_name_risk,
        }


def normalize_text(text) -> str:
    return _SPACE_RE.sub(" ", str(text or "").translate(_INVISIBLE)).strip()


def _find(body: str, alias: str) -> int:
    if not alias:
        return -1
    if alias.isascii():
        return body.lower().find(alias.lower())
    return body.find(alias)


def _is_start(body: str, index: int) -> bool:
    return not body[:index].strip(_LEAD_PUNCT)


def _classify(body: str, index: int, alias: str) -> tuple[str, str]:
    before = body[:index]
    after = body[index + len(alias):]
    if _INTRO_BEFORE.search(before[-12:]):
        return "mention", "introduced"
    if _DISCUSS_BEFORE.search(before[-10:]):
        return "mention", "discussed_before"
    if _MENTION_AFTER.match(after):
        return "mention", "discussed_after"
    if _is_start(body, index):
        if not after.strip():
            return "call", "vocative_only"
        if _VOCATIVE_AFTER.match(after):
            return "call", "vocative"
        return "mention", "ambiguous_start"
    if _SUMMON_BEFORE.search(before[-6:]):
        return "call", "summoned"
    return "mention", "mentioned"


class IdentityResolver:
    def resolve(self, text, *, names, current_nickname="", identity_version=1,
                alias_types=None, self_uid="", at_uids=(), sender_uid="",
                sender_name="") -> IdentityMatch:
        body = normalize_text(text)
        version = int(identity_version or 1)
        cleaned = []
        for name in names or ():
            value = normalize_text(name)
            if value and value not in cleaned:
                cleaned.append(value)
        if current_nickname:
            current = normalize_text(current_nickname)
            if current and current not in cleaned:
                cleaned.insert(0, current)
        cleaned = [item for item in cleaned if len(item) >= 1]
        cleaned.sort(key=len, reverse=True)

        at_set = {str(item) for item in (at_uids or ()) if str(item)}
        at_self = bool(self_uid) and str(self_uid) in at_set
        at_other = bool(at_set) and not at_self

        if at_self:
            alias = current_nickname or (cleaned[0] if cleaned else None)
            return IdentityMatch(True, alias or None,
                                 (alias_types or {}).get(alias or ""),
                                 bool(alias and alias == current_nickname),
                                 "at", version, "call", "at_self")

        if not body or not cleaned:
            return IdentityMatch(False, None, None, False, None, version, "none", "empty")

        for alias in cleaned:
            index = _find(body, alias)
            if index < 0:
                continue
            kind, reason = _classify(body, index, alias)
            same_name = False
            if at_other and kind == "call":
                kind, reason = "mention", "at_other_uid"
            sender = normalize_text(sender_name)
            if (kind == "call" and sender and sender == alias
                    and str(sender_uid or "") and str(sender_uid) != str(self_uid or "")):
                kind, reason, same_name = "mention", "same_name_member", True
            types = alias_types or {}
            return IdentityMatch(
                matched=True,
                matched_alias=alias,
                alias_type=types.get(alias),
                is_current_nickname=bool(current_nickname and alias == normalize_text(current_nickname)),
                match_position=("start" if _is_start(body, index) else "middle"),
                identity_version=version,
                kind=kind,
                reason=reason,
                same_name_risk=same_name,
            )

        if at_other:
            return IdentityMatch(False, None, None, False, None, version, "none", "at_other_uid")
        return IdentityMatch(False, None, None, False, None, version, "none", "not_found")
