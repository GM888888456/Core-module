# -*- coding: utf-8 -*-
"""AKC 迁移：版本化、可校验、可回滚。

规则（P1 定死，后面每个 schema 变更都照这个走）：

1. 变更只能**追加**一条 :class:`Migration`，版本号连续、不跳号、不改已发布的那条；
2. 每条迁移里的语句在**同一个事务**里执行，任一语句失败整条回滚；
3. 迁移前若库里已有数据，先做一致性备份（``manager._backup``），备份校验不过就不动原库；
4. 库版本**高于**本插件支持的版本时，直接失败并明确报错，绝不动数据；
5. 已应用的迁移带 checksum，下次启动发现同版本校验和对不上 → 失败（说明历史被改过）。

P4 的 FTS5 虚表会作为 v2 加在这里，正好把这条链路真实跑一遍。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Iterable, Tuple

from . import schema

__all__ = [
    "HEAD_VERSION",
    "MIGRATIONS",
    "Migration",
    "MigrationError",
    "checksum",
    "pending",
    "target_version",
    "validate_chain",
]


class MigrationError(RuntimeError):
    """迁移链路本身有问题（不连续、校验和不符、版本过高……）。"""


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    statements: Tuple[str, ...] = field(default_factory=tuple)


def checksum(migration: Migration) -> str:
    """迁移内容的指纹：用来发现「已发布的迁移被事后改过」。"""
    body = "\n".join(str(statement).strip() for statement in migration.statements)
    digest = hashlib.sha256(("%d\n%s\n%s" % (migration.version, migration.name, body)).encode("utf-8"))
    return digest.hexdigest()[:32]


#: v1：初始 13 张表 + 索引
MIGRATIONS: Tuple[Migration, ...] = (
    Migration(
        version=1,
        name="initial_schema",
        statements=tuple(schema.DDL_STATEMENTS) + tuple(schema.INDEX_STATEMENTS),
    ),
    Migration(
        version=2,
        name="fts5_trigram",
        statements=tuple(schema.FTS_STATEMENTS),
    ),
)

HEAD_VERSION = MIGRATIONS[-1].version if MIGRATIONS else 0


def validate_chain(migrations: Iterable[Migration] = None) -> Tuple[Migration, ...]:
    """版本必须从 1 开始连续、不重复、名字非空。"""
    items = tuple(MIGRATIONS if migrations is None else migrations)
    if not items:
        raise MigrationError("迁移列表为空")
    seen = set()
    for expected, item in enumerate(items, start=1):
        if not isinstance(item, Migration):
            raise MigrationError("迁移项类型不对：%r" % (item,))
        if item.version != expected:
            raise MigrationError(
                "迁移版本必须从 1 连续递增：第 %d 项是 v%d" % (expected, item.version)
            )
        if item.version in seen:
            raise MigrationError("迁移版本重复：v%d" % item.version)
        if not str(item.name or "").strip():
            raise MigrationError("迁移 v%d 缺名字" % item.version)
        if not item.statements:
            raise MigrationError("迁移 v%d 没有语句" % item.version)
        seen.add(item.version)
    return items


def target_version(migrations: Iterable[Migration] = None) -> int:
    return validate_chain(migrations)[-1].version


def pending(current: int, migrations: Iterable[Migration] = None) -> Tuple[Migration, ...]:
    """待执行的迁移（按版本升序）。"""
    items = validate_chain(migrations)
    return tuple(item for item in items if item.version > int(current or 0))
