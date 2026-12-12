# -*- coding: utf-8 -*-
"""Amo 终端 · 情景记忆客户端（合并版：Agent4 事件管线 + V4-3 情景经历路由）

本模块有两套并存接口，共享 amo_data.env 配置与 fail-open 契约：

【A】轮次级情景记忆（Agent4 · 主动记忆 §2.1 事件驱动）
    把每轮对话记为情景记忆（why/过程/感受），投递到数据平台
    ``POST /v1/memory/events``（Loop 2.1 的幂等事件入口；dedup_key 防重）。
    入口：``record_episode(user_message=..., bot_reply=...)``、
    ``build_episode_payload(...)``、``is_enabled()``。

【B】V4-3 情景经历路由（记经历而非只记事实，用户 v4.0 §6/§7）
    记录一段**经历全过程**（为什么/出发前状态/选了哪家/花多久/做了什么/
    实际感受/是否值得再去/对未来选择的影响 + 9 过程阶段 + epistemic_status +
    证据指针）到 ``POST /v1/episodic/record``，并可
    ``GET /v1/episodic/retrieve`` 召回。入口：``EpisodicClient``
    （``.record(...)`` / ``.retrieve(...)``）与模块级
    ``record_experience(...)`` / ``retrieve_episodes(...)``。

fail-open 契约（调用方不得依赖本模块成功）：
- 未配置 / 不可达 / 超时 / 任何异常 → 静默跳过（A 返回 ``{"ok": False,
  "reason": ...}``；B 返回 None / ``[]``），永不抛异常、永不阻断回复链路。

配置复用 ``amo_data.env``（AMO_DATA_API_URL / AMO_DATA_API_TOKEN /
AMO_DATA_OWNER_ENTITY_ID），与 knowledge/data_platform.py 的网关同一来源；
另支持 ``AMO_EPISODIC_RECORD_ENABLED=0`` 显式关闭（A）与
``AMO_DATA_TIMEOUT`` 超时（B）。
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from typing import Any

try:
    from astrbot.api import logger
except Exception:  # pragma: no cover
    import logging

    logger = logging.getLogger("amo_terminal")

_ENV_FILE_CANDIDATES = (
    "/AstrBot/data/amo_data.env",
    os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), ".env"),
)

_EVENT_TYPE = "ConversationTurn"
_SOURCE = "terminal_plugin"


def _load_env() -> None:
    """与 data_platform._load_env_file 同语义：仅白名单 AMO_DATA_* / AMO_EPISODIC_*。"""
    if os.environ.get("AMO_DATA_API_URL"):
        return
    for path in _ENV_FILE_CANDIDATES:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    key, _, val = line.partition("=")
                    key = key.strip()
                    if (key.startswith("AMO_DATA_") or key.startswith("AMO_EPISODIC_")) and key not in os.environ:
                        os.environ[key] = val.strip()
            if os.environ.get("AMO_DATA_API_URL"):
                return
        except OSError:
            continue


def is_enabled() -> bool:
    """网关已配置且未被显式关闭。"""
    _load_env()
    if str(os.environ.get("AMO_EPISODIC_RECORD_ENABLED", "1")).strip().lower() in {"0", "false", "no", "off"}:
        return False
    return bool(
        str(os.environ.get("AMO_DATA_API_URL") or "").strip()
        and str(os.environ.get("AMO_DATA_API_TOKEN") or "").strip()
    )


def _turn_dedup_key(umo: str, user_message: str, bot_reply: str) -> str:
    """幂等键：同一会话同一分钟内的相同「用户话+回复」视为同一轮（重试不重复入库）。"""
    minute_bucket = int(time.time() // 60)
    raw = "%s|%s|%s|%s" % (umo or "?", user_message[:800], bot_reply[:800], minute_bucket)
    return "turn:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def build_episode_payload(
    *,
    user_message: str,
    bot_reply: str,
    why: str = "",
    process: str = "",
    feelings: str = "",
    uid: str = "",
    umo: str = "",
    group_id: str = "",
    scope: str = "private",
    owner_entity_id: str = "",
) -> dict[str, Any]:
    """组装 /v1/memory/events 请求体（纯函数，便于单测）。"""
    dedup_key = _turn_dedup_key(umo, user_message, bot_reply)
    turn_payload = {
        "event_type": _EVENT_TYPE,
        "source": _SOURCE,
        "scope": scope,
        "group_id": str(group_id or ""),
        "uid": str(uid or ""),
        "umo": str(umo or ""),
        "user_message": str(user_message or "")[:2000],
        "bot_reply": str(bot_reply or "")[:2000],
        "why": str(why or "")[:500],
        "process": str(process or "")[:1000],
        "feelings": str(feelings or "")[:500],
        "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    return {
        "event_type": _EVENT_TYPE,
        "source": _SOURCE,
        "dedup_key": dedup_key,
        "owner_entity_id": str(owner_entity_id or "").strip() or None,
        "entity_ids": [],
        "payload": turn_payload,
    }


async def record_episode(
    *,
    user_message: str,
    bot_reply: str,
    why: str = "",
    process: str = "",
    feelings: str = "",
    uid: str = "",
    umo: str = "",
    group_id: str = "",
    scope: str = "private",
    owner_entity_id: str = "",
    timeout: float | None = None,
) -> dict[str, Any]:
    """记录一轮对话为情景记忆。fail-open：任何失败都返回 ok=False，不抛异常。"""
    try:
        _load_env()
        if not is_enabled():
            return {"ok": False, "reason": "episodic_not_configured"}
        base_url = str(os.environ.get("AMO_DATA_API_URL") or "").strip().rstrip("/")
        token = str(os.environ.get("AMO_DATA_API_TOKEN") or "").strip()
        if not owner_entity_id:
            owner_entity_id = str(os.environ.get("AMO_DATA_OWNER_ENTITY_ID") or "").strip()
        if timeout is None:
            try:
                timeout = float(os.environ.get("AMO_EPISODIC_TIMEOUT", "2.5"))
            except (TypeError, ValueError):
                timeout = 2.5
        timeout = max(0.5, min(10.0, timeout))

        body = build_episode_payload(
            user_message=user_message,
            bot_reply=bot_reply,
            why=why,
            process=process,
            feelings=feelings,
            uid=uid,
            umo=umo,
            group_id=group_id,
            scope=scope,
            owner_entity_id=owner_entity_id,
        )
        import httpx  # 延迟导入：缺依赖时按 fail-open 跳过，不影响回复

        async with httpx.AsyncClient(timeout=httpx.Timeout(timeout)) as client:
            response = await client.post(
                base_url + "/v1/memory/events",
                json=body,
                headers={"Authorization": "Bearer " + token},
            )
        if response.status_code >= 300:
            return {
                "ok": False,
                "reason": "http_%d" % response.status_code,
                "detail": (response.text or "")[:200],
            }
        try:
            data = response.json()
        except ValueError:
            data = None
        return {"ok": True, "status": response.status_code, "data": data}
    except Exception as exc:  # fail-open 兜底：情景记忆永不阻断回复
        try:
            logger.debug("[amo] 情景记忆记录失败（忽略）: %s" % exc)
        except Exception:
            pass
        return {"ok": False, "reason": type(exc).__name__}


# ---------------------------------------------------------------------------
# 【B】V4-3 情景经历路由客户端（记经历而非只记事实；fail-open）
# ---------------------------------------------------------------------------

#: v4.0 §6 的八个 aspect（record 快捷参数名与数据平台请求字段一致）。
ASPECT_FIELDS = (
    "why",
    "pre_state",
    "choice",
    "duration",
    "actions",
    "feeling",
    "worth_revisiting",
    "future_influence",
)


def _default_logger():
    try:
        from astrbot.api import logger

        return logger
    except Exception:  # pragma: no cover - 非 astrbot 环境
        import logging

        return logging.getLogger("amo_terminal")


class EpisodicClient:
    """数据平台 ``/v1/episodic`` 情景经历 HTTP 客户端；所有异常内部吞掉。"""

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
        self.owner_entity_id = str(owner_entity_id or "").strip()
        try:
            parsed_timeout = float(timeout or 8.0)
            if parsed_timeout != parsed_timeout or parsed_timeout in (
                float("inf"),
                float("-inf"),
            ):
                parsed_timeout = 8.0
        except (TypeError, ValueError):
            parsed_timeout = 8.0
        self.timeout = max(1.0, min(60.0, parsed_timeout))
        self._client_factory = client_factory
        self._logger = logger

    @classmethod
    def from_env(cls, *, client_factory=None, logger=None, timeout=None):
        _load_env()
        if timeout is None:
            try:
                timeout = float(os.environ.get("AMO_DATA_TIMEOUT", "8"))
            except (TypeError, ValueError):
                timeout = 8.0
        return cls(
            os.environ.get("AMO_DATA_API_URL", ""),
            os.environ.get("AMO_DATA_API_TOKEN", ""),
            os.environ.get("AMO_DATA_OWNER_ENTITY_ID", ""),
            timeout=timeout,
            client_factory=client_factory,
            logger=logger,
        )

    @property
    def enabled(self) -> bool:
        return bool(self.base_url and self.token and self.owner_entity_id)

    # -- 内部工具 -----------------------------------------------------------

    def _log(self, level: str, message: str) -> None:
        target = self._logger if self._logger is not None else _default_logger()
        try:
            getattr(target, level, None) or getattr(target, "info")(message)
        except Exception:  # pragma: no cover - 日志失败绝不影响主流程
            pass

    def _make_client(self):
        if self._client_factory is not None:
            return self._client_factory(self.base_url, self.token, timeout=self.timeout)
        try:
            import httpx  # 插件环境已有（compat.py / SDK 依赖）
        except ImportError as exc:  # pragma: no cover - 缺依赖时 fail-open
            raise RuntimeError("httpx_not_available") from exc
        return httpx.AsyncClient(
            base_url=self.base_url,
            headers={"Authorization": "Bearer " + self.token},
            timeout=httpx.Timeout(self.timeout),
        )

    async def _request(self, method: str, path: str, **kwargs) -> Any:
        client = self._make_client()
        async with client as conn:
            response = await getattr(conn, method)(path, **kwargs)
            status = int(getattr(response, "status_code", 200) or 200)
            if status >= 400:
                raise RuntimeError("HTTP %s: %s" % (status, _response_text(response)))
            if status == 204 or not getattr(response, "content", b""):
                return None
            return response.json()

    # -- 公开接口（fail-open） ------------------------------------------------

    async def record(
        self,
        title: str,
        *,
        why: Any = None,
        pre_state: Any = None,
        choice: Any = None,
        duration: Any = None,
        actions: Any = None,
        feeling: Any = None,
        worth_revisiting: Any = None,
        future_influence: Any = None,
        details: Any = None,
        stages: Any = None,
        source_pointers: Any = None,
        recorded_at: str | None = None,
        model_synthesized: bool = False,
        domain: str | None = None,
        owner_entity_id: str | None = None,
        dedup_key: str | None = None,
    ) -> dict[str, Any] | None:
        """记录一段经历；成功返回平台响应 dict，任何失败返回 None（不抛错）。

        各 aspect 可传纯字符串（平台按用户亲述 USER_STATED 处理）或对象
        ``{value, epistemic_status, uncertain, model_generated, ...}``；
        ``model_synthesized=True`` 表示模型重构内容，平台侧不会当作真实经历；
        ``dedup_key`` 提供平台侧幂等（重复提交不新增行，同键异载荷 409）。
        """
        if not self.enabled:
            return None
        title = str(title or "").strip()
        if not title:
            return None
        payload: dict[str, Any] = {
            "title": title[:200],
            "owner_entity_id": str(owner_entity_id or self.owner_entity_id) or None,
            "model_synthesized": bool(model_synthesized),
        }
        if domain:
            payload["domain"] = str(domain)[:60]
        if dedup_key:
            payload["dedup_key"] = str(dedup_key)[:200]
        for aspect, value in (
            ("why", why),
            ("pre_state", pre_state),
            ("choice", choice),
            ("duration", duration),
            ("actions", actions),
            ("feeling", feeling),
            ("worth_revisiting", worth_revisiting),
            ("future_influence", future_influence),
        ):
            if value is not None:
                payload[aspect] = value
        for key, value in (
            ("details", details),
            ("stages", stages),
            ("source_pointers", source_pointers),
        ):
            if value:
                try:
                    payload[key] = list(value)
                except TypeError:
                    payload[key] = [value]
        if recorded_at:
            payload["recorded_at"] = str(recorded_at)
        try:
            data = await self._request("post", "/v1/episodic/record", json=payload)
            if not isinstance(data, dict):
                self._log("debug", "episodic record: non-dict response ignored")
                return None
            return data
        except Exception as error:
            self._log("warning", "episodic record skipped (fail-open): %s" % error)
            return None

    async def retrieve(
        self,
        query: str,
        *,
        subject_id: str | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """召回情景经历；任何失败返回 ``[]``（fail-open，不阻断回答）。"""
        if not self.enabled:
            return []
        query = str(query or "").strip()
        if not query:
            return []
        try:
            limit_value = max(1, min(50, int(limit)))
        except (TypeError, ValueError):
            limit_value = 10
        params: dict[str, Any] = {"query": query[:500], "limit": limit_value}
        if subject_id:
            params["subject_id"] = str(subject_id)
        try:
            data = await self._request("get", "/v1/episodic/retrieve", params=params)
        except Exception as error:
            self._log("warning", "episodic retrieve skipped (fail-open): %s" % error)
            return []
        items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(items, list):
            return []
        return [item for item in items if isinstance(item, dict)]


def _response_text(response: Any) -> str:
    try:
        return str(getattr(response, "text", "") or "")[:200]
    except Exception:  # pragma: no cover
        return ""


# ---------------------------------------------------------------------------
# 模块级入口（插件直接调用；同样 fail-open，永不抛错）
# ---------------------------------------------------------------------------

_default_client: EpisodicClient | None = None


def get_default_client(**kwargs: Any) -> EpisodicClient:
    """惰性单例（from_env 配置）；kwargs 透传给 EpisodicClient.from_env。"""
    global _default_client
    if _default_client is None:
        _default_client = EpisodicClient.from_env(**kwargs)
    return _default_client


def set_default_client(client: EpisodicClient | None) -> None:
    """测试/插件注入用；传 None 重置单例。"""
    global _default_client
    _default_client = client


async def record_experience(title: str, **kwargs: Any) -> dict[str, Any] | None:
    """记录一段完整经历（fail-open：失败/未配置返回 None，不阻断对话）。

    轮次级轻量记录请用上方 ``record_episode``（Agent4 事件管线）。
    """
    try:
        return await get_default_client().record(title, **kwargs)
    except Exception:
        return None


async def retrieve_episodes(query: str, **kwargs: Any) -> list[dict[str, Any]]:
    """召回情景经历（fail-open：失败/未配置返回 []，不阻断对话）。"""
    try:
        return await get_default_client().retrieve(query, **kwargs)
    except Exception:
        return []


__all__ = [
    # A：轮次级事件管线（Agent4）
    "build_episode_payload",
    "is_enabled",
    "record_episode",
    # B：V4-3 情景经历路由
    "ASPECT_FIELDS",
    "EpisodicClient",
    "get_default_client",
    "record_experience",
    "retrieve_episodes",
    "set_default_client",
]