# -*- coding: utf-8 -*-
"""Amo Cognitive Data Platform gateway.

The local AKC remains the fast local cache/fallback. This gateway is the explicit,
async boundary to the shared PostgreSQL data platform; it never opens a database
connection and never enables itself without all three environment settings.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import sys
from datetime import datetime
from typing import Any
from uuid import UUID


# Fixed locations inside the AstrBot container (host /data/astrbot is mounted here).
_AMO_SDK_PATH = "/AstrBot/data/amo_sdk"
_AMO_ENV_FILE = os.environ.get("AMO_DATA_ENV_FILE", "/AstrBot/data/amo_data.env")


def _load_env_file() -> None:
    """Load AMO_DATA_* from the fixed env file when not already set in environ.

    Only whitelisted AMO_DATA_* keys are copied; the file is chmod 600. This lets
    secrets be injected without rebuilding the bot container.
    """
    try:
        with open(_AMO_ENV_FILE, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, val = line.partition("=")
                key = key.strip()
                if key.startswith("AMO_DATA_") and key not in os.environ:
                    os.environ[key] = val.strip()
    except OSError:
        pass


_ALLOWED_PRECISION = {"YEAR", "TERM", "MONTH", "DAY", "DATETIME", "RANGE", "UNKNOWN"}
_ALLOWED_CLARITY = {"VAGUE", "PARTIAL", "CLEAR", "PRECISE", "UNKNOWN"}
_ALLOWED_VERIFICATION = {"PROPOSED", "UNCONFIRMED", "OBSERVED", "INFERRED"}
_ALLOWED_VISIBILITY = {"PRIVATE", "RELATIONSHIP", "GROUP", "PUBLIC"}
_ALLOWED_LIFE_STAGE = {"PRE_PRIMARY", "PRIMARY", "MIDDLE", "HIGH", "UNIVERSITY", "EARLY_ADULT", "POST_25", "UNKNOWN"}
_ALLOWED_LIFE_TRACK = {"FAMILY_HOME", "EDUCATION", "FRIENDS_SOCIAL", "INTERESTS_SKILLS", "WORK_INDEPENDENCE", "RELATIONSHIPS", "DAILY_LIFE", "HEALTH_DEVELOPMENT", "MAJOR_TURNING_POINTS"}
_ALLOWED_EVENT_CATEGORY = {"IDENTITY", "EDUCATION_TRANSITION", "ACADEMIC_EXPERIENCE", "FRIENDSHIP", "FAMILY", "INTEREST", "SKILL", "WORK", "RELATIONSHIP", "HEALTH", "MILESTONE", "DAILY_LIFE", "OTHER"}


class AmoDataGateway:
    def __init__(
        self,
        base_url: str = "",
        token: str = "",
        owner_entity_id: str = "",
        *,
        timeout: float = 8.0,
        client_factory=None,
        logger=None,
    ):
        self.base_url = str(base_url or "").strip().rstrip("/")
        self.token = str(token or "").strip()
        try:
            parsed_timeout = float(timeout or 8.0)
            if not math.isfinite(parsed_timeout):
                parsed_timeout = 8.0
        except (TypeError, ValueError):
            parsed_timeout = 8.0
        self.timeout = max(1.0, min(60.0, parsed_timeout))
        self.client_factory = client_factory
        self.logger = logger
        try:
            self.owner_entity_id = str(UUID(str(owner_entity_id)))
            self.config_error = ""
        except (TypeError, ValueError, AttributeError):
            self.owner_entity_id = ""
            self.config_error = "AMO_DATA_OWNER_ENTITY_ID must be a UUID"

    @classmethod
    def from_env(cls, *, logger=None, client_factory=None, timeout=None):
        _load_env_file()
        try:
            timeout = float(
                timeout if timeout is not None
                else os.environ.get("AMO_DATA_API_TIMEOUT", os.environ.get("AMO_DATA_TIMEOUT", "8"))
            )
        except (TypeError, ValueError):
            timeout = 8.0
        return cls(
            os.environ.get("AMO_DATA_API_URL", ""),
            os.environ.get("AMO_DATA_API_TOKEN_TERMINAL")
            or os.environ.get("AMO_DATA_API_TOKEN", ""),
            os.environ.get("AMO_DATA_OWNER_ENTITY_ID_TERMINAL")
            or os.environ.get("AMO_DATA_OWNER_ENTITY_ID", ""),
            timeout=timeout,
            client_factory=client_factory,
            logger=logger,
        )

    @property
    def enabled(self) -> bool:
        return bool(self.base_url and self.token and self.owner_entity_id)

    def _client(self):
        if self.client_factory is not None:
            return self.client_factory(self.base_url, self.token, timeout=self.timeout)
        try:
            if os.path.isdir(_AMO_SDK_PATH) and _AMO_SDK_PATH not in sys.path:
                sys.path.insert(0, _AMO_SDK_PATH)
            from amo_data_client import AmoDataClient
        except ImportError as exc:
            raise RuntimeError(
                "Amo data SDK is not installed; run pip install --target /AstrBot/data/amo_sdk -r requirements-amo-data.txt from the Terminal plugin directory"
            ) from exc
        return AmoDataClient(self.base_url, self.token, timeout=self.timeout)

    @staticmethod
    def _aware_datetime(value):
        if isinstance(value, str):
            try:
                value = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                return None
        if not isinstance(value, datetime):
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            return None
        return value.isoformat()

    @staticmethod
    def _resolve_group_entity_id(value: str) -> str:
        raw = str(value or "").strip()
        try:
            return str(UUID(raw))
        except (TypeError, ValueError, AttributeError):
            pass
        mapping_raw = str(os.environ.get("AMO_DATA_GROUP_ENTITY_MAP") or "").strip()
        if mapping_raw:
            try:
                mapping = json.loads(mapping_raw)
            except (TypeError, ValueError):
                mapping = {}
            if isinstance(mapping, dict):
                mapped = mapping.get(raw)
                try:
                    return str(UUID(str(mapped)))
                except (TypeError, ValueError, AttributeError):
                    pass
        raise ValueError(
            "group memory requires a registered group entity UUID; "
            "map the chat group ID in AMO_DATA_GROUP_ENTITY_MAP"
        )

    @staticmethod
    def _metadata(row):
        value = row.get("metadata") if isinstance(row, dict) else None
        if isinstance(value, dict):
            return value
        if isinstance(value, str) and value.strip():
            try:
                parsed = json.loads(value)
                return parsed if isinstance(parsed, dict) else {}
            except (TypeError, ValueError):
                return {}
        return {}

    def memory_payload(self, entry: dict, *, scope_type: str = "",
                       source_ref: str = "", scope_entity_id: str = "") -> dict[str, Any]:
        """Map a local AKC row to the platform's append-only MemoryCreateRequest."""
        row = dict(entry or {})
        content = str(row.get("content") or "").strip()
        if not content:
            raise ValueError("memory content is empty")
        if len(content) > 30000:
            raise ValueError("memory content exceeds data-platform limit (30000 chars)")
        if not self.owner_entity_id:
            raise RuntimeError(self.config_error or "owner entity is not configured")

        meta = self._metadata(row)
        category = str(row.get("category") or "general").strip().lower()[:60] or "general"
        domain = str(meta.get("domain") or category).strip().lower()[:60] or "general"
        memory_type = str(meta.get("memory_type") or category).strip()[:60] or "general"
        status = str(row.get("status") or "").lower()
        level = str(row.get("verification_level") or "").upper()
        if status in ("candidate", "unverified", "proposed") or level == "PROPOSED":
            verification = "PROPOSED"
        elif level in _ALLOWED_VERIFICATION:
            verification = level
        elif level in ("VERIFIED", "MULTI_SOURCE", "MULTIPLE_SOURCES"):
            verification = "OBSERVED"
        elif "INFER" in level:
            verification = "INFERRED"
        else:
            verification = "UNCONFIRMED"

        effective_scope = str(scope_type or row.get("scope_type") or "private").lower()
        if effective_scope not in {"private", "group"}:
            raise ValueError("unsupported memory scope: %s" % effective_scope)
        participants = [self.owner_entity_id]
        if effective_scope == "group":
            group_entity_id = self._resolve_group_entity_id(scope_entity_id)
            if group_entity_id == self.owner_entity_id:
                raise ValueError("group entity must differ from owner entity")
            participants.append(group_entity_id)
        if effective_scope == "group":
            visibility = "GROUP"
        else:
            relationship_uid = str(os.environ.get("AMO_DATA_RELATIONSHIP_UID") or "").strip()
            if not relationship_uid or str(scope_entity_id or "") != relationship_uid:
                raise ValueError(
                    "private shared memory writes require the configured relationship UID"
                )
            requested_visibility = str(meta.get("visibility") or "RELATIONSHIP").upper()
            visibility = requested_visibility if requested_visibility in {"PRIVATE", "RELATIONSHIP", "PUBLIC"} else "RELATIONSHIP"
        life_stage = str(meta.get("life_stage") or "UNKNOWN").upper()
        if life_stage not in _ALLOWED_LIFE_STAGE:
            life_stage = "UNKNOWN"
        stage_precision = {
            "PRE_PRIMARY": "YEAR",
            "PRIMARY": "TERM",
            "MIDDLE": "TERM",
            "HIGH": "TERM",
            "UNIVERSITY": "MONTH",
            "POST_25": "DAY",
        }.get(life_stage)
        event_start = self._aware_datetime(meta.get("event_start"))
        event_end = self._aware_datetime(meta.get("event_end"))
        precision = str(meta.get("event_precision") or "").upper()
        if precision not in _ALLOWED_PRECISION:
            precision = "RANGE" if event_start and event_end else (
                "DATETIME" if event_start else "UNKNOWN"
            )
        if event_start and precision == "UNKNOWN":
            precision = "RANGE" if event_end else (stage_precision or "DATETIME")
        if stage_precision and event_start:
            precision = stage_precision
        if not event_start:
            event_end = None
            if precision in {"DAY", "DATETIME", "RANGE"} or (stage_precision and precision != stage_precision):
                precision = "UNKNOWN"
        elif event_end and datetime.fromisoformat(event_end) < datetime.fromisoformat(event_start):
            event_start, event_end, precision = None, None, "UNKNOWN"

        try:
            importance = max(0, min(100, int(meta.get("importance", 50))))
        except (TypeError, ValueError):
            importance = 50
        try:
            confidence = float(row.get("confidence", 0.5))
            if not math.isfinite(confidence):
                confidence = 0.5
            confidence = max(0.0, min(1.0, confidence))
        except (TypeError, ValueError):
            confidence = 0.5
        clarity = str(meta.get("clarity") or "UNKNOWN").upper()
        if clarity not in _ALLOWED_CLARITY:
            clarity = "UNKNOWN"
        life_track = str(meta.get("life_track") or "MAJOR_TURNING_POINTS").upper()
        if life_track not in _ALLOWED_LIFE_TRACK:
            life_track = "MAJOR_TURNING_POINTS"
        event_category = str(meta.get("event_category") or "OTHER").upper()
        if event_category not in _ALLOWED_EVENT_CATEGORY:
            event_category = "OTHER"
        def _age_month(key):
            try:
                value = meta.get(key)
                return None if value is None else max(0, min(1200, int(value)))
            except (TypeError, ValueError):
                return None
        age_start_month = _age_month("age_start_month")
        age_end_month = _age_month("age_end_month")
        if age_start_month is not None and age_end_month is not None and age_end_month < age_start_month:
            age_start_month, age_end_month = None, None
        emotional_context = meta.get("emotional_context")
        if not isinstance(emotional_context, dict):
            emotional_context = {}

        entry_id = str(row.get("id") or "").strip()
        stable_ref = str(source_ref or row.get("source_id") or (
            "terminal:knowledge:" + entry_id if entry_id else ""
        ))[:500] or None
        stable_id = entry_id or stable_ref or hashlib.sha256(content.encode("utf-8")).hexdigest()
        idempotency_key = "terminal:knowledge:" + hashlib.sha256(
            stable_id.encode("utf-8")
        ).hexdigest()

        return {
            "owner_entity_id": self.owner_entity_id,
            "memory_type": memory_type,
            "domain": domain,
            "title": str(row.get("title") or row.get("topic") or "")[:300],
            "summary": str(row.get("summary") or "")[:2000],
            "content": content,
            "event_precision": precision,
            "event_start": event_start,
            "event_end": event_end,
            "clarity": clarity,
            "importance": importance,
            "emotional_context": emotional_context,
            "participants": participants,
            "visibility": visibility,
            "verification": verification,
            "confidence": confidence,
            "source_ref": stable_ref,
            "idempotency_key": idempotency_key,
            "life_stage": life_stage,
            "life_track": life_track,
            "event_category": event_category,
            "age_start_month": age_start_month,
            "age_end_month": age_end_month,
        }

    async def health(self) -> dict[str, Any]:
        if not self.enabled:
            return {"ok": False, "reason": self.config_error or "gateway_not_configured"}
        async with self._client() as client:
            result = await client.health()
        return {"ok": True, "data": result}

    async def retrieve_context(self, query: str, *, domains=None, entity_ids=None,
                               scope_type: str = "private", scope_entity_id: str = "",
                               visibility=None, limit: int = 12,
                               include_proposed: bool = False,
                               time_from=None, time_to=None) -> dict[str, Any]:
        if not self.enabled:
            return {"items": [], "count": 0, "retrieval_mode": "disabled"}
        query = str(query or "").strip()[:4000]
        if not query:
            return {"items": [], "count": 0, "retrieval_mode": "empty_query"}
        scope = str(scope_type or "private").lower()
        if scope not in {"private", "group"}:
            raise ValueError("unsupported retrieval scope: %s" % scope)
        ids = []
        extra_ids = entity_ids if isinstance(entity_ids, (list, tuple, set)) else []
        if scope == "group":
            anchor_id = self._resolve_group_entity_id(scope_entity_id)
            anchors = [anchor_id, *extra_ids]
            default_visibility = ["GROUP", "PUBLIC"]
        else:
            anchors = [self.owner_entity_id, *extra_ids]
            default_visibility = ["PUBLIC"]
        for value in anchors:
            try:
                normalized = str(UUID(str(value)))
            except (TypeError, ValueError, AttributeError):
                continue
            if normalized not in ids:
                ids.append(normalized)
        requested_visibility = (
            [str(item).upper() for item in visibility]
            if isinstance(visibility, (list, tuple, set)) else default_visibility
        )
        if not requested_visibility or any(item not in _ALLOWED_VISIBILITY for item in requested_visibility):
            raise ValueError("invalid retrieval visibility filter")
        if scope == "group" and any(item not in {"GROUP", "PUBLIC"} for item in requested_visibility):
            raise ValueError("group retrieval cannot include private or relationship memories")
        if scope == "private" and "GROUP" in requested_visibility:
            raise ValueError("group visibility requires an explicit group retrieval scope")
        if scope == "private" and any(
            item in {"PRIVATE", "RELATIONSHIP"} for item in requested_visibility
        ):
            relationship_uid = str(os.environ.get("AMO_DATA_RELATIONSHIP_UID") or "").strip()
            if not relationship_uid or str(scope_entity_id or "") != relationship_uid:
                raise ValueError("private visibility requires the configured relationship UID")
        payload = {
            "query": query,
            "domains": [str(x)[:60] for x in (domains if isinstance(domains, (list, tuple, set)) else []) if str(x).strip()][:30],
            "entity_ids": ids[:50],
            "scope_type": "GROUP" if scope == "group" else "PRIVATE",
            "visibility": list(dict.fromkeys(requested_visibility)),
            "limit": max(1, min(50, int(limit))),
            "include_proposed": bool(include_proposed),
        }
        if scope == "group":
            payload["scope_entity_id"] = anchor_id
        start = self._aware_datetime(time_from)
        end = self._aware_datetime(time_to)
        if start:
            payload["time_from"] = start
        if end:
            payload["time_to"] = end
        async with self._client() as client:
            return await client.retrieve_context(**payload)

    async def create_memory(self, entry: dict, *, scope_type: str = "",
                            source_ref: str = "", scope_entity_id: str = "") -> dict[str, Any]:
        if not self.enabled:
            raise RuntimeError(self.config_error or "Amo data gateway is not configured")
        payload = self.memory_payload(
            entry, scope_type=scope_type, source_ref=source_ref,
            scope_entity_id=scope_entity_id,
        )
        async with self._client() as client:
            return await client.create_memory(**payload)

    async def create_timeline_event(self, record: dict) -> dict[str, Any]:
        """回写一条 timeline_events（POST /v1/timeline）。

        2026-12-06（Agent 10）：因果时间线用。record 由
        ``life_timeline.to_platform_records`` 生成（event_id 幂等、
        occurred_at ISO8601、event_category=DAILY_LIFE、metadata 带
        why/what/gain/cause/prev_id/source）。平台侧 schema 有变时
        只改 to_platform_records，这里保持透传。
        """
        if not self.enabled:
            raise RuntimeError(self.config_error or "Amo data gateway is not configured")
        payload = dict(record or {})
        if not payload.get("event_id"):
            raise ValueError("timeline event requires event_id (idempotency key)")
        async with self._client() as client:
            return await client.create_timeline_event(**payload)


__all__ = ["AmoDataGateway"]
