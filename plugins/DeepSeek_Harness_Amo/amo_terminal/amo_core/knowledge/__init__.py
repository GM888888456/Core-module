# -*- coding: utf-8 -*-
"""AKC —— Amo Knowledge Center（自主学习知识中心）。

分层（谁也别越界）：

    enums.py      枚举唯一真源          ← schema 的 CHECK 由它生成
    schema.py     13 张表 + 索引        ← 不含业务语义
    migrations.py 版本化迁移链          ← 只能追加，不许改已发布的
    database.py   连接/事务/完整性      ← WAL、外键、busy_timeout
    models.py     一条知识/一个来源的形状
    manager.py    生命周期：初始化、迁移、备份、健康检查

P1 只有地基：**没有**学习入口、**没有**检索、**没有**接任何现有调用点。
P2 起 ``service.py`` 才对外提供 add/search/update/…，届时模块之间只认 service，
不允许直接摸 ``manager.db``。

用法（P2 之后才会真正被插件调用）::

    from amo_core.knowledge import KnowledgeManager

    manager = KnowledgeManager()
    if manager.init() is KnowledgeDBState.READY:
        ...
"""

from __future__ import annotations

from .database import (
    DB_NAME,
    DEFAULT_DIR_NAME,
    LAYOUT_SUBDIRS,
    KnowledgeDB,
    astrbot_data_root,
    ensure_layout,
    now_ms,
    resolve_data_dir,
    resolve_db_path,
)
from .enums import (
    ENUM_REGISTRY,
    KnowledgeAccessAction,
    KnowledgeAuthority,
    KnowledgeCategory,
    KnowledgeConflictStatus,
    KnowledgeConflictType,
    KnowledgeDBState,
    KnowledgeOperation,
    KnowledgeProtection,
    KnowledgeRelationType,
    KnowledgeScope,
    KnowledgeSourceType,
    KnowledgeStatus,
    LearningEventType,
    LearningTaskStatus,
    VerificationLevel,
    coerce,
    values,
)
from .manager import KnowledgeManager
from .migrations import (
    HEAD_VERSION,
    MIGRATIONS,
    Migration,
    MigrationError,
    checksum,
    pending,
    target_version,
    validate_chain,
)
from .models import KnowledgeEntry, hash_content, new_id, new_source_row
from .errors import (
    KnowledgeError,
    KnowledgeUnavailable,
    NotFound,
    ProtectionError,
    ScopeDenied,
    ValidationError,
)
from .protection_guard import ProtectionGuard
from .repository import KnowledgeRepository
from .scope_guard import ScopeGrant, ScopeGuard
from .service import KnowledgeService
from .learning_engine import LearningEngine
from .scheduler import LearningScheduler, RetryPolicy
from .retriever import Retriever, package, sanitize_for_injection
# amo-merge patch：memory_ops/human_state 需要 from .knowledge import AmoDataGateway
from .data_platform import AmoDataGateway

__all__ = [
    "AmoDataGateway",
    "DB_NAME",
    "DEFAULT_DIR_NAME",
    "ENUM_REGISTRY",
    "HEAD_VERSION",
    "LAYOUT_SUBDIRS",
    "MIGRATIONS",
    "KnowledgeAccessAction",
    "KnowledgeAuthority",
    "KnowledgeCategory",
    "KnowledgeConflictStatus",
    "KnowledgeConflictType",
    "KnowledgeDB",
    "KnowledgeDBState",
    "KnowledgeEntry",
    "KnowledgeManager",
    "KnowledgeRepository",
    "KnowledgeService",
    "LearningEngine",
    "LearningScheduler",
    "RetryPolicy",
    "Retriever",
    "package",
    "sanitize_for_injection",
    "KnowledgeError",
    "KnowledgeUnavailable",
    "NotFound",
    "ProtectionError",
    "ProtectionGuard",
    "ScopeDenied",
    "ScopeGrant",
    "ScopeGuard",
    "ValidationError",
    "KnowledgeOperation",
    "KnowledgeProtection",
    "KnowledgeRelationType",
    "KnowledgeScope",
    "KnowledgeSourceType",
    "KnowledgeStatus",
    "LearningEventType",
    "LearningTaskStatus",
    "Migration",
    "MigrationError",
    "VerificationLevel",
    "astrbot_data_root",
    "checksum",
    "coerce",
    "ensure_layout",
    "hash_content",
    "new_id",
    "new_source_row",
    "now_ms",
    "pending",
    "resolve_data_dir",
    "resolve_db_path",
    "target_version",
    "validate_chain",
    "values",
]
