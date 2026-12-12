# -*- coding: utf-8 -*-
"""读 QQ 空间动态（好友动态 + 自己的说说），写进缓存表判重。"""

from __future__ import annotations

import logging

from ..storage.social_repository import SocialRepository
from .qzone_adapter import QZoneAdapter, QZoneError, html_to_text, normalize_feed

logger = logging.getLogger("amo_social")


class FeedReader:
    def __init__(self, adapter: QZoneAdapter, repo: SocialRepository):
        self.adapter = adapter
        self.repo = repo

    async def poll(self, *, page_num=1, count=10, cursor=None) -> dict:
        try:
            data = await self.adapter.get_feeds(page_num=page_num, count=count, cursor=cursor)
        except QZoneError as exc:
            logger.warning("[social] 读空间动态失败: %s", exc)
            return {"ok": False, "error": str(exc), "fetched": 0, "new": 0, "feeds": []}
        feeds = data.get("feeds") if isinstance(data, dict) else None
        feeds = feeds or []
        new_count = 0
        normalized = []
        for raw in feeds:
            feed = normalize_feed(raw)
            if not feed:
                continue
            normalized.append(feed)
            if self.repo.upsert_feed(feed):
                new_count += 1
        return {
            "ok": True,
            "fetched": len(normalized),
            "new": new_count,
            "feeds": normalized[:5],
            "has_more": bool(data.get("has_more")) if isinstance(data, dict) else False,
            "next_cursor": data.get("next_cursor") if isinstance(data, dict) else None,
        }

    async def my_feeds(self, *, pos=0, num=10) -> dict:
        try:
            data = await self.adapter.get_my_feeds(pos=pos, num=num)
        except QZoneError as exc:
            logger.warning("[social] 读自己的说说失败: %s", exc)
            return {"ok": False, "error": str(exc), "feeds": []}
        items = (data.get("msglist") or []) if isinstance(data, dict) else []
        feeds = []
        for raw in items:
            if not isinstance(raw, dict):
                continue
            feeds.append({
                "tid": str(raw.get("tid") or ""),
                "content": str(raw.get("content") or ""),
                "published_ts": int(raw.get("time") or 0),
                "comment_count": int(raw.get("comment_num") or 0),
                "is_private": bool(raw.get("is_private")),
                "images": raw.get("images") or [],
            })
        return {"ok": True, "total": int(data.get("total") or 0) if isinstance(data, dict) else 0,
                "feeds": feeds}
