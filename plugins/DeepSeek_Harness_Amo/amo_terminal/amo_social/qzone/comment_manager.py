# -*- coding: utf-8 -*-
"""评论 / 回复 / 读评论。

- 一级评论：comment_qzone + tid；
- 回复楼中楼：成对带 comment_id / comment_uin；指定接收者再加 reply_uin / reply_name；
- 读评论：get_qzone_msg_detail（tid + target_uin）返回的 comments，
  再深的分页才需要 feed_ref，当前不需要就不假装支持。
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Optional

from ..storage.social_repository import SocialRepository
from .like_manager import InteractionResult, feed_key
from .privacy_filter import PrivacyFilter
from .qzone_adapter import QZoneAdapter, QZoneError

logger = logging.getLogger("amo_social")


class CommentManager:
    def __init__(self, adapter: QZoneAdapter, repo: SocialRepository, *,
                 account_id_provider: Callable[[], str] | None = None,
                 privacy: PrivacyFilter | None = None):
        self.adapter = adapter
        self.repo = repo
        self.account_id_provider = account_id_provider or (lambda: "")
        self.privacy = privacy or PrivacyFilter()

    def _account(self) -> str:
        try:
            return str(self.account_id_provider() or "")
        except Exception:
            return ""

    async def comments(self, feed) -> list[dict[str, Any]]:
        tid = str((feed or {}).get("tid") or "")
        if not tid:
            return []
        try:
            data = await self.adapter.get_feed_detail(
                tid, target_uin=str((feed or {}).get("uin") or "") or None)
        except QZoneError as exc:
            logger.warning("[social] 读评论失败: %s", exc)
            return []
        items = data.get("comments") if isinstance(data, dict) else None
        result = []
        for item in (items or []):
            if not isinstance(item, dict):
                continue
            result.append({
                "uin": str(item.get("uin") or ""),
                "name": str(item.get("name") or item.get("nickname") or ""),
                "time": int(item.get("time") or 0),
                "content": str(item.get("content") or ""),
                "comment_id": str(item.get("comment_id") or ""),
                "replies": item.get("replies") or [],
            })
        return result

    async def comment(self, feed, content, *, reply_to=None) -> InteractionResult:
        body = str(content or "").strip()
        check = self.privacy.check(body)
        if not check.ok:
            return InteractionResult(False, "rejected", "comment", content=body,
                                     reason=check.reason)
        account = self._account()
        key = feed_key(feed)
        if not key:
            return InteractionResult(False, "rejected", "comment", content=body,
                                     reason="没有动态 ID")
        dedupe = SocialRepository.make_dedupe_key(account, key, "comment", body)
        existing = self.repo.interaction_exists(dedupe)
        if existing:
            return InteractionResult(False, "duplicate", "comment", external_feed_id=key,
                                     content=body, interaction_id=int(existing["id"]),
                                     reason="同一条动态已经说过同样的话")
        try:
            data = await self.adapter.comment_feed(feed, body, reply_to=reply_to)
        except QZoneError as exc:
            logger.warning("[social] 评论失败: %s", exc)
            return InteractionResult(False, "api_failed", "comment", external_feed_id=key,
                                     content=body, reason=str(exc))
        external_id = ""
        if isinstance(data, dict):
            external_id = str(data.get("comment_id") or "")
        row_id = self.repo.record_interaction(
            account, external_feed_id=key, action="comment", content=body,
            target_uin=str((feed or {}).get("uin") or ""), external_id=external_id,
            dedupe_key=dedupe, meta={"feed": feed, "reply_to": reply_to or {}},
        )
        return InteractionResult(True, "sent", "comment", external_feed_id=key,
                                 content=body, interaction_id=row_id,
                                 external_id=external_id)

    async def reply(self, feed, comment, content) -> InteractionResult:
        reply_to = {
            "comment_id": str((comment or {}).get("comment_id") or ""),
            "comment_uin": str((comment or {}).get("uin") or ""),
        }
        if comment.get("reply_uin"):
            reply_to["reply_uin"] = str(comment.get("reply_uin"))
            reply_to["reply_name"] = str(comment.get("reply_name") or "")
        return await self.comment(feed, content, reply_to=reply_to)
