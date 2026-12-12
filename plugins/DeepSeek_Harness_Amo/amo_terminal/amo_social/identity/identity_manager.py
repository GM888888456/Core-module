# -*- coding: utf-8 -*-
"""身份的读入口 + 缓存 + 事件广播。

插件只跟这一个类打交道：

    identity = manager.identity(account_id)
    manager.names(account_id)          # 受话判定用
    manager.resolve(text, account_id, ...)
    manager.emit_change(change)        # 改完/同步完必须调，缓存才会失效
"""

from __future__ import annotations

import logging
import time
from typing import Any, Callable, Optional

from ..storage.identity_repository import Identity, IdentityChange, IdentityRepository
from .alias_manager import AliasManager
from .identity_events import EVENT_IDENTITY_CHANGED, IdentityChanged, IdentityEventBus
from .identity_resolver import IdentityMatch, IdentityResolver

logger = logging.getLogger("amo_social")


class IdentityManager:
    CACHE_TTL = 60.0

    def __init__(self, repo: IdentityRepository, aliases: AliasManager | None = None,
                 resolver: IdentityResolver | None = None, bus: IdentityEventBus | None = None):
        self.repo = repo
        self.aliases = aliases or AliasManager(repo)
        self.resolver = resolver or IdentityResolver()
        self.bus = bus or IdentityEventBus()
        self._cache: dict[str, tuple[float, Identity]] = {}
        self._names_cache: dict[str, tuple[float, int, list[str], dict[str, str]]] = {}
        self._callbacks: list[Callable] = []

    # ---------- 缓存 ----------
    def invalidate(self, account_id=None) -> None:
        if account_id:
            self._cache.pop(str(account_id), None)
            self._names_cache.pop(str(account_id), None)
        else:
            self._cache.clear()
            self._names_cache.clear()

    def on_change(self, callback: Callable) -> Callable:
        if callable(callback):
            self._callbacks.append(callback)
        return callback

    # ---------- 读 ----------
    def identity(self, account_id, *, refresh=False, max_age=None) -> Optional[Identity]:
        key = str(account_id or "").strip()
        if not key:
            return None
        ttl = self.CACHE_TTL if max_age is None else float(max_age)
        cached = self._cache.get(key)
        if cached and not refresh and (time.time() - cached[0]) <= ttl:
            return cached[1]
        identity = self.repo.get(key)
        if identity is None:
            self._cache.pop(key, None)
            return None
        self._cache[key] = (time.time(), identity)
        return identity

    def names(self, account_id) -> list[str]:
        return self._names(account_id)[0]

    def alias_types(self, account_id) -> dict[str, str]:
        return self._names(account_id)[1]

    def _names(self, account_id) -> tuple[list[str], dict[str, str]]:
        key = str(account_id or "").strip()
        identity = self.identity(key)
        version = int(getattr(identity, "identity_version", 0) or 0)
        cached = self._names_cache.get(key)
        if cached and cached[1] == version and (time.time() - cached[0]) <= self.CACHE_TTL:
            return cached[2], cached[3]
        names = self.aliases.names(key)
        types = self.aliases.alias_types(key)
        self._names_cache[key] = (time.time(), version, names, types)
        return names, types

    # ---------- 写 ----------
    def ensure(self, account_id, current_nickname, *, persona_name="", display_name="",
               gender="", age=None) -> Identity:
        identity = self.repo.ensure(account_id, current_nickname, persona_name=persona_name,
                                    display_name=display_name, gender=gender, age=age)
        self.invalidate(account_id)
        return identity

    def set_attrs(self, account_id, *, gender=None, age=None) -> bool:
        changed = self.repo.set_attrs(account_id, gender=gender, age=age)
        if changed:
            self.invalidate(account_id)
        return changed

    def set_persona(self, account_id, persona_name="", display_name="") -> bool:
        changed = self.repo.set_persona(account_id, persona_name=persona_name,
                                        display_name=display_name)
        if changed:
            self.invalidate(account_id)
        return changed

    def remember_alias(self, account_id, alias, alias_type="custom", *, source="user") -> bool:
        added = self.aliases.remember(account_id, alias, alias_type, source=source)
        if added:
            self.invalidate(account_id)
        return added

    def merge_preferred(self, account_id, aliases, *, source="persona") -> list[str]:
        added = self.aliases.merge_preferred(account_id, aliases, source=source)
        if added:
            self.invalidate(account_id)
        return added

    def emit_change(self, change: IdentityChange, *, source="", reason="") -> IdentityChange:
        """身份真的变了之后必须调：清缓存 → 通知订阅者。"""
        self.invalidate()
        if not getattr(change, "changed", False):
            return change
        event = IdentityChanged(
            account_id=getattr(change, "account_id", "") or "",
            old_nickname=change.old_nickname,
            new_nickname=change.new_nickname,
            source=source,
            identity_version=change.identity_version,
            event_id=change.event_id,
            reason=reason or change.reason,
        )
        for callback in list(self._callbacks):
            try:
                callback(event)
            except Exception as exc:
                logger.warning("[social] 身份变化回调失败: %s", exc)
        self.bus.emit(event, EVENT_IDENTITY_CHANGED)
        return change

    # ---------- 判读 ----------
    def resolve(self, text, account_id, *, self_uid="", at_uids=(), sender_uid="",
                sender_name="") -> IdentityMatch:
        identity = self.identity(account_id)
        version = int(getattr(identity, "identity_version", 1) or 1)
        names = self.names(account_id)
        types = self.alias_types(account_id)
        return self.resolver.resolve(
            text,
            names=names,
            current_nickname=str(getattr(identity, "current_nickname", "") or ""),
            identity_version=version,
            alias_types=types,
            self_uid=self_uid,
            at_uids=at_uids,
            sender_uid=sender_uid,
            sender_name=sender_name,
        )

    def snapshot(self, account_id) -> dict[str, Any]:
        identity = self.identity(account_id, refresh=True)
        if identity is None:
            return {}
        data = identity.to_dict()
        data["aliases"] = [item.to_dict() for item in self.repo.aliases(account_id)]
        data["events"] = self.repo.events(account_id, limit=10)
        return data
