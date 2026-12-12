# -*- coding: utf-8 -*-
"""身份核心：别名、身份匹配、身份变化事件、缓存失效。

这一层不依赖 astrbot，也不调任何网络接口；改昵称/同步在 ``nickname_manager``
和 ``identity_sync``（第 2 步）。
"""

from __future__ import annotations

from .alias_manager import AliasManager
from .identity_events import EVENT_IDENTITY_CHANGED, IdentityChanged, IdentityEventBus
from .identity_manager import IdentityManager
from .identity_resolver import IdentityMatch, IdentityResolver
from .identity_sync import IdentitySync, QQProfileClient
from .nickname_manager import NicknameManager, NicknameResult

__all__ = [
    "AliasManager",
    "IdentityManager",
    "IdentityResolver",
    "IdentityMatch",
    "IdentityChanged",
    "IdentityEventBus",
    "EVENT_IDENTITY_CHANGED",
    "NicknameManager",
    "NicknameResult",
    "IdentitySync",
    "QQProfileClient",
]
