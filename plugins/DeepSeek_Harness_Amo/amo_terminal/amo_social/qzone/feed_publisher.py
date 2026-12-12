# -*- coding: utf-8 -*-
"""发说说：隐私 → 判重 → 发 → 回读确认 → 落库。

「发出去但没验到」不会当成成功：状态记 verify_failed，但 tid 保留，
下次同步能看到它到底在不在。
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Optional

from ..storage.social_repository import SocialRepository
from .privacy_filter import PrivacyFilter
from .qzone_adapter import QZoneAdapter, QZoneError

logger = logging.getLogger("amo_social")


@dataclass(frozen=True)
class PublishResult:
    ok: bool
    status: str
    content: str = ""
    tid: str = ""
    feed_row_id: Optional[int] = None
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok, "status": self.status, "content": self.content,
            "tid": self.tid, "feed_row_id": self.feed_row_id, "reason": self.reason,
        }


class FeedPublisher:
    DEDUPE_HOURS = 24

    def __init__(self, adapter: QZoneAdapter, repo: SocialRepository, *,
                 account_id_provider: Callable[[], str] | None = None,
                 privacy: PrivacyFilter | None = None, verify_attempts=3,
                 verify_interval=2.0):
        self.adapter = adapter
        self.repo = repo
        self.account_id_provider = account_id_provider or (lambda: "")
        self.privacy = privacy or PrivacyFilter()
        self.verify_attempts = max(1, int(verify_attempts))
        self.verify_interval = max(0.0, float(verify_interval))

    def _account(self) -> str:
        try:
            return str(self.account_id_provider() or "")
        except Exception:
            return ""

    async def _verify(self, tid, content) -> bool:
        for index in range(self.verify_attempts):
            if index and self.verify_interval:
                await asyncio.sleep(self.verify_interval)
            try:
                data = await self.adapter.get_my_feeds(pos=0, num=5)
            except QZoneError:
                continue
            for item in (data.get("msglist") or []):
                if not isinstance(item, dict):
                    continue
                if tid and str(item.get("tid") or "") == str(tid):
                    return True
                if content and str(item.get("content") or "").strip() == str(content).strip():
                    return True
        return False

    async def publish(self, content, *, images=None, source="amo", request_id=None,
                      reason="", source_is_private=False) -> PublishResult:
        body = str(content or "").strip()
        check = self.privacy.check(body, source_is_private=source_is_private)
        if not check.ok:
            return PublishResult(False, "rejected", content=body, reason=check.reason)
        account = self._account()
        request_id = str(request_id or ("qzone:%s:%s" % (account, uuid.uuid4().hex[:12])))
        if self.repo.get_feed_by_request(request_id):
            return PublishResult(False, "duplicate", content=body,
                                 reason="这个请求已经发过了")
        since = time.time() - self.DEDUPE_HOURS * 3600
        similar = self.repo.find_similar_published(account, body, since_ts=since)
        if similar:
            return PublishResult(False, "duplicate", content=body, tid=str(similar.get("external_feed_id") or ""),
                                 feed_row_id=int(similar["id"]), reason="24 小时内发过一模一样的内容")
        try:
            data = await self.adapter.publish_feed(body, images=images)
        except QZoneError as exc:
            logger.warning("[social] 发说说失败: %s", exc)
            return PublishResult(False, "api_failed", content=body, reason=str(exc))
        tid = str((data or {}).get("tid") or "")
        verified = await self._verify(tid, body)
        status = "published" if verified else "verify_failed"
        row_id = self.repo.record_published(
            account, content=body, external_feed_id=tid, feed_type=("image" if images else "text"),
            status=status, source=source, request_id=request_id, images=images or [], raw=data,
        )
        if not verified:
            logger.warning("[social] 说说发出去了但没回读到（tid=%s）", tid or "空")
        return PublishResult(True, status, content=body, tid=tid, feed_row_id=row_id,
                             reason=("已确认" if verified else "发出去了但没回读到"))
