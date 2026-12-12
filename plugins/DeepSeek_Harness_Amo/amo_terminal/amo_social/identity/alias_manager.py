# -*- coding: utf-8 -*-
"""别名表：哪些叫法算在叫她。

四类（写进 alias_type）：

- current     当前 QQ 昵称
- historical  历史昵称（改过名之后旧的自动进来）
- preferred   常用称呼（人格昵称、她认同的叫法）
- custom      用户手动加的

排序规则：current → preferred → custom → historical；同类型里长的在前，
这样「沫沫子」不会被「沫沫」抢先匹配。
"""

from __future__ import annotations

import re

from ..storage.identity_repository import (
    ALIAS_CURRENT,
    ALIAS_CUSTOM,
    ALIAS_HISTORICAL,
    ALIAS_PREFERRED,
    ALIAS_TYPES,
)

_INVISIBLE = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff"), None)
_SPACE_RE = re.compile(r"\s+")
_BAD_CHARS = set("<>[]{}|\\/`$%^{}~")


class AliasManager:
    MAX_LEN = 32

    def __init__(self, repo):
        self.repo = repo

    # ---------- 清洗 ----------
    @staticmethod
    def normalize(alias) -> str:
        text = str(alias or "").translate(_INVISIBLE)
        text = _SPACE_RE.sub(" ", text).strip()
        text = text.lstrip("@＠").strip()
        return text

    @classmethod
    def is_valid(cls, alias) -> bool:
        text = cls.normalize(alias)
        if not text or len(text) > cls.MAX_LEN:
            return False
        if text.lower() in {"null", "none", "nan"}:
            return False
        if any(ch in _BAD_CHARS for ch in text):
            return False
        # 至少有一个中文/字母/数字，纯标点或纯 emoji 不算称呼
        if not re.search(r"[\u4e00-\u9fa5A-Za-z0-9]", text):
            return False
        return True

    # ---------- 读 ----------
    def names(self, account_id) -> list[str]:
        seen, result = set(), []
        identity = self.repo.get(account_id)
        if identity and identity.current_nickname:
            seen.add(identity.current_nickname)
            result.append(identity.current_nickname)
        for item in self.repo.aliases(account_id):
            alias = self.normalize(item.alias)
            if alias and alias not in seen:
                seen.add(alias)
                result.append(alias)
        return result

    def alias_types(self, account_id) -> dict[str, str]:
        mapping = {}
        identity = self.repo.get(account_id)
        if identity and identity.current_nickname:
            mapping[identity.current_nickname] = ALIAS_CURRENT
        for item in self.repo.aliases(account_id):
            alias = self.normalize(item.alias)
            if alias and alias not in mapping:
                mapping[alias] = item.alias_type
        return mapping

    def classify(self, account_id, alias) -> str | None:
        return self.alias_types(account_id).get(self.normalize(alias))

    def by_type(self, account_id, alias_type) -> list[str]:
        return [item.alias for item in self.repo.aliases(account_id)
                if item.alias_type == str(alias_type)]

    # ---------- 写 ----------
    def ensure_current(self, account_id, nickname) -> bool:
        alias = self.normalize(nickname)
        if not alias:
            return False
        return self.repo.add_alias(account_id, alias, ALIAS_CURRENT, source="current")

    def merge_preferred(self, account_id, aliases, *, source="persona") -> list[str]:
        """把人格里的别名并进来；返回本次新增的。已有 custom 不会被降级。"""
        added = []
        for alias in aliases or ():
            text = self.normalize(alias)
            if not self.is_valid(text):
                continue
            if self.classify(account_id, text):
                continue
            if self.repo.add_alias(account_id, text, ALIAS_PREFERRED, source=source):
                added.append(text)
        return added

    def remember(self, account_id, alias, alias_type=ALIAS_CUSTOM, *, source="user") -> bool:
        text = self.normalize(alias)
        if not self.is_valid(text) or alias_type not in ALIAS_TYPES:
            return False
        if alias_type == ALIAS_CURRENT:
            return self.ensure_current(account_id, text)
        return self.repo.add_alias(account_id, text, alias_type, source=source)

    def remember_historical(self, account_id, alias, *, source="nickname_change") -> bool:
        return self.remember(account_id, alias, ALIAS_HISTORICAL, source=source)

    def forget(self, account_id, alias) -> bool:
        return self.repo.disable_alias(account_id, self.normalize(alias))
