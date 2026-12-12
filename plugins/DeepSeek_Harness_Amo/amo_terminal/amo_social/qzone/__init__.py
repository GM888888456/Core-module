# -*- coding: utf-8 -*-
"""QQ 空间：适配层 + 读取 / 发布 / 点赞 / 评论 / 隐私过滤。"""

from __future__ import annotations

from .comment_manager import CommentManager
from .feed_publisher import FeedPublisher, PublishResult
from .feed_reader import FeedReader, html_to_text, normalize_feed
from .like_manager import LikeManager
from .privacy_filter import PrivacyFilter, PrivacyResult
from .qzone_adapter import QZoneAdapter, QZoneError

__all__ = [
    "QZoneAdapter", "QZoneError",
    "FeedReader", "normalize_feed", "html_to_text",
    "FeedPublisher", "PublishResult",
    "LikeManager", "CommentManager",
    "PrivacyFilter", "PrivacyResult",
]
