# -*- coding: utf-8 -*-
"""五个业务插件共用的 Module-database HTTP 记忆客户端。

本文件只通过 Module-database 的认证 HTTP API 读写记忆，不再初始化
Terminal 私有 SQLite KnowledgeManager。PostgreSQL 凭据只留在数据平台；
每个插件使用独立 API token 和最小权限域。
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from datetime import datetime, timezone
import urllib.error
import urllib.request
from typing import Any

__all__ = [
    "SHIM_VERSION", "KnowledgeLink", "available", "counters", "get_link",
    "remember", "search", "stats",
]

SHIM_VERSION = 2
SOURCE_TYPE = "PLUGIN_EVENT"
_SEEN_LIMIT = 512
_LOCK = threading.RLock()
_LINKS: dict[tuple[str, int], "KnowledgeLink"] = {}
_STATE = {
    "seen": {},
    "counters": {
        "calls": 0, "added": 0, "duplicate": 0, "skipped": 0,
        "denied": 0, "error": 0, "disabled": 0, "read": 0,
    },
}


class _ApiError(RuntimeError):
    def __init__(self, status_code: int, detail: Any):
        self.status_code = status_code
        self.detail = detail
        super().__init__("Module-database HTTP %s: %s" % (status_code, detail))


def _reset_for_tests() -> None:
    with _LOCK:
        _STATE["seen"].clear()
        for key in _STATE["counters"]:
            _STATE["counters"][key] = 0


def _module_env(module: str, suffix: str) -> str:
    name = str(module or "terminal").strip().upper().replace("-", "_")
    return "AMO_DATA_%s_%s" % (suffix, name)


def _legacy_read_domains(module: str) -> list[str]:
    raw = str(os.environ.get(_module_env(module, "READ_DOMAINS")) or "").strip()
    if not raw:
        values = ["module." + str(module or "terminal").strip().lower()]
    else:
        try:
            parsed = json.loads(raw) if raw.startswith("[") else None
        except Exception:
            parsed = None
        values = parsed if isinstance(parsed, list) else raw.split(",")
    return list(dict.fromkeys(
        str(value).strip()[:60] for value in values
        if isinstance(value, str) and str(value).strip()
    ))[:30]


def _legacy_lifecycle_state(item: dict) -> str:
    verification = str(item.get("verification") or "").strip().upper()
    if verification in {"REJECTED", "SUPERSEDED"}:
        return "SEALED"
    if verification in {"DISPUTED", "PROPOSED"}:
        return "QUARANTINED"
    valid_to = item.get("valid_to")
    if valid_to:
        try:
            value = valid_to if isinstance(valid_to, datetime) else datetime.fromisoformat(
                str(valid_to).replace("Z", "+00:00")
            )
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            if value < datetime.now(timezone.utc):
                return "STALE"
        except (TypeError, ValueError):
            pass
    return "ACTIVE"


def _load_env_file() -> None:
    """Load missing AMO_DATA_* credentials without overriding process environment."""
    path = str(os.environ.get("AMO_DATA_ENV_FILE") or "/AstrBot/data/amo_data.env")
    try:
        with open(path, "r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.partition("=")
                key = key.strip()
                if key.startswith("AMO_DATA_") and key not in os.environ:
                    os.environ[key] = value.strip()
    except OSError:
        return


def _http_json(
    method: str,
    url: str,
    *,
    token: str,
    payload: dict | None = None,
    timeout: float = 5.0,
) -> Any:
    headers = {"Accept": "application/json", "Authorization": "Bearer " + token}
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
            if not raw:
                return {}
            return json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            detail = json.loads(raw.decode("utf-8")) if raw else {}
        except Exception:
            detail = raw.decode("utf-8", errors="replace")[:1000]
        raise _ApiError(exc.code, detail) from exc
    except Exception as exc:
        raise RuntimeError("%s: %s" % (type(exc).__name__, exc)) from exc


def _enabled(plugin) -> bool:
    if str(os.environ.get("AMO_KNOWLEDGE_DISABLE") or "") == "1":
        return False
    if str(os.environ.get("AMO_KNOWLEDGE_MODULES") or "") == "1":
        return True
    if str(os.environ.get("AMO_KNOWLEDGE") or "") == "1":
        return True
    # AstrBot 插件的 config 通常是 dict-like；部分模块没有 cfg_bool 方法。
    # 必须读取 schema 中的 enable_knowledge_module，否则用户关闭开关也会继续访问远端。
    try:
        getter = getattr(plugin, "cfg_bool", None)
        if callable(getter):
            value = getter("enable_knowledge_module", True)
        else:
            config = getattr(plugin, "config", {}) or {}
            value = config.get("enable_knowledge_module", True) if hasattr(config, "get") else True
        if value is None:
            return True
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "yes", "on"}
        return bool(value)
    except Exception:
        # 独立插件没有该配置项时默认启用；是否真正可用仍由独立 token 决定。
        return True


def _memo_key(text: str, key: str) -> str:
    if key:
        return str(key)[:200]
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class KnowledgeLink:
    """单个插件的外置记忆 API 客户端；module 由服务端 token 权限再次约束。"""

    def __init__(self, plugin=None, module: str = "terminal", logger=None):
        self.plugin = plugin
        self.module = str(module or "terminal").strip().lower() or "terminal"
        self.logger = logger

    def _config(self) -> tuple[str, str, str, float]:
        _load_env_file()
        base_url = (
            os.environ.get("AMO_DATA_API_URL")
            or os.environ.get("AMO_KNOWLEDGE_API_URL")
            or ""
        ).strip().rstrip("/")
        token = (
            os.environ.get(_module_env(self.module, "API_TOKEN"))
            or ""
        ).strip()
        if not token and str(os.environ.get("AMO_DATA_ALLOW_SHARED_TOKEN") or "") == "1":
            token = str(os.environ.get("AMO_DATA_API_TOKEN") or "").strip()
        owner_id = (
            os.environ.get(_module_env(self.module, "OWNER_ENTITY_ID"))
            or os.environ.get("AMO_DATA_OWNER_ENTITY_ID")
            or ""
        ).strip()
        try:
            timeout = max(1.0, min(float(os.environ.get("AMO_DATA_API_TIMEOUT") or 5), 20.0))
        except (TypeError, ValueError):
            timeout = 5.0
        return base_url, token, owner_id, timeout

    def _request(self, method: str, path: str, payload: dict | None = None) -> Any:
        base_url, token, _owner_id, timeout = self._config()
        if not base_url:
            raise RuntimeError("AMO_DATA_API_URL 未配置")
        if not token:
            raise RuntimeError("%s 未配置独立 API token" % _module_env(self.module, "API_TOKEN"))
        return _http_json(
            method, base_url + path, token=token, payload=payload, timeout=timeout
        )

    def enabled(self) -> bool:
        return _enabled(self.plugin)

    def configuration_status(self) -> dict:
        """Expose safe, non-secret diagnostics for module API status endpoints."""
        base_url, token, owner_id, timeout = self._config()
        missing = []
        if not base_url:
            missing.append("AMO_DATA_API_URL")
        if not token:
            missing.append(_module_env(self.module, "API_TOKEN"))
        if not owner_id:
            missing.append(_module_env(self.module, "OWNER_ENTITY_ID"))
        return {
            "module": self.module,
            "enabled": bool(self.enabled()),
            "api_url_configured": bool(base_url),
            "module_token_configured": bool(token),
            "owner_entity_configured": bool(owner_id),
            "timeout_seconds": timeout,
            "missing": missing,
        }

    def available(self) -> bool:
        if not self.enabled():
            return False
        base_url, token, owner_id, _timeout = self._config()
        if not base_url or not token or not owner_id:
            return False
        try:
            result = self._request("GET", "/health/ready")
            return str((result or {}).get("status") or "").lower() == "ready"
        except Exception as exc:
            self._log("记忆库健康检查失败：%s" % exc)
            return False

    def _log(self, message: str) -> None:
        if self.logger is not None:
            try:
                self.logger.warning("[amo-data] %s" % message)
            except Exception:
                pass

    def remember(
        self,
        text: str,
        *,
        kind: str = "",
        origin_id: str = "",
        idempotency_key: str = "",
        metadata=None,
        source_type: str = SOURCE_TYPE,
        category: str = "",
    ) -> dict:
        _STATE["counters"]["calls"] += 1
        if not self.enabled():
            _STATE["counters"]["disabled"] += 1
            return {"ok": False, "status": "disabled", "reason": "module_memory_disabled"}
        body = str(text or "").strip()
        if len(body) < 8:
            _STATE["counters"]["skipped"] += 1
            return {"ok": False, "status": "skipped", "reason": "too_short"}

        base_url, token, owner_id, timeout = self._config()
        if not base_url or not token or not owner_id:
            _STATE["counters"]["error"] += 1
            return {
                "ok": False, "status": "misconfigured",
                "reason": "需要配置 AMO_DATA_API_URL、模块独立 token 和 owner entity UUID",
            }

        key = _memo_key(body, idempotency_key)
        cache_key = (self.module, key)
        with _LOCK:
            cached = _STATE["seen"].get(cache_key)
        if cached:
            _STATE["counters"]["duplicate"] += 1
            return {"ok": True, "status": "duplicate", "id": cached, "cached": True}

        normalized_kind = str(kind or "MODULE_RESULT").strip().upper()[:60]
        allowed_categories = {
            "IDENTITY", "EDUCATION_TRANSITION", "ACADEMIC_EXPERIENCE", "FRIENDSHIP",
            "FAMILY", "INTEREST", "SKILL", "WORK", "RELATIONSHIP", "HEALTH",
            "MILESTONE", "DAILY_LIFE", "OTHER",
        }
        normalized_category = str(category or "OTHER").strip().upper()
        if normalized_category not in allowed_categories:
            normalized_category = "OTHER"
        first_line = next((line.strip() for line in body.splitlines() if line.strip()), body)
        source_ref = str(origin_id or "")
        if not source_ref:
            source_ref = "%s:%s:%s" % (self.module, str(source_type or SOURCE_TYPE), key[:120])
        payload = {
            "owner_entity_id": owner_id,
            "memory_type": normalized_kind,
            "domain": "module." + self.module,
            "title": first_line[:300],
            "summary": body[:2000],
            "content": body[:30000],
            "event_precision": "UNKNOWN",
            "clarity": "CLEAR",
            "importance": 50,
            "visibility": "PRIVATE",
            "verification": "UNCONFIRMED",
            "source_ref": source_ref[:500],
            "idempotency_key": ("module:" + self.module + ":" + key)[:200],
            "life_stage": "UNKNOWN",
            "life_track": "MAJOR_TURNING_POINTS",
            "event_category": normalized_category,
        }
        try:
            result = _http_json(
                "POST", base_url + "/v1/memories", token=token,
                payload=payload, timeout=timeout,
            )
            entry_id = str((result or {}).get("id") or "")
            if not entry_id:
                raise RuntimeError("记忆库写入响应缺少 id")
            with _LOCK:
                seen = _STATE["seen"]
                seen[cache_key] = entry_id
                while len(seen) > _SEEN_LIMIT:
                    seen.pop(next(iter(seen)))
            _STATE["counters"]["added"] += 1
            return {
                "ok": True, "status": "added", "id": entry_id,
                "partition": (result or {}).get("partition", "GROWTH"),
            }
        except _ApiError as exc:
            if exc.status_code == 403:
                _STATE["counters"]["denied"] += 1
            else:
                _STATE["counters"]["error"] += 1
            return {
                "ok": False,
                "status": "denied" if exc.status_code == 403 else "error",
                "reason": str(exc.detail),
                "http_status": exc.status_code,
            }
        except Exception as exc:
            _STATE["counters"]["error"] += 1
            self._log("模块记忆写入失败：%s" % exc)
            return {"ok": False, "status": "error", "reason": str(exc)}

    def search(self, query: str, *, limit: int = 5, budget_chars: int = 600) -> dict:
        if not self.enabled():
            return {"ok": False, "items": [], "text": "", "reason": "module_memory_disabled"}
        _base, _token, owner_id, _timeout = self._config()
        if not owner_id:
            return {"ok": False, "items": [], "text": "", "reason": "owner_entity_id_missing"}
        try:
            try:
                result = self._request(
                    "POST",
                    "/v1/memory/retrieve",
                    {
                        "query": str(query or "").strip(),
                        "owner_entity_id": owner_id,
                        "scope_type": "PRIVATE",
                        "limit": max(1, min(int(limit), 50)),
                    },
                )
                request_id = (result or {}).get("request_id")
                evidence = (result or {}).get("evidence") or {}
                abstain = evidence.get("abstain") or {}
                items = evidence.get("items") or []
            except _ApiError as exc:
                if exc.status_code != 404:
                    raise
                # Migration-053 production compatibility: old context route still
                # enforces owner entity IDs, domain scopes and visibility scopes.
                legacy = self._request(
                    "POST",
                    "/v1/context/retrieve",
                    {
                        "query": str(query or "").strip(),
                        "domains": _legacy_read_domains(self.module),
                        "entity_ids": [owner_id],
                        "scope_type": "PRIVATE",
                        "limit": max(1, min(int(limit), 50)),
                        "include_proposed": False,
                    },
                )
                request_id = legacy.get("request_id")
                items = legacy.get("items") or []
                for item in items:
                    if isinstance(item, dict):
                        item["lifecycle_state"] = _legacy_lifecycle_state(item)
                quarantined_only = bool(items) and all(
                    isinstance(item, dict) and item.get("lifecycle_state") == "QUARANTINED"
                    for item in items
                )
                abstain = {
                    "abstain": quarantined_only,
                    "reason": "all_evidence_disputed" if quarantined_only else "",
                }
                evidence = {"items": items, "abstain": abstain}
            _STATE["counters"]["read"] += 1
            if abstain.get("abstain"):
                return {
                    "ok": True,
                    "items": [],
                    "text": "",
                    "chars": 0,
                    "count": 0,
                    "abstain": abstain,
                    "request_id": request_id,
                }
            items = evidence.get("items") or []
            rendered = []
            for item in items:
                title = str(item.get("title") or "").strip()
                body = str(item.get("body") or "").strip()
                lifecycle_state = str(item.get("lifecycle_state") or "ACTIVE").upper()
                lifecycle_prefix = {
                    "STALE": "【历史记忆：有效期已过】",
                    "QUARANTINED": "【待核实/存在争议：不得当作确定事实】",
                    "SEALED": "【已封存：不得当作当前事实】",
                }.get(lifecycle_state, "")
                rendered_body = lifecycle_prefix + body
                if title and rendered_body and title != body:
                    rendered.append(title + "：" + rendered_body)
                elif rendered_body or title:
                    rendered.append(rendered_body or title)
            text = "\n".join(rendered)
            if budget_chars > 0:
                text = text[:budget_chars]
            return {
                "ok": True,
                "items": items,
                "text": text,
                "chars": len(text),
                "count": int(evidence.get("count") or len(items)),
                "abstain": evidence.get("abstain"),
                "request_id": request_id,
            }
        except _ApiError as exc:
            if exc.status_code == 403:
                _STATE["counters"]["denied"] += 1
            else:
                _STATE["counters"]["error"] += 1
            return {
                "ok": False, "items": [], "text": "",
                "reason": str(exc.detail), "http_status": exc.status_code,
            }
        except Exception as exc:
            _STATE["counters"]["error"] += 1
            self._log("模块记忆检索失败：%s" % exc)
            return {"ok": False, "items": [], "text": "", "reason": str(exc)}

    def stats(self) -> dict:
        try:
            result = self._request("GET", "/v1/memory/health")
            return {"ok": True, "stats": result, "module": self.module,
                    "counters": dict(_STATE["counters"])}
        except Exception as exc:
            _STATE["counters"]["error"] += 1
            return {"ok": False, "reason": str(exc), "counters": dict(_STATE["counters"])}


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
