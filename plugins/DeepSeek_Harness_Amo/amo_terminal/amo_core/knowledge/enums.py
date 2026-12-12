# -*- coding: utf-8 -*-
"""AKC 枚举：**唯一真源**。

约定（P1 起生效，后面每个阶段都按这个来）：

- 只有这里能定义枚举值；``schema.py`` 的 CHECK 约束由这些枚举生成，
  不允许在 SQL 里再手写一份字符串列表（两份真源一定会漂移）。
- 非法值必须**写入失败**，不是被静默接受后再在读取时兜底。
- 普通知识用 ``StrEnum``：既是枚举，又能直接当字符串进 SQL。

新增值只加在末尾，不删不改名——历史库里的行不会因为改名变成非法值。
"""

from __future__ import annotations

from enum import StrEnum

__all__ = [
    "ENUM_REGISTRY",
    "KnowledgeAccessAction",
    "KnowledgeAuthority",
    "KnowledgeCategory",
    "KnowledgeConflictStatus",
    "KnowledgeConflictType",
    "KnowledgeDBState",
    "KnowledgeOperation",
    "KnowledgeProtection",
    "KnowledgeRelationType",
    "KnowledgeScope",
    "KnowledgeSourceType",
    "KnowledgeStatus",
    "LearningEventType",
    "LearningTaskStatus",
    "VerificationLevel",
    "coerce",
    "values",
]


def values(enum_cls) -> tuple:
    """枚举的合法值，按定义顺序。"""
    return tuple(item.value for item in enum_cls)


def coerce(enum_cls, value, field: str = ""):
    """把外部输入（模型输出 / 别的模块传进来的字符串）转成枚举。

    非法值直接抛 ``ValueError``——入库前就该炸，而不是存进去以后再清洗。
    """
    if isinstance(value, enum_cls):
        return value
    text = str(value if value is not None else "").strip()
    for item in enum_cls:
        if item.value == text:
            return item
    raise ValueError("%s 不是合法的 %s：%r" % (field or "value", enum_cls.__name__, value))


class KnowledgeCategory(StrEnum):
    """知识分类。"""

    GENERAL = "general"
    TECHNICAL = "technical"
    SCIENCE = "science"
    HISTORY = "history"
    CULTURE = "culture"
    SOCIAL = "social"
    PERSON = "person"
    EVENT = "event"
    EXPERIENCE = "experience"
    SKILL = "skill"
    LANGUAGE = "language"
    WORLD = "world"
    PREFERENCE = "preference"
    SELF_LEARNING = "self_learning"
    OTHER = "other"


class KnowledgeSourceType(StrEnum):
    """来源类型。

    ``world_reference`` 是 2026-12-02 边界约束加的：世界观词条（world/entries/*.json）
    仍然是权威数据，AKC 只存引用、不复制正文，所以来源单独列一类。
    """

    PRIVATE_CHAT = "private_chat"
    GROUP_CHAT = "group_chat"
    WEB = "web"
    DOCUMENT = "document"
    TOOL = "tool"
    SELF_REASONING = "self_reasoning"
    TASK_RESULT = "task_result"
    USER_CONFIRMED = "user_confirmed"
    CODE_REPOSITORY = "code_repository"
    EXTERNAL_API = "external_api"
    WORLD_REFERENCE = "world_reference"


class KnowledgeStatus(StrEnum):
    CANDIDATE = "candidate"
    ACTIVE = "active"
    UNVERIFIED = "unverified"
    CONFLICTED = "conflicted"
    SUPERSEDED = "superseded"
    ARCHIVED = "archived"
    DELETED = "deleted"


class VerificationLevel(StrEnum):
    """知识**验证过什么**，与 confidence（模型把握）是两件事。"""

    NONE = "none"
    SINGLE_SOURCE = "single_source"
    MULTI_SOURCE = "multi_source"
    TOOL_VERIFIED = "tool_verified"
    DOCUMENT_VERIFIED = "document_verified"
    USER_CONFIRMED = "user_confirmed"


class KnowledgeOperation(StrEnum):
    CREATE = "create"
    UPDATE = "update"
    MERGE = "merge"
    VERIFY = "verify"
    REVISE = "revise"
    ARCHIVE = "archive"
    RESTORE = "restore"
    SUPERSEDE = "supersede"


class KnowledgeScope(StrEnum):
    """作用域。群聊私密信息不得自动升级成 global。"""

    GLOBAL = "global"
    PRIVATE = "private"
    GROUP = "group"
    USER = "user"
    MODULE = "module"


class KnowledgeProtection(StrEnum):
    """保护级别：核心人格/身份/核心关系不可被普通学习覆盖。"""

    NORMAL = "normal"
    PROTECTED = "protected"
    IMMUTABLE = "immutable"


class KnowledgeAuthority(StrEnum):
    """数据权威方：external = 外部权威（世界观词条、官方文档），internal = 自己学的。"""

    INTERNAL = "internal"
    EXTERNAL = "external"


class KnowledgeRelationType(StrEnum):
    RELATED_TO = "related_to"
    DEPENDS_ON = "depends_on"
    PART_OF = "part_of"
    CAUSES = "causes"
    CONTRADICTS = "contradicts"
    SUPERSEDES = "supersedes"
    DERIVED_FROM = "derived_from"
    SIMILAR_TO = "similar_to"


class KnowledgeConflictType(StrEnum):
    VALUE_CONFLICT = "value_conflict"
    TIME_CONFLICT = "time_conflict"
    SCOPE_CONFLICT = "scope_conflict"
    DUPLICATE = "duplicate"
    SOURCE_DISPUTE = "source_dispute"


class KnowledgeConflictStatus(StrEnum):
    OPEN = "open"
    ADOPTED_NEW = "adopted_new"
    KEPT_OLD = "kept_old"
    MERGED = "merged"
    DISMISSED = "dismissed"


class LearningEventType(StrEnum):
    """学习事件粒度：看日志就知道「学到了 / 为什么没入库」。"""

    COLLECT = "collect"
    EXTRACT = "extract"
    CLASSIFY = "classify"
    DEDUPE = "dedupe"
    CONFLICT = "conflict"
    WRITE = "write"
    SKIP = "skip"
    FAIL = "fail"
    RETRY = "retry"
    VERIFY = "verify"


class LearningTaskStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


class KnowledgeAccessAction(StrEnum):
    SEARCH = "search"
    READ = "read"
    USE = "use"
    INJECT = "inject"


class KnowledgeDBState(StrEnum):
    INITIALIZING = "initializing"
    READY = "ready"
    MIGRATING = "migrating"
    DEGRADED = "degraded"
    FAILED = "failed"


#: 写进 knowledge_enum_registry 的枚举清单（顺序稳定，灌库幂等）。
ENUM_REGISTRY = (
    ("KnowledgeCategory", KnowledgeCategory),
    ("KnowledgeSourceType", KnowledgeSourceType),
    ("KnowledgeStatus", KnowledgeStatus),
    ("VerificationLevel", VerificationLevel),
    ("KnowledgeOperation", KnowledgeOperation),
    ("KnowledgeScope", KnowledgeScope),
    ("KnowledgeProtection", KnowledgeProtection),
    ("KnowledgeAuthority", KnowledgeAuthority),
    ("KnowledgeRelationType", KnowledgeRelationType),
    ("KnowledgeConflictType", KnowledgeConflictType),
    ("KnowledgeConflictStatus", KnowledgeConflictStatus),
    ("LearningEventType", LearningEventType),
    ("LearningTaskStatus", LearningTaskStatus),
    ("KnowledgeAccessAction", KnowledgeAccessAction),
)
