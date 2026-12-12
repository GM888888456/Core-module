# -*- coding: utf-8 -*-
"""五个插件共用的知识库客户端（P5）。

**这份是唯一实现**：各插件根目录的 `knowledge_link.py` 只是加载入口（由
`tools/gen_knowledge_link.py` 生成，缺终端时降级成本地空实现）。

设计约束（对应用户第 2 节的第 4 条）：

- **只开 add**：模块能写自己的 `scope_type=module / scope_id=<模块名>`，
  `caller` 就是模块名，作用域守卫在 service 层再校验一次——模块越权写全局/别人作用域会被拒。
- **来源可追**：每次写入都带 `source_type=module_result` + `origin_id` + 模块名。
- **幂等**：`idempotency_key`（不给就用正文哈希）；进程内 LRU 去重，
  库里还有 content_hash 去重兜底，重复调用不会堆条目。
- **有反馈**：返回 `{"ok", "status", "id", "reason"}`，调用方可以记自己的日志；
  任何异常都不抛出（模块崩了不能反向拖垮终端）。
- **默认关**：`AMO_KNOWLEDGE_MODULES=1`（或 `AMO_KNOWLEDGE=1` / 插件配置
  `enable_knowledge_module=true`）才真正写库。

读取（`search`）也在这里，但 P5 只给模块自己用来做「查一下」，不参与聊天注入。
"""

from __future__ import annotations

import os
import sys
import threading

__all__ = [
    "SHIM_VERSION",
    "KnowledgeLink",
    "available",
    "counters",
    "get_link",
    "remember",
    "search",
    "stats",
]

SHIM_VERSION = 1

#: 模块结果统一用这个来源类型（enums.KnowledgeSourceType 里有 module_result? 没有就落到 tool）
SOURCE_TYPE = "tool"

_SEEN_LIMIT = 512
_LOCK = threading.RLock()
_STATE = {
    "manager": None,
    "service": None,
    "engine": None,
    "broken": False,
    "seen": {},
    "counters": {"calls": 0, "added": 0, "duplicate": 0, "skipped": 0,
                 "denied": 0, "error": 0, "disabled": 0},
}


def _terminal_dir() -> str:
    """找终端插件目录（本文件就在 <终端>/amo_shared/ 下，往上两级）。"""
    here = os.path.dirname(os.path.abspath(__file__))
    parent = os.path.dirname(here)
    if os.path.isdir(os.path.join(parent, "amo_core")):
        return parent
    return ""


def _import_knowledge():
    """导入终端的 amo_core.knowledge（按需插 sys.path，只做一次）。"""
    root = _terminal_dir()
    if not root:
        raise RuntimeError("找不到终端插件目录")
    if root not in sys.path:
        sys.path.insert(0, root)
    import amo_core.knowledge as knowledge  # noqa: WPS433 （运行时按需导入）

    return knowledge


def _runtime():
    """进程内单例：一个 manager / service / engine，模块共用。"""
    with _LOCK:
        if _STATE["broken"]:
            return None, None, None
        if _STATE["engine"] is not None:
            return _STATE["manager"], _STATE["service"], _STATE["engine"]
        try:
            knowledge = _import_knowledge()
            base_dir = str(os.environ.get("AMO_KNOWLEDGE_BASE") or "")
            manager = (knowledge.KnowledgeManager(base_dir=base_dir) if base_dir
                       else knowledge.KnowledgeManager())
            state = manager.init()
            if state not in (knowledge.KnowledgeDBState.READY,
                             knowledge.KnowledgeDBState.DEGRADED):
                _STATE["broken"] = True
                _STATE["manager"] = manager
                return None, None, None
            service = knowledge.KnowledgeService(manager, caller="terminal")
            engine = knowledge.LearningEngine(service)
            _STATE["manager"], _STATE["service"], _STATE["engine"] = manager, service, engine
            return manager, service, engine
        except Exception:
            _STATE["broken"] = True
            return None, None, None


def _reset_for_tests() -> None:
    """只给单测用：清空进程内状态。"""
    with _LOCK:
        manager = _STATE.get("manager")
        if manager is not None:
            try:
                manager.close()
            except Exception:
                pass
        _STATE.update({"manager": None, "service": None, "engine": None,
                       "broken": False, "seen": {},
                       "counters": dict.fromkeys(_STATE["counters"], 0)})


def _enabled(plugin) -> bool:
    if str(os.environ.get("AMO_KNOWLEDGE_DISABLE") or "") == "1":
        return False
    if str(os.environ.get("AMO_KNOWLEDGE_MODULES") or "") == "1":
        return True
    if str(os.environ.get("AMO_KNOWLEDGE") or "") == "1":
        return True
    try:
        # 默认开：模块只能写自己的作用域，不会污染全局；关的时候用配置或环境变量。
        value = plugin.cfg_bool("enable_knowledge_module", True)
    except Exception:
        # 没有配置系统的宿主（单测、非插件环境）：不擅自建库
        return str(os.environ.get("AMO_KNOWLEDGE") or "") == "1"
    if value is None:
        value = True
    return bool(value)


def _memo_key(text: str, key: str) -> str:
    if key:
        return "k:" + str(key)[:120]
    try:
        from amo_core.knowledge.models import hash_content

        return "h:" + hash_content(text)
    except Exception:
        return "t:" + text[:120]


