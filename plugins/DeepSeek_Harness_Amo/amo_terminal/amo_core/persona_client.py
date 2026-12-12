# -*- coding: utf-8 -*-
"""Amo 人格/情绪状态客户端（插件侧 · V4-1 整合）。

调用数据平台 persona/emotion 路由（src/amo_data/persona_routes.py）：
    GET  /v1/persona/state?subject_id=…
    GET  /v1/emotion/state?subject_id=…
    POST /v1/emotion/apply-experience
    POST /v1/persona/drift

fail-open：未配置（缺 AMO_DATA_API_URL / AMO_DATA_API_TOKEN）、路由不可达、
超时或返回异常时，一律返回中性默认（calm + 自然语气）并只记日志、绝不抛出——
人格状态服务不可用不阻断回复。

供 reply / life_timeline 使用：
    from amo_core.persona_client import get_expression_hint, get_emotion_state, apply_experience

    hint = await get_expression_hint()   # {"tone": ..., "warmth": ..., "pacing": ..., "notes": [...]}
    emo  = await get_emotion_state()     # {"emotion": "calm", "mood": ..., "source_event_ref": ...}
    await apply_experience("memory_events:evt-1", valence=0.6, description="被夸了")

仅用标准库（urllib），不引入新依赖；HTTP 走 asyncio.to_thread，不阻塞事件循环。
"""
from __future__ import annotations

import asyncio
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

try:
    from astrbot.api import logger
except Exception:  # pragma: no cover
    import logging

    logger = logging.getLogger("amo_terminal")

# 与数据平台固定 env 文件位置一致（见 amo_core/knowledge/data_platform.py）。
_AMO_ENV_FILE = "/AstrBot/data/amo_data.env"
DEFAULT_SUBJECT_ID = "沈心沫"

# 中性默认：与 persona_state 模块的初始状态一致（calm / 平稳 / 强度 0.1）。
NEUTRAL_EXPRESSION_HINT: dict[str, Any] = {
    "register": "自然、简洁、QQ私聊式普通话",
    "tone": "自然放松，直接说重点",
    "warmth": "中",
    "pacing": "自然节奏",
    "style": "natural",
    "notes": [],
    "avoid_misread": [],
    "format_forbidden": [],
}
NEUTRAL_EMOTION: dict[str, Any] = {
    "emotion": "calm",
    "intensity": 0.1,
    "mood": "平稳",
    "source_event_ref": "",
    "changed_because": "初始状态，尚无经历事件",
    "behavior_effect": {"warmth": "中", "initiative": "正常", "reply_length": "自然", "teasing": "允许"},
    "duration_minutes": None,
}


def _load_env_file() -> None:
    """从固定 env 文件补 AMO_DATA_*（已在 environ 的不覆盖）。"""
    if os.environ.get("AMO_DATA_API_URL"):
        return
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


