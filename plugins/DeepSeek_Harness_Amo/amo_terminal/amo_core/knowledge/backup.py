# -*- coding: utf-8 -*-
"""备份、恢复与清理（P6）。

三条底线：

1. 备份走 SQLite Backup API（``manager.backup``），WAL 里的内容也会落进备份；
   校验不过的备份直接报错，不会当成「有备份」。
2. 恢复是**危险操作**：必须显式 ``allow_overwrite=True``，且动手之前先给当前库
   再备份一份（叫 ``pre-restore``）。恢复完立刻 ``integrity_check``。
3. 清理只删 ``backups/`` 下、名字匹配 ``knowledge-*.db`` 的文件，并按时间保留
   最近 N 份（默认 7）；其它文件一律不碰。
"""

from __future__ import annotations

import os
import re
import sqlite3
import time

from .errors import ValidationError

__all__ = ["DEFAULT_KEEP", "create", "list_backups", "prune", "restore"]

DEFAULT_KEEP = 7
BACKUP_RE = re.compile(r"^knowledge-\d{8}-\d{6}-[\w.\-]+\.db$")
BACKUP_DIR = "backups"


def _backup_dir(manager) -> str:
    path = os.path.join(getattr(manager, "data_dir", "") or "", BACKUP_DIR)
    if not path:
        raise ValidationError("manager 没有 data_dir，无法定位备份目录")
    return path


def create(manager, tag: str = "manual") -> str:
    """做一份一致性备份并校验，返回备份文件路径。"""
    return manager.backup(tag=tag)


def list_backups(manager) -> list:
    """按时间倒序列出备份（新→旧）。"""
    folder = _backup_dir(manager)
    if not os.path.isdir(folder):
        return []
    items = []
    for name in os.listdir(folder):
        if not BACKUP_RE.match(name):
            continue
        path = os.path.join(folder, name)
        try:
            stat = os.stat(path)
        except OSError:
            continue
        items.append({"name": name, "path": path, "bytes": int(stat.st_size),
                      "modified_at": int(stat.st_mtime * 1000)})
    items.sort(key=lambda item: item["modified_at"], reverse=True)
    return items


def prune(manager, keep: int = DEFAULT_KEEP, dry_run: bool = False) -> list:
    """只保留最近 ``keep`` 份，返回被删（或将要被删）的文件名。"""
    keep = max(1, int(keep))
    items = list_backups(manager)
    doomed = items[keep:]
    removed = []
    for item in doomed:
        if dry_run:
            removed.append(item["name"])
            continue
        try:
            os.remove(item["path"])
            removed.append(item["name"])
        except OSError:
            continue
    return removed


def restore(manager, backup_path: str, *, allow_overwrite: bool = False) -> dict:
    """用备份覆盖当前库。

    - 不传 ``allow_overwrite=True`` 直接拒绝（这是会丢数据的分支）；
    - 覆盖前先给当前库做一份 ``pre-restore`` 备份；
    - 覆盖后跑 ``integrity_check`` 并返回结果。
    """
    if not allow_overwrite:
        raise ValidationError("恢复会覆盖当前知识库，必须显式 allow_overwrite=True")
    path = str(backup_path or "").strip()
    if not os.path.isfile(path):
        raise ValidationError("备份文件不存在：%s" % path)
    if manager.db is None:
        raise ValidationError("数据库未连接，不能恢复")

    probe = sqlite3.connect(path, timeout=5.0)
    safety = ""
    try:
        check = probe.execute("PRAGMA integrity_check").fetchone()
        if not check or str(check[0]).lower() != "ok":
            raise ValidationError("备份文件完整性检查未通过：%s" % (check,))
        safety = manager.backup(tag="pre-restore")
        probe.backup(manager.db.conn)
    finally:
        probe.close()

    result = manager.db.integrity_check()
    if str(result).lower() != "ok":
        raise ValidationError("恢复后完整性检查失败：%s（安全备份：%s）" % (result, safety))
    return {"ok": True, "restored_from": path, "safety_backup": safety,
            "integrity": str(result), "restored_at": int(time.time() * 1000)}