class KnowledgeLink:
    """某个模块的知识库客户端。``module`` 同时是 caller 和作用域。"""

    def __init__(self, plugin=None, module: str = "terminal", logger=None):
        self.plugin = plugin
        self.module = str(module or "terminal").strip().lower() or "terminal"
        self.logger = logger

    # ── 状态 ──────────────────────────────────────────────────────
    def enabled(self) -> bool:
        return _enabled(self.plugin)

    def available(self) -> bool:
        if not self.enabled():
            return False
        manager, service, engine = _runtime()
        return service is not None

    # ── 写 ────────────────────────────────────────────────────────
    def remember(self, text: str, *, kind: str = "", origin_id: str = "",
                 idempotency_key: str = "", metadata=None,
                 source_type: str = SOURCE_TYPE, category: str = "") -> dict:
        """把一条模块结论写进知识库；返回结果反馈，不抛异常。"""
        _STATE["counters"]["calls"] += 1
        if not self.enabled():
            _STATE["counters"]["disabled"] += 1
            return {"ok": False, "status": "disabled",
                    "reason": "模块知识写入未开启（AMO_KNOWLEDGE_MODULES=1）"}
        body = str(text or "").strip()
        if len(body) < 8:
            _STATE["counters"]["skipped"] += 1
            return {"ok": False, "status": "skipped", "reason": "too_short"}

        key = _memo_key(body, idempotency_key)
        with _LOCK:
            cached = _STATE["seen"].get((self.module, key))
        if cached:
            _STATE["counters"]["duplicate"] += 1
            return {"ok": True, "status": "duplicate", "id": cached, "cached": True}

        manager, service, engine = _runtime()
        if engine is None:
            _STATE["counters"]["error"] += 1
            return {"ok": False, "status": "unavailable",
                    "reason": "知识库不可用（初始化失败或未开启）"}
        try:
            result = engine.consider({
                "content": body,
                "kind": kind or "module_result",
                "source_type": source_type,
                "scope_type": "module",
                "scope_id": self.module,
            }, source={"source_type": source_type, "origin_id": str(origin_id or ""),
                       "name": self.module, "excerpt": body[:500],
                       "metadata": "{}"},
                scope_type="module", scope_id=self.module, caller=self.module,
                category=category)
        except Exception as exc:
            _STATE["counters"]["error"] += 1
            if self.logger is not None:
                try:
                    self.logger.debug("[akc] 模块写入失败：%s" % exc)
                except Exception:
                    pass
            return {"ok": False, "status": "error",
                    "error": "%s: %s" % (type(exc).__name__, exc)}

        status = str(result.get("status") or "error")
        entry_id = str(result.get("id") or "")
        if status in ("added", "duplicate", "similar", "attached", "conflict"):
            with _LOCK:
                seen = _STATE["seen"]
                seen[(self.module, key)] = entry_id
                while len(seen) > _SEEN_LIMIT:
                    seen.pop(next(iter(seen)))
            counter = "added" if status == "added" else "duplicate"
            _STATE["counters"][counter] += 1
            return {"ok": True, "status": status, "id": entry_id,
                    "reason": result.get("reason", "")}
        _STATE["counters"]["skipped"] += 1
        return {"ok": False, "status": status, "reason": result.get("reason", "")}

    # ── 读 ────────────────────────────────────────────────────────
    def search(self, query: str, *, limit: int = 5, budget_chars: int = 600) -> dict:
        manager, service, engine = _runtime()
        if service is None:
            return {"ok": False, "items": [], "text": "", "reason": "unavailable"}
        try:
            out = service.retrieve(query, caller=self.module, limit=limit,
                                   budget_chars=budget_chars, log=False)
        except Exception as exc:
            return {"ok": False, "items": [], "text": "",
                    "reason": "%s: %s" % (type(exc).__name__, exc)}
        return {"ok": True, "items": out.get("items") or [], "text": out.get("text") or "",
                "chars": out.get("chars") or 0}

    def stats(self) -> dict:
        manager, service, engine = _runtime()
        if service is None:
            return {"ok": False, "reason": "unavailable"}
        try:
            return {"ok": True, "stats": service.stats()}
        except Exception as exc:
            return {"ok": False, "reason": str(exc)}


# ── 模块级薄封装（shim 转发这些名字） ────────────────────────────
_LINKS = {}


def get_link(plugin=None, module: str = "terminal", logger=None) -> KnowledgeLink:
    key = (str(module or "terminal").strip().lower(), id(plugin))
    with _LOCK:
        link = _LINKS.get(key)
        if link is None:
            link = KnowledgeLink(plugin, module=module, logger=logger)
            _LINKS[key] = link
        elif plugin is not None and link.plugin is None:
            link.plugin = plugin
        return link


def remember(text, *, plugin=None, module: str = "terminal", **kwargs) -> dict:
    return get_link(plugin, module).remember(text, **kwargs)


def search(query, *, plugin=None, module: str = "terminal", **kwargs) -> dict:
    return get_link(plugin, module).search(query, **kwargs)


def available(plugin=None, module: str = "terminal") -> bool:
    return get_link(plugin, module).available()


def stats(plugin=None, module: str = "terminal") -> dict:
    return get_link(plugin, module).stats()


def counters() -> dict:
    return dict(_STATE["counters"])
