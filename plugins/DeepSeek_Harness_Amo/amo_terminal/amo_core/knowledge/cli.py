# -*- coding: utf-8 -*-
"""AKC 运维命令行（只读接口 + 安全的备份/导出）。

用法：

    python -m amo_core.knowledge.cli --base /tmp/x stats
    python -m amo_core.knowledge.cli health
    python -m amo_core.knowledge.cli backup --tag nightly
    python -m amo_core.knowledge.cli prune --keep 7
    python -m amo_core.knowledge.cli export
    python -m amo_core.knowledge.cli restore --file <备份路径> --yes

为什么用 CLI 当「只读接口」：面板（WebUI）不在本项目范围内，运维需要的是一个
不依赖运行中进程、可以随时执行的入口；``stats/health/export`` 不写业务数据，
``backup/prune`` 只动 backups/，``restore`` 必须显式 --yes 且先自备份。
"""

from __future__ import annotations

import argparse
import json
import os
import sys

from . import backup as backup_mod
from .database import now_ms
from .manager import KnowledgeManager

__all__ = ["main", "run_command"]


def _manager(base: str = "", db_path: str = "") -> KnowledgeManager:
    return KnowledgeManager(base_dir=base, db_path=db_path)


def _service(manager):
    from .service import KnowledgeService

    return KnowledgeService(manager, caller="admin")


def export_json(manager, path: str = "", limit: int = 100000) -> dict:
    """把知识、来源、关系导出成一个 JSON 文件（只读，不删数据）。"""
    service = _service(manager)
    out_dir = os.path.join(manager.data_dir, "exports")
    os.makedirs(out_dir, exist_ok=True)
    target = path or os.path.join(
        out_dir, "akc-%s.json" % time_stamp())
    entries = manager.db.fetchall(
        "SELECT * FROM knowledge_entries ORDER BY created_at ASC LIMIT ?", (int(limit),))
    payload = {
        "app": "AKC",
        "schema_version": manager.schema_version,
        "exported_at": now_ms(),
        "stats": {key: value for key, value in service.stats().items() if key != "tables"},
        "entries": [dict(row) for row in entries],
        "sources": [dict(row) for row in manager.db.fetchall(
            "SELECT * FROM knowledge_sources ORDER BY collected_at ASC")],
        "relations": [dict(row) for row in manager.db.fetchall(
            "SELECT * FROM knowledge_relations ORDER BY created_at ASC")],
        "conflicts": [dict(row) for row in manager.db.fetchall(
            "SELECT * FROM knowledge_conflicts ORDER BY created_at ASC")],
    }
    tmp = target + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=1)
    os.replace(tmp, target)
    return {"ok": True, "path": target, "entries": len(payload["entries"]),
            "bytes": os.path.getsize(target)}


def time_stamp() -> str:
    import time as _time

    return _time.strftime("%Y%m%d-%H%M%S", _time.gmtime())


def run_command(command: str, *, base: str = "", db_path: str = "", tag: str = "manual",
                keep: int = backup_mod.DEFAULT_KEEP, path: str = "", file: str = "",
                yes: bool = False) -> dict:
    """按命令执行；返回结构化结果，方便测试与脚本复用。"""
    manager = _manager(base=base, db_path=db_path)
    state = manager.init()
    try:
        if state.value not in ("ready", "degraded"):
            return {"ok": False, "state": state.value, "errors": list(manager.errors)}
        if command == "stats":
            return {"ok": True, "stats": _service(manager).stats()}
        if command == "health":
            return {"ok": True, "health": manager.health_check()}
        if command == "backup":
            return {"ok": True, "path": backup_mod.create(manager, tag=tag)}
        if command == "prune":
            return {"ok": True, "removed": backup_mod.prune(manager, keep=keep)}
        if command == "backups":
            return {"ok": True, "items": backup_mod.list_backups(manager)}
        if command == "export":
            return export_json(manager, path=path)
        if command == "restore":
            return backup_mod.restore(manager, file, allow_overwrite=bool(yes))
        return {"ok": False, "error": "未知命令：%s" % command}
    except Exception as exc:
        # CLI 是给人/脚本用的：错误也要以 JSON 返回，别甩 traceback 当输出
        return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}
    finally:
        manager.close()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="amo_core.knowledge.cli",
                                     description="AKC 知识库运维（只读 + 安全备份）")
    parser.add_argument("command", choices=("stats", "health", "backup", "prune",
                                            "backups", "export", "restore"))
    parser.add_argument("--base", default="", help="数据根目录（默认 AstrBot data）")
    parser.add_argument("--db", default="", help="直接指定 knowledge.db 路径")
    parser.add_argument("--tag", default="manual")
    parser.add_argument("--keep", type=int, default=backup_mod.DEFAULT_KEEP)
    parser.add_argument("--path", default="", help="export 输出路径")
    parser.add_argument("--file", default="", help="restore 的备份文件")
    parser.add_argument("--yes", action="store_true", help="restore 必须显式确认")
    args = parser.parse_args(argv)

    result = run_command(args.command, base=args.base, db_path=args.db, tag=args.tag,
                         keep=args.keep, path=args.path, file=args.file, yes=args.yes)
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