class PersonaClient:
    """数据平台人格/情绪路由的 fail-open HTTP 客户端。"""

    def __init__(
        self,
        base_url: str = "",
        token: str = "",
        *,
        timeout: float = 3.0,
        subject_id: str = "",
        logger_obj: Any = None,
    ) -> None:
        self.base_url = str(base_url or "").strip().rstrip("/")
        self.token = str(token or "").strip()
        try:
            parsed = float(timeout or 3.0)
            self.timeout = max(1.0, min(15.0, parsed))
        except (TypeError, ValueError):
            self.timeout = 3.0
        self.subject_id = str(subject_id or os.environ.get("AMO_PERSONA_SUBJECT_ID") or DEFAULT_SUBJECT_ID)
        self.log = logger_obj or logger

    @classmethod
    def from_env(cls, *, timeout: float | None = None, logger_obj: Any = None) -> "PersonaClient":
        _load_env_file()
        try:
            parsed_timeout = float(
                timeout if timeout is not None else os.environ.get("AMO_PERSONA_TIMEOUT", "3")
            )
        except (TypeError, ValueError):
            parsed_timeout = 3.0
        return cls(
            os.environ.get("AMO_DATA_API_URL", ""),
            os.environ.get("AMO_DATA_API_TOKEN", ""),
            timeout=parsed_timeout,
            logger_obj=logger_obj,
        )

    @property
    def enabled(self) -> bool:
        return bool(self.base_url and self.token)

    # -- 同步 HTTP（在 to_thread 中调用；失败抛异常由外层 fail-open 兜住） ----
    def _request(
        self, method: str, path: str, *, params: dict[str, str] | None = None, payload: dict | None = None
    ) -> dict[str, Any]:
        url = self.base_url + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Authorization", f"Bearer {self.token}")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            body = resp.read().decode("utf-8")
        return json.loads(body) if body else {}

    async def _arequest(
        self, method: str, path: str, *, params: dict[str, str] | None = None, payload: dict | None = None
    ) -> dict[str, Any]:
        return await asyncio.to_thread(self._request, method, path, params=params, payload=payload)

    # -- 读取（fail-open） ---------------------------------------------------
    async def get_persona_state(self, subject_id: str = "", relationship: str = "") -> dict[str, Any]:
        sid = subject_id or self.subject_id
        fallback = {"subject_id": sid, "persisted": False, "persona": {}, "emotion": dict(NEUTRAL_EMOTION),
                    "expression_hint": dict(NEUTRAL_EXPRESSION_HINT), "source": "neutral_default"}
        if not self.enabled:
            return fallback
        try:
            params = {"subject_id": sid}
            if relationship:  # intimate|close|public：表达风格按关系层级适配
                params["relationship"] = relationship
            data = await self._arequest("GET", "/v1/persona/state", params=params)
            if isinstance(data, dict) and data:
                merged = dict(data)
                merged.setdefault("emotion", dict(NEUTRAL_EMOTION))
                merged["expression_hint"] = {**NEUTRAL_EXPRESSION_HINT, **(data.get("expression_hint") or {})}
                merged["source"] = "data_platform"
                return merged
        except Exception as exc:  # fail-open：不阻断回复
            self._warn(f"persona/state 不可达，返回中性默认：{exc}")
        return fallback

    async def get_expression_hint(self, subject_id: str = "", relationship: str = "") -> dict[str, Any]:
        state = await self.get_persona_state(subject_id, relationship=relationship)
        hint = dict(NEUTRAL_EXPRESSION_HINT)
        hint.update(state.get("expression_hint") or {})
        hint.setdefault("source", state.get("source", "neutral_default"))
        return hint

    async def get_emotion_state(self, subject_id: str = "") -> dict[str, Any]:
        sid = subject_id or self.subject_id
        fallback = {"subject_id": sid, "persisted": False, "emotion": dict(NEUTRAL_EMOTION),
                    "source": "neutral_default"}
        if not self.enabled:
            return fallback
        try:
            data = await self._arequest("GET", "/v1/emotion/state", params={"subject_id": sid})
            emotion = data.get("emotion") if isinstance(data, dict) else None
            if isinstance(emotion, dict) and emotion.get("emotion"):
                return {
                    "subject_id": sid,
                    "persisted": bool(data.get("persisted")),
                    "emotion": {**NEUTRAL_EMOTION, **emotion},
                    "physical": data.get("physical") or {},
                    "expression_style": data.get("expression_style") or {},
                    "recent_transitions": data.get("recent_transitions") or [],
                    "source": "data_platform",
                }
        except Exception as exc:  # fail-open
            self._warn(f"emotion/state 不可达，返回中性默认：{exc}")
        return fallback

    # -- 写入（fail-open：失败不阻断，返回 applied=False） --------------------
    async def apply_experience(
        self,
        event_ref: str,
        *,
        subject_id: str = "",
        description: str = "",
        valence: float = 0.0,
        arousal: float = 0.0,
        emotion_hint: str | None = None,
        kind: str = "experience",
        magnitude: float | None = None,
        trait_key: str | None = None,
        drift: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        sid = subject_id or self.subject_id
        payload = {
            "subject_id": sid,
            "event_ref": event_ref,
            "description": description,
            "valence": valence,
            "arousal": arousal,
            "emotion_hint": emotion_hint,
            "kind": kind,
            "magnitude": magnitude,
        }
        if trait_key:  # 经历同时驱动人格 trait 渐进漂移（GROWTH 演化）
            payload["trait_key"] = trait_key
            payload["drift"] = drift or {}
        if not self.enabled:
            return {"applied": False, "subject_id": sid, "event_ref": event_ref, "source": "neutral_default"}
        try:
            data = await self._arequest("POST", "/v1/emotion/apply-experience", payload=payload)
            if isinstance(data, dict) and data.get("applied"):
                return {**data, "source": "data_platform"}
            self._warn(f"apply-experience 返回异常：{data}")
        except Exception as exc:
            self._warn(f"apply-experience 失败（不阻断）：{exc}")
        return {"applied": False, "subject_id": sid, "event_ref": event_ref, "source": "neutral_default"}

    async def drift_persona(
        self,
        trait_key: str,
        new_value: dict[str, Any],
        *,
        trigger_event_ref: str,
        subject_id: str = "",
        reason: str = "",
    ) -> dict[str, Any]:
        sid = subject_id or self.subject_id
        payload = {
            "subject_id": sid,
            "trait_key": trait_key,
            "new_value": new_value,
            "trigger_event_ref": trigger_event_ref,
            "reason": reason,
        }
        if not self.enabled:
            return {"applied": False, "subject_id": sid, "trait_key": trait_key, "source": "neutral_default"}
        try:
            data = await self._arequest("POST", "/v1/persona/drift", payload=payload)
            if isinstance(data, dict) and data.get("applied"):
                return {**data, "source": "data_platform"}
            self._warn(f"persona/drift 返回异常：{data}")
        except Exception as exc:
            self._warn(f"persona/drift 失败（不阻断）：{exc}")
        return {"applied": False, "subject_id": sid, "trait_key": trait_key, "source": "neutral_default"}

    def _warn(self, message: str) -> None:
        try:
            self.log.warning(f"[amo-persona] {message}")
        except Exception:
            pass


# -- 模块级单例与便捷函数（reply / life_timeline 直接用） ---------------------
_client: PersonaClient | None = None


def get_client() -> PersonaClient:
    global _client
    if _client is None:
        _client = PersonaClient.from_env()
    return _client


async def get_expression_hint(subject_id: str = "", relationship: str = "") -> dict[str, Any]:
    return await get_client().get_expression_hint(subject_id, relationship=relationship)


async def get_emotion_state(subject_id: str = "") -> dict[str, Any]:
    return await get_client().get_emotion_state(subject_id)


async def apply_experience(event_ref: str, **kwargs: Any) -> dict[str, Any]:
    return await get_client().apply_experience(event_ref, **kwargs)


async def drift_persona(trait_key: str, new_value: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    return await get_client().drift_persona(trait_key, new_value, **kwargs)