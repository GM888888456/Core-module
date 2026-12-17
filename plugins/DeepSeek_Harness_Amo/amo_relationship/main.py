# -*- coding: utf-8 -*-
"""Amo Relationship：只负责人物身份、社会关系、互动历史与社会事件。"""
from __future__ import annotations

import json
import os

from astrbot.api import logger
from astrbot.api.star import Context, Star

try:
    from astrbot.api.web import request as web_request
except Exception:  # pragma: no cover
    web_request = None

try:
    from .relationship_store import RelationshipStore
except Exception:  # pragma: no cover
    from relationship_store import RelationshipStore  # type: ignore

PLUGIN_NAME = "DeepSeek_Harness_Amo_Relationship"
PLUGIN_VERSION = "1.2.1"
try:
    import yaml
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "metadata.yaml"),
              encoding="utf-8") as fh:
        PLUGIN_VERSION = str((yaml.safe_load(fh) or {}).get("version") or PLUGIN_VERSION)
except Exception:
    pass


class AmoRelationshipPlugin(Star):
    """社会关系域插件；不再承载图片生成、自拍档案或语音运行时。"""

    def __init__(self, context: Context, config: dict = None):
        super().__init__(context)
        self.config = config or {}
        self.plugin_dir = os.path.dirname(os.path.abspath(__file__))

        try:
            from .config_guard import heal as cfg_heal, fallback_data_dir
        except Exception:
            try:
                from config_guard import heal as cfg_heal, fallback_data_dir  # type: ignore
            except Exception:
                cfg_heal = fallback_data_dir = None

        if cfg_heal is not None:
            try:
                result = cfg_heal(
                    self.config,
                    plugin_name=PLUGIN_NAME,
                    plugin_dir=self.plugin_dir,
                    data_dir=fallback_data_dir(self.plugin_dir, PLUGIN_NAME),
                    logger=logger,
                )
                if result.get("restored"):
                    logger.info("[relationship] 已恢复配置项：%s", ", ".join(result["restored"]))
            except Exception as exc:
                logger.debug("[relationship] 配置自愈失败：%s", exc)

        try:
            from astrbot.core.utils.astrbot_path import get_astrbot_data_path
            data_dir = os.path.join(
                str(get_astrbot_data_path()), "plugin_data", PLUGIN_NAME
            )
        except Exception:
            data_dir = fallback_data_dir(self.plugin_dir, PLUGIN_NAME) if fallback_data_dir else os.path.join(
                self.plugin_dir, "data"
            )
        self.relationship_store = RelationshipStore(data_dir)
        self._register_web_apis()

    # ---------- Module-database 长期记忆接口 ----------

    def _knowledge_memory_link(self):
        """获取本模块独立命名空间的记忆客户端；连接失败不影响业务模块启动。"""
        link = getattr(self, "_amo_knowledge_memory_link", None)
        if link is not None:
            return link
        try:
            from .knowledge_link import get_link
        except Exception:
            try:
                from knowledge_link import get_link
            except Exception as exc:
                logger.warning("[amo_relationship] 记忆客户端不可用: %s", exc)
                return None
        try:
            link = get_link(self, module="relationship", logger=logger)
            self._amo_knowledge_memory_link = link
            return link
        except Exception as exc:
            logger.warning("[amo_relationship] 记忆客户端初始化失败: %s", exc)
            return None

    def memory_search(self, query: str, limit: int = 5, budget_chars: int = 1200) -> dict:
        """从 Module-database 读取本模块可见的长期记忆。"""
        link = self._knowledge_memory_link()
        if link is None:
            return {"ok": False, "items": [], "text": "", "reason": "memory_client_unavailable"}
        return link.search(query, limit=limit, budget_chars=budget_chars)

    def memory_remember(self, content: str, kind: str = "MODULE_RESULT",
                        origin_id: str = "", metadata: dict | None = None) -> dict:
        """将本模块产生的可长期复用信息写入 module.relationship 域。"""
        link = self._knowledge_memory_link()
        if link is None:
            return {"ok": False, "reason": "memory_client_unavailable"}
        return link.remember(
            content, kind=kind, origin_id=origin_id, metadata=metadata or {},
        )

    def memory_status(self) -> dict:
        """返回真实远端状态；不会把本地缓存误报成数据库已连接。"""
        link = self._knowledge_memory_link()
        if link is None:
            return {"ok": False, "available": False, "reason": "memory_client_unavailable"}
        return {
            "ok": True,
            "available": bool(link.available()),
            "module": "relationship",
            "configuration": link.configuration_status(),
            "stats": link.stats(),
        }

    async def _read_body(self) -> dict:
        if web_request is None:
            return {}
        try:
            payload = await web_request.json(default={}) or {}
        except Exception:
            payload = {}
        return payload if isinstance(payload, dict) else {}

    async def api_relationship_snapshot(self):
        store = self.relationship_store
        return {"code": 0, "data": store.snapshot()}

    async def api_relationship_people(self):
        query = str((await self._read_body()).get("q") or "")
        return {"code": 0, "data": {"items": self.relationship_store.find_people(query, 100)}}

    async def api_relationship_person_save(self):
        body = await self._read_body()
        try:
            item = self.relationship_store.upsert_person(
                body.get("display_name") or body.get("name"),
                person_id=body.get("person_id") or None,
                aliases=body.get("aliases") or [],
                entity_type=body.get("entity_type") or "person",
                attributes=body.get("attributes") or {},
            )
            return {"code": 0, "data": item}
        except Exception as exc:
            return {"code": 1, "msg": str(exc)}

    async def api_relationship_edges(self):
        body = await self._read_body()
        return {"code": 0, "data": {"items": self.relationship_store.list_relationships(
            body.get("person_id") or None,
            include_inactive=bool(body.get("include_inactive")),
        )}}

    async def api_relationship_edge_save(self):
        body = await self._read_body()
        try:
            rows = self.relationship_store.set_relationship(
                body.get("subject_id"), body.get("object_id"), body.get("relation_type"),
                familiarity=body.get("familiarity"), trust=body.get("trust"),
                confidence=body.get("confidence", 1.0), source=body.get("source", "manual"),
                note=body.get("note", ""), status=body.get("status", "active"),
            )
            return {"code": 0, "data": {"items": rows}}
        except Exception as exc:
            return {"code": 1, "msg": str(exc)}

    async def api_relationship_interactions(self):
        """带 person_id 就只看这个人；不带就是最近的全部互动（面板默认视图）。"""
        body = await self._read_body()
        person_id = str(body.get("person_id") or "").strip()
        return {"code": 0, "data": {"items": self.relationship_store.list_interactions(
            person_id or None, body.get("limit", 50)
        )}}

    async def api_relationship_circle(self):
        body = await self._read_body()
        return {"code": 0, "data": {"items": self.relationship_store.social_circle(
            body.get("limit", 60)
        )}}

    async def api_relationship_interaction_record(self):
        body = await self._read_body()
        try:
            item = self.relationship_store.record_interaction(
                body.get("person_id"), body.get("summary", ""),
                channel=body.get("channel", ""), kind=body.get("kind", "conversation"),
                occurred_at=body.get("occurred_at"), sentiment=body.get("sentiment"),
                source_event_id=body.get("source_event_id"),
                metadata=body.get("metadata") or {},
            )
            return {"code": 0, "data": item}
        except Exception as exc:
            return {"code": 1, "msg": str(exc)}

    async def api_relationship_events(self):
        return {"code": 0, "data": {"items": self.relationship_store.list_social_events(200)}}

    async def api_relationship_event_save(self):
        body = await self._read_body()
        try:
            item = self.relationship_store.record_social_event(
                body.get("title"), event_type=body.get("event_type", "social"),
                starts_at=body.get("starts_at"), ends_at=body.get("ends_at"),
                location=body.get("location", ""),
                participant_ids=body.get("participant_ids") or [],
                status=body.get("status", "planned"),
                metadata=body.get("metadata") or {},
                event_id=body.get("event_id") or None,
            )
            return {"code": 0, "data": item}
        except Exception as exc:
            return {"code": 1, "msg": str(exc)}

    async def api_relationship_import_legacy(self):
        body = await self._read_body()
        try:
            result = self.relationship_store.import_legacy(
                body.get("profiles"), body.get("relations")
            )
            return {"code": 0, "data": result}
        except Exception as exc:
            return {"code": 1, "msg": str(exc)}

    def _web_guard(self, handler):
        """写接口前置检查：拒绝跨站来源（不是鉴权，AstrBot 有登录态，这里挡 CSRF）。"""
        async def wrapper(*args, **kwargs):
            site = ""
            try:
                headers = getattr(web_request, "headers", None) if web_request is not None else None
                if headers is not None:
                    site = str(headers.get("sec-fetch-site") or "").strip().lower()
            except Exception:
                site = ""
            if site == "cross-site":
                logger.warning("[relationship] 拒绝跨站写操作")
                return {"code": 403, "message": "拒绝跨站请求"}
            return await handler(*args, **kwargs)
        return wrapper

    async def api_memory_status(self):
        return self.memory_status()

    async def api_memory_search(self):
        body = await self._read_body()
        query = str(body.get("query") or body.get("q") or "").strip()
        if not query:
            return {"ok": False, "items": [], "text": "", "reason": "query_required"}
        return await asyncio.to_thread(
            self.memory_search, query,
            int(body.get("limit") or 5),
            int(body.get("budget_chars") or 1200),
        )

    async def api_memory_remember(self):
        body = await self._read_body()
        content = str(body.get("content") or body.get("text") or "").strip()
        if not content:
            return {"ok": False, "reason": "content_required"}
        metadata = body.get("metadata") if isinstance(body.get("metadata"), dict) else {}
        return await asyncio.to_thread(
            self.memory_remember, content,
            str(body.get("kind") or "MODULE_RESULT"),
            str(body.get("origin_id") or ""),
            metadata,
        )

    def _register_web_apis(self):
        routes = [
            ("/relationship/snapshot", self.api_relationship_snapshot, ["GET"]),
            ("/relationship/people", self.api_relationship_people, ["GET", "POST"]),
            ("/relationship/person/save", self.api_relationship_person_save, ["POST"]),
            ("/relationship/edges", self.api_relationship_edges, ["GET", "POST"]),
            ("/relationship/edge/save", self.api_relationship_edge_save, ["POST"]),
            ("/relationship/interactions", self.api_relationship_interactions, ["GET", "POST"]),
            ("/relationship/circle", self.api_relationship_circle, ["GET", "POST"]),
            ("/relationship/interaction/record", self.api_relationship_interaction_record, ["POST"]),
            ("/relationship/events", self.api_relationship_events, ["GET"]),
            ("/relationship/event/save", self.api_relationship_event_save, ["POST"]),
            ("/relationship/import-legacy", self.api_relationship_import_legacy, ["POST"]),
            ("/memory/status", self.api_memory_status, ["GET"]),
            ("/memory/search", self.api_memory_search, ["POST"]),
            ("/memory/remember", self.api_memory_remember, ["POST"]),
        ]
        for path, handler, methods in routes:
            if methods == ["POST"]:
                handler = self._web_guard(handler)
            try:
                self.context.register_web_api("/" + PLUGIN_NAME + path, handler, methods, path)
            except TypeError:
                try:
                    self.context.register_web_api("/" + PLUGIN_NAME + path, methods, path, handler)
                except Exception as exc:
                    logger.warning("[relationship] API %s 注册失败：%s", path, exc)
            except Exception as exc:
                logger.warning("[relationship] API %s 注册失败：%s", path, exc)
