# -*- coding: utf-8 -*-
"""身份与社交记录的 SQLite 存储层。

一个独立库文件 ``amo_social.db``（放在插件数据目录，和 amo_forever.db 并排），
不往老库里加表，避免和 AmoDB 的迁移互相干扰。
"""

from __future__ import annotations

from .social_db import SocialDB, utc_now, iso_to_ts
from .identity_repository import (
    ALIAS_CURRENT,
    ALIAS_CUSTOM,
    ALIAS_HISTORICAL,
    ALIAS_PREFERRED,
    EVENT_BOOTSTRAP,
    EVENT_EXTERNAL_CHANGE,
    EVENT_NICKNAME_CHANGED,
    EVENT_PERSONA_CHANGED,
    STATUS_DONE,
    STATUS_FAILED,
    STATUS_PENDING,
    STATUS_VERIFY_FAILED,
    Alias,
    Identity,
    IdentityChange,
    IdentityRepository,
)
from .social_repository import SocialRepository

__all__ = [
    "SocialDB", "utc_now", "iso_to_ts",
    "IdentityRepository", "SocialRepository",
    "Alias", "Identity", "IdentityChange",
    "ALIAS_CURRENT", "ALIAS_HISTORICAL", "ALIAS_PREFERRED", "ALIAS_CUSTOM",
    "EVENT_BOOTSTRAP", "EVENT_NICKNAME_CHANGED", "EVENT_EXTERNAL_CHANGE",
    "EVENT_PERSONA_CHANGED",
    "STATUS_DONE", "STATUS_PENDING", "STATUS_VERIFY_FAILED", "STATUS_FAILED",
]
