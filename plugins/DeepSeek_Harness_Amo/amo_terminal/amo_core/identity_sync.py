# -*- coding: utf-8 -*-
"""人格改名自动同步（Identity Sync）。

唯一真源：AstrBot 人格正文里的 ``姓名：X（别名、……）``。
插件每次解析人格都会比对上次的名字；一旦变化，就把散落在各处的旧名一次改干净：

1. 记忆库命名空间 ``bot_id``（不迁就会跟新名字分家，几万条历史读不到）
2. kv 里的世界观 / 日程缓存
3. ``world/entries/*.json``、``WORLD.md``、``story/lineage.py``
4. 出口清洗、自称名单、上下文里的「她自己」名单
5. 共享身份文件 ``plugin_data/amo_identity.json``（公司/出图等插件读它）
6. 人格正文里残留的旧名（写前备份；配置 ``identity_fix_persona`` 可关）

任何一步失败都不影响聊天；记忆库迁移失败时会把 ``data_bot_id_pin`` 钉在旧名上，
之后每次心跳重试，避免新消息写进一个空命名空间。
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import time

try:
    from astrbot.api import logger
except Exception:  # pragma: no cover
    import logging

    logger = logging.getLogger("amo_terminal")

try:
    from .identity_store import identity_path, save_identity
except ImportError:  # pragma: no cover
    from identity_store import identity_path, save_identity  # type: ignore


def _now_tag() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


def _backup(path: str) -> str:
    if not os.path.isfile(path):
        return ""
    dst = path + ".bak.identity." + _now_tag()
    try:
        shutil.copy2(path, dst)
        return dst
    except Exception:
        return ""


def _replace_file(path: str, old: str, new: str) -> int:
    """按 old→new 改一个文本文件；有变化才落盘（写前备份）。返回替换次数。"""
    if not old or not new or old == new or not os.path.isfile(path):
        return 0
    try:
        with open(path, encoding="utf-8") as stream:
            text = stream.read()
    except Exception:
        return 0
    count = text.count(old)
    if not count:
        return 0
    _backup(path)
    try:
        with open(path, "w", encoding="utf-8") as stream:
            stream.write(text.replace(old, new))
    except Exception:
        return 0
    return count


def _alias_map(old_aliases, new_aliases, new_name):
    """旧别名 → 新名字：新别名里已经有的不动，其余并到新名字上。"""
    fresh = {str(a or "").strip() for a in (new_aliases or [])}
    mapping = {}
    for item in old_aliases or []:
        text = str(item or "").strip()
        if text and text not in fresh:
            mapping[text] = new_name
    return mapping


def _replace_obj(value, pairs):
    """递归替换 JSON 结构里的字符串；返回 (新值, 改动数)。"""
    if isinstance(value, str):
        out = value
        for old, new in pairs:
            if old and new and old != new:
                out = out.replace(old, new)
        return out, (0 if out == value else 1)
    if isinstance(value, list):
        total = 0
        rows = []
        for item in value:
            fresh, n = _replace_obj(item, pairs)
            rows.append(fresh)
            total += n
        return rows, total
    if isinstance(value, dict):
        total = 0
        data = {}
        for key, item in value.items():
            fresh, n = _replace_obj(item, pairs)
            data[key] = fresh
            total += n
        return data, total
    return value, 0


def _rewrite_kv(plugin, old_name: str, new_name: str, old_aliases, new_aliases) -> dict:
    pairs = []
    if old_name and new_name and old_name != new_name:
        pairs.append((old_name, new_name))
    pairs.extend(_alias_map(old_aliases, new_aliases, new_name).items())
    if not pairs:
        return {"changed": 0}
    changed = 0
    for key in ("worldview", "schedule", "schedule_ctx", "schedule_profile"):
        try:
            value = plugin.db.kv_get(key, None)
        except Exception:
            continue
        if not value:
            continue
        fresh, n = _replace_obj(value, pairs)
        if n:
            try:
                plugin.db.kv_set(key, fresh)
                changed += n
            except Exception:
                pass
    try:
        state = getattr(plugin, "state", None)
        if state is not None and isinstance(getattr(state, "worldview", None), dict):
            fresh, n = _replace_obj(state.worldview, pairs)
            if n:
                state.worldview = fresh
                changed += n
    except Exception:
        pass
    return {"changed": changed}


def _rewrite_world(plugin, old_name: str, new_name: str) -> dict:
    """世界词条 / 世界观文档 / 族谱里的她，跟着改名。"""
    if not old_name or not new_name or old_name == new_name:
        return {"files": 0}
    root = str(getattr(plugin, "plugin_dir", "") or "")
    if not root:
        return {"files": 0}
    targets = []
    entries = os.path.join(root, "world", "entries")
    if os.path.isdir(entries):
        for name in sorted(os.listdir(entries)):
            if name.endswith(".json"):
                targets.append(os.path.join(entries, name))
    targets.append(os.path.join(root, "world", "WORLD.md"))
    targets.append(os.path.join(root, "story", "lineage.py"))
    files = 0
    hits = 0
    for path in targets:
        n = _replace_file(path, old_name, new_name)
        if n:
            files += 1
            hits += n
    return {"files": files, "hits": hits}


async def _migrate_memory(plugin, old: str, new: str, old_aliases, new_aliases):
    """把记忆库的 bot_id 从旧名迁到新名；返回结果 dict / None（失败）。"""
    result = None
    try:
        result = await plugin._data_call("rename_bot", old, new, old_aliases, new_aliases)
    except Exception as exc:
        logger.warning("[amo] 记忆库改名调用失败：%s" % exc)
    if result is None:
        store = None
        try:
            store = plugin._data_store()
        except Exception:
            store = None
        method = getattr(store, "rename_bot", None) if store is not None else None
        if callable(method):
            try:
                result = await asyncio.to_thread(method, old, new, old_aliases, new_aliases)
            except Exception as exc:
                logger.warning("[amo] 记忆库改名（直连）失败：%s" % exc)
    return result


def _memory_ok(result) -> bool:
    return isinstance(result, dict) and bool(result.get("ok"))


async def _fix_persona(plugin, umo: str, old_name: str, new_name: str) -> str:
    """人格正文里如果还残留旧名（改姓名的常见漏改），自动改掉并留备份。"""
    if not old_name or not new_name or old_name == new_name:
        return "clean"
    if not plugin.cfg_bool("identity_fix_persona", True):
        return "off"
    try:
        persona = await plugin._resolve_persona(umo)
    except Exception as exc:
        return "error:%s" % exc
    if not persona:
        return "no-persona"
    try:
        pid = str(persona.get("name") or "")
        prompt = str(persona.get("prompt") or "")
    except Exception:
        pid = str(getattr(persona, "name", "") or "")
        prompt = str(getattr(persona, "prompt", "") or "")
    if not pid or not prompt or old_name not in prompt:
        return "clean"
    fresh = prompt.replace(old_name, new_name)
    folder = os.path.dirname(identity_path(getattr(plugin, "plugin_dir", ""))) or getattr(plugin, "plugin_dir", "")
    try:
        backup = os.path.join(folder, "persona_before_rename_%s.txt" % _now_tag())
        with open(backup, "w", encoding="utf-8") as stream:
            stream.write(prompt)
    except Exception:
        backup = ""
    manager = getattr(getattr(plugin, "context", None), "persona_manager", None)
    if manager is None:
        return "no-manager"
    try:
        await manager.update_persona(pid, system_prompt=fresh)
    except Exception as exc:
        logger.warning("[amo] 回写人格正文失败：%s" % exc)
        return "error:%s" % exc
    for attr in ("_persona_obj_cache", "_persona_name_cache"):
        try:
            getattr(plugin, attr, {}).clear()
        except Exception:
            pass
    try:
        plugin.llm._persona_cache.clear()
        plugin.llm._archive_cache.clear()
    except Exception:
        pass
    try:
        await plugin.llm.persona_archive(umo)
    except Exception:
        pass
    logger.info("[amo] 人格正文里的旧名已改为「%s」，原稿备份：%s", new_name, backup or "未写")
    return "fixed"


def seed_runtime_names(plugin, name: str, aliases) -> None:
    """启动时先把「上次记住的名字」灌进名单（不触发同步、不写库）。

    名单是运行时状态，插件一重启就空；不先灌进去，「她自己的名字不能当他的昵称」
    这类校验会短暂失效，直到下一次改名才被填上。
    """
    name = str(name or "").strip()
    if not name:
        return
    names = [name] + [str(a).strip() for a in (aliases or []) if str(a).strip()]
    try:
        from . import context as _context
        from . import learn as _learn
    except ImportError:  # pragma: no cover
        try:
            import context as _context  # type: ignore
            import learn as _learn  # type: ignore
        except ImportError:
            _context = _learn = None
    for module in (_context, _learn):
        setter = getattr(module, "set_self_names", None) if module is not None else None
        if callable(setter):
            try:
                setter(names)
            except Exception:
                pass
    try:
        try:
            from .output_sanitizer import role_prefix
        except ImportError:  # pragma: no cover
            from output_sanitizer import role_prefix  # type: ignore
        role_prefix.set_self_names(names)
    except Exception:
        pass


def apply_runtime_names(plugin, name: str, aliases) -> None:
    """把新名字灌进运行时：本体、别名、自称名单、出口清洗。"""
    name = str(name or "").strip()
    aliases = [str(a).strip() for a in (aliases or []) if str(a).strip()]
    if not name:
        return
    try:
        plugin.bot_name = name
        plugin.persona_name = name
        plugin.bot_aliases = list(dict.fromkeys(aliases))
    except Exception:
        pass
    try:
        plugin.db.kv_set("bot_name_last", name)
        plugin.db.kv_set("bot_aliases_last", aliases)
    except Exception:
        pass
    names = [name] + aliases
    try:
        from . import context as _context
        from . import learn as _learn
    except ImportError:  # pragma: no cover
        try:
            import context as _context  # type: ignore
            import learn as _learn  # type: ignore
        except ImportError:
            _context = _learn = None
    for module in (_context, _learn):
        setter = getattr(module, "set_self_names", None) if module is not None else None
        if callable(setter):
            try:
                setter(names)
            except Exception:
                pass
    try:
        try:
            from .output_sanitizer import role_prefix
        except ImportError:  # pragma: no cover
            from output_sanitizer import role_prefix  # type: ignore
        role_prefix.set_self_names(names)
    except Exception:
        pass
    for attr in ("_persona_name_cache",):
        try:
            getattr(plugin, attr, {}).clear()
        except Exception:
            pass


async def retry_identity_migration(plugin, name: str) -> None:
    """上次记忆库没迁成功：每次心跳再试一次，成功才放开 bot_id。"""
    if not name:
        return
    try:
        pin = str(plugin.db.kv_get("data_bot_id_pin", "") or "").strip()
    except Exception:
        pin = ""
    if not pin or pin == name:
        return
    result = await _migrate_memory(plugin, pin, name, [], [])
    if _memory_ok(result):
        try:
            plugin.db.kv_set("data_bot_id_pin", "")
        except Exception:
            pass
        logger.info("[amo] 记忆库补迁完成：%s → %s" % (pin, name))


async def _late_pass(plugin, old_name, new_name, old_aliases, new_aliases) -> None:
    """迁移完成后再扫一遍：改名瞬间正在处理的消息可能还落在旧命名空间。"""
    await asyncio.sleep(2.0)
    try:
        result = await _migrate_memory(plugin, old_name, new_name, old_aliases, new_aliases)
    except Exception:
        return
    if _memory_ok(result) and int(result.get("updated") or 0):
        logger.info("[amo] 改名收尾：并发窗口里又补迁了 %s 行" % result.get("updated"))


async def sync_identity(plugin, old_name, new_name, old_aliases=None, new_aliases=None, umo="") -> dict:
    old_name = str(old_name or "").strip()
    new_name = str(new_name or "").strip()
    old_aliases = [str(a).strip() for a in (old_aliases or []) if str(a).strip()]
    new_aliases = [str(a).strip() for a in (new_aliases or []) if str(a).strip()]
    if not new_name:
        return {}
    if getattr(plugin, "_identity_syncing", False):
        return {"busy": True}
    plugin._identity_syncing = True
    try:
        report = {"old": old_name, "new": new_name, "aliases": new_aliases}
        if old_name and old_name != new_name:
            result = await _migrate_memory(plugin, old_name, new_name, old_aliases, new_aliases)
            report["memory"] = result if isinstance(result, dict) else str(result)
            if not _memory_ok(result):
                try:
                    plugin.db.kv_set("data_bot_id_pin", old_name)
                except Exception:
                    pass
                logger.error("[amo] 记忆库改名未完成，bot_id 暂钉在「%s」，稍后自动重试" % old_name)
            else:
                try:
                    plugin.db.kv_set("data_bot_id_pin", "")
                except Exception:
                    pass
        report["kv"] = _rewrite_kv(plugin, old_name, new_name, old_aliases, new_aliases)
        report["world"] = _rewrite_world(plugin, old_name, new_name)
        report["persona"] = await _fix_persona(plugin, umo, old_name, new_name)
        apply_runtime_names(plugin, new_name, new_aliases)
        path = save_identity(getattr(plugin, "plugin_dir", ""), new_name, new_aliases, old_name=old_name)
        report["shared"] = path
        try:
            plugin.db.kv_set("identity_sync_last", {
                "ts": int(time.time()),
                "name": new_name,
                "aliases": new_aliases,
                "old": old_name,
                "memory": report.get("memory"),
                "world": report.get("world"),
                "persona": report.get("persona"),
            })
        except Exception:
            pass
        if old_name and old_name != new_name and _memory_ok(report.get("memory")):
            try:
                asyncio.ensure_future(
                    _late_pass(plugin, old_name, new_name, old_aliases, new_aliases)
                )
            except Exception:
                pass
        logger.info(
            "[amo] 人格改名自动同步：%s → %s（别名：%s）｜记忆库：%s｜kv：%s｜世界文件：%s｜人格正文：%s",
            old_name or "?", new_name, "、".join(new_aliases) or "无",
            (report.get("memory") or {}).get("updated", report.get("memory")) if isinstance(report.get("memory"), dict) else report.get("memory"),
            report.get("kv"), report.get("world"), report.get("persona"),
        )
        return report
    finally:
        plugin._identity_syncing = False


__all__ = ["sync_identity", "retry_identity_migration", "apply_runtime_names", "seed_runtime_names"]
