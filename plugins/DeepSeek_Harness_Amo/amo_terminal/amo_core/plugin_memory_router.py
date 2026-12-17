# -*- coding: utf-8 -*-
"""Terminal -> independent business-plugin memory bridge.

AstrBot's supported in-process lookup is Context.get_registered_star(name),
which returns StarMetadata; the live plugin instance is metadata.star_cls.
Keep module names aligned with each plugin's metadata.yaml.
"""
from __future__ import annotations

import asyncio
import inspect
import logging
from typing import Any

logger = logging.getLogger("amo.plugin_memory_router")

PLUGIN_NAMES = {
    "finance": "DeepSeek_Harness_Amo_Finance",
    "medical": "DeepSeek_Harness_Amo_Medical",
    "market": "DeepSeek_Harness_Amo_Market",
    "relationship": "DeepSeek_Harness_Amo_Relationship",
}


class PluginMemoryRouter:
    """Resolve independent AstrBot plugins and invoke their memory contracts."""

    def __init__(self, context: Any, log: logging.Logger | None = None):
        self.context = context
        self.log = log or logger

    def _instance(self, domain: str):
        key = str(domain or "").strip().lower()
        plugin_name = PLUGIN_NAMES.get(key)
        if not plugin_name:
            return None, "unsupported_domain"
        getter = getattr(self.context, "get_registered_star", None)
        if not callable(getter):
            return None, "plugin_registry_unavailable"
        try:
            metadata = getter(plugin_name)
        except Exception as exc:
            self.log.warning("读取业务插件注册信息失败 (%s): %s", key, exc)
            return None, "plugin_lookup_failed"
        instance = getattr(metadata, "star_cls", None) if metadata else None
        if instance is None:
            return None, "plugin_not_loaded"
        return instance, ""

    async def _invoke(self, domain: str, method_name: str, *args, **kwargs) -> dict:
        instance, reason = self._instance(domain)
        if instance is None:
            return {"ok": False, "reason": reason, "domain": domain}
        method = getattr(instance, method_name, None)
        if not callable(method):
            return {"ok": False, "reason": "memory_method_unavailable", "domain": domain}
        try:
            # Existing module clients are synchronous HTTP clients. Run them off
            # the event loop; still support async implementations for future modules.
            if inspect.iscoroutinefunction(method):
                result = await method(*args, **kwargs)
            else:
                result = await asyncio.to_thread(method, *args, **kwargs)
                if inspect.isawaitable(result):
                    result = await result
            if isinstance(result, dict):
                return {**result, "domain": domain}
            return {"ok": False, "reason": "invalid_module_response", "domain": domain}
        except Exception as exc:
            self.log.warning("业务记忆调用失败 (%s.%s): %s", domain, method_name, exc)
            return {"ok": False, "reason": "module_call_failed", "domain": domain}

    async def search(self, domain: str, query: str, limit: int = 5,
                     budget_chars: int = 1200) -> dict:
        query = str(query or "").strip()
        if not query:
            return {"ok": False, "reason": "empty_query", "domain": domain}
        return await self._invoke(
            domain, "memory_search", query, limit=limit, budget_chars=budget_chars
        )

    async def remember(self, domain: str, content: str, kind: str = "MODULE_RESULT",
                       origin_id: str = "", metadata: dict | None = None) -> dict:
        content = str(content or "").strip()
        if not content:
            return {"ok": False, "reason": "empty_content", "domain": domain}
        return await self._invoke(
            domain, "memory_remember", content, kind=kind,
            origin_id=origin_id, metadata=metadata or {},
        )
