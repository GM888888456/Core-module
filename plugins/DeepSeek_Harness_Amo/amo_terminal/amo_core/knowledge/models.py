# -*- coding: utf-8 -*-
"""AKC 的数据形状：id、时间戳、一条知识的字段。

这一层只做「怎么造一条合法的行」，不做判断（判断在 P2/P3）。
造行时就按 schema 的 CHECK 来，别把 `None`、空分类、0 时间戳留到 SQL 层才炸。

id 形式：``<13 位毫秒>-<24 位 hex>``。按毫秒前缀天然有序，排查日志时好读；
不是严格 ULID，但同样的效果（时间有序 + 全局唯一），且不引第三方库。
"""

from __future__ import annotations

import hashlib
import re
import uuid
from dataclasses import asdict, dataclass, field
from typing import Optional

from .database import now_ms
from .enums import (
    KnowledgeAuthority,
    KnowledgeCategory,
    KnowledgeProtection,
    KnowledgeScope,
    KnowledgeSourceType,
    KnowledgeStatus,
    VerificationLevel,
    coerce,
)

__all__ = [
    "KnowledgeEntry",
    "hash_content",
    "new_id",
    "new_source_row",
]


def new_id(now: Optional[int] = None) -> str:
    """时间有序的 TEXT 主键。"""
    stamp = int(now if now is not None else now_ms())
    return "%013d-%s" % (stamp, uuid.uuid4().hex[:24])


def hash_content(text: str) -> str:
    """内容指纹：空白折叠 + 首尾去空 + 全角标点归一后 sha256。

    只用来「完全重复」判定（第一层去重）；相似度是第二、三层的事（P3）。
    """
    raw = str(text or "")
    raw = raw.replace("\u3000", " ").replace("\r\n", "\n").replace("\r", "\n")
    raw = re.sub(r"[ \t]+", " ", raw)
    raw = re.sub(r"\n{2,}", "\n", raw).strip()
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass
class KnowledgeEntry:
    """一条知识。字段与 ``knowledge_entries`` 一一对应。"""

    content: str
    category: str = KnowledgeCategory.GENERAL.value
    topic: str = ""
    title: str = ""
    summary: str = ""
    source_type: str = KnowledgeSourceType.SELF_REASONING.value
    source_id: str | None = None
    status: str = KnowledgeStatus.CANDIDATE.value
    confidence: float = 0.5
    verification_level: str = VerificationLevel.NONE.value
    scope_type: str = KnowledgeScope.GLOBAL.value
    scope_id: str = ""
    protection: str = KnowledgeProtection.NORMAL.value
    authority: str = KnowledgeAuthority.INTERNAL.value
    metadata: str = "{}"
    observed_at: Optional[int] = None
    expires_at: Optional[int] = None
    id: str = field(default="")
    content_hash: str = field(default="")
    version: int = 1
    created_at: int = field(default=0)
    updated_at: int = field(default=0)
    learned_at: int = field(default=0)
    verified_at: Optional[int] = None
    last_accessed_at: Optional[int] = None

    def __post_init__(self):
        # 枚举一进来就校验：非法分类/状态/来源在造行时就抛 ValueError，
        # 不用等到 INSERT 才由 CHECK 报（两处都会拦，但这里的报错更清楚）。
        self.category = coerce(KnowledgeCategory, self.category, "category").value
        self.source_type = coerce(KnowledgeSourceType, self.source_type, "source_type").value
        self.status = coerce(KnowledgeStatus, self.status, "status").value
        self.verification_level = coerce(VerificationLevel, self.verification_level,
                                         "verification_level").value
        self.scope_type = coerce(KnowledgeScope, self.scope_type, "scope_type").value
        self.protection = coerce(KnowledgeProtection, self.protection, "protection").value
        self.authority = coerce(KnowledgeAuthority, self.authority, "authority").value

        self.content = str(self.content or "").strip()
        if not self.content:
            raise ValueError("知识内容不能为空")
        self.confidence = max(0.0, min(1.0, float(self.confidence)))
        self.version = max(1, int(self.version))
        self.scope_id = str(self.scope_id or "").strip()

        stamp = int(self.created_at or now_ms())
        self.created_at = stamp
        self.updated_at = int(self.updated_at or stamp)
        self.learned_at = int(self.learned_at or stamp)
        self.id = str(self.id or new_id(stamp))
        self.content_hash = str(self.content_hash or hash_content(self.content))
        self.metadata = str(self.metadata or "{}")

    def as_row(self) -> dict:
        """可直接喂给 ``KnowledgeDB.insert('knowledge_entries', row)``。"""
        return {key: value for key, value in asdict(self).items()}

    def is_scope(self, scope_type, scope_id="") -> bool:
        return self.scope_type == str(scope_type) and self.scope_id == str(scope_id or "")


def new_source_row(source_type, origin_id="", name="", excerpt="", *, authority=None,
                   observed_at=None, metadata="{}", now=None) -> dict:
    """造一行 ``knowledge_sources``。

    来源是知识可追溯的根：``origin_id`` 放原始消息/文档/任务 ID；
    世界观引用用 ``source_type=world_reference`` + ``authority=external``，
    ``origin_id`` 放 world 词条 id，**正文不复制**。
    """
    stamp = int(now if now is not None else now_ms())
    kind = coerce(KnowledgeSourceType, source_type, "source_type")
    if authority is None:
        authority = (KnowledgeAuthority.EXTERNAL.value
                     if kind is KnowledgeSourceType.WORLD_REFERENCE
                     else KnowledgeAuthority.INTERNAL.value)
    return {
        "id": new_id(stamp),
        "source_type": kind.value,
        "origin_id": str(origin_id or "")[:256],
        "source_name": str(name or "")[:200],
        "source_excerpt": str(excerpt or "")[:2000],
        "source_hash": hash_content(excerpt or origin_id or ""),
        "authority": coerce(KnowledgeAuthority, authority, "authority").value,
        "observed_at": int(observed_at) if observed_at else None,
        "collected_at": stamp,
        "metadata": str(metadata or "{}"),
    }
