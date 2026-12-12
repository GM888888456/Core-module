# -*- coding: utf-8 -*-
"""点赞：先查重，再调接口；同一个动态同一天不会重复点。"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Callable, Optional

from ..storage.social_repository import SocialRepository
from .qzone_adapter import QZoneAdapter, QZoneError

logger = logging.getLogger("amo_social")


@dataclass(frozen=True)
class InteractionResult:
    ok: bool
    status: str
    action: str
    external_feed_id: str = ""
    content: str = ""
    interaction_id: Optional[int] = None
    external_id: str = ""
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok, "status": self.status, "action": self.action,
            "external_feed_id": self.external_feed_id, "content": self.content,
            "interaction_id": self.interaction_id, "external_id": self.external_id,
            "reason": self.reason,
        }


def feed_key(feed) -> str:
    return str((feed or {}).get("external_feed_id") or (feed or {}).get("key")
               or (feed or {}).get("tid") or "")


class LikeManager:
    def __init__(self, adapter: QZoneAdapter, repo: SocialRepository, *,
                 account_id_provider: Callable[[], str] | None = None):
        self.adapter = adapter
        self.repo = repo
        self.account_id_provider = account_id_provider or (lambda: "")

    def _account(self) -> str:
        try:
            return str(self.account_id_provider() or "")
        except Exception:
            return ""

    async def like(self, feed) -> InteractionResult:
        account = self._account()
        key = feed_key(feed)
        if not key:
            return InteractionResult(False, "rejected", "like", reason="没有动态 ID")
        dedupe = SocialRepository.make_dedupe_key(account, key, "like")
        existing = self.repo.interaction_exists(dedupe)
        if existing:
            return InteractionResult(False, "duplicate", "like", external_feed_id=key,
                                     interaction_id=int(existing["id"]),
                                     reason="已经赞过这条")
        try:
            await self.adapter.like_feed(feed)
        except QZoneError as exc:
            logger.warning("[social] 点赞失败: %s", exc)
            return InteractionResult(False, "api_failed", "like", external_feed_id=key,
                                     reason=str(exc))
        row_id = self.repo.record_interaction(
            account, external_feed_id=key, action="like",
            target_uin=str((feed or {}).get("uin") or ""), dedupe_key=dedupe, meta=feed,
        )
        return InteractionResult(True, "sent", "like", external_feed_id=key,
                                 interaction_id=row_id)

    async def unlike(self, feed) -> InteractionResult:
        account = self._account()
        key = feed_key(feed)
        try:
            await self.adapter.unlike_feed(feed)
        except QZoneError as exc:
            return InteractionResult(False, "api_failed", "unlike", external_feed_id=key,
                                     reason=str(exc))
        row_id = self.repo.record_interaction(
            account, external_feed_id=key, action="unlike",
            target_uin=str((feed or {}).get("uin") or ""), meta=feed,
        )
        return InteractionResult(True, "sent", "unlike", external_feed_id=key,
                                 interaction_id=row_id)
