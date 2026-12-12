# -*- coding: utf-8 -*-
"""人格演化引擎客户端（插件侧 · fail-open）。

调用数据平台人格演化路由（src/amo_data/personality_evolution/routes.py，
迁移 070）：

    POST /v1/persona/evolution/steps          记录链阶段（经历/认知/状态/证据/评估）
    POST /v1/persona/evolution/propose        人格调整提案
    POST /v1/persona/evolution/check-conflict 核心价值冲突检查
    POST /v1/persona/evolution/confirm        确认（CORE 须明确授权）
    POST /v1/persona/evolution/commit         记录新版本（append-only）
    GET  /v1/persona/versions                 版本列表
    GET  /v1/persona/evolution/chains/{id}    全链回溯

fail-open（与 persona_client 同契约）：未配置（缺 AMO_DATA_API_URL /
AMO_DATA_API_TOKEN）、路由不可达、超时或返回异常时，一律返回 None/空结果
并只记日志、绝不抛出——人格演化服务不可用不阻断回复，也不阻断 live 互动。

用法::

    from amo_core.personality_evolution import PersonalityEvolutionClient

    pevo = PersonalityEvolutionClient.from_env()
    chain = await pevo.record_experience(
        "proactive_communication", "memory_events:evt-12", note="主动问候被回应")
    await pevo.record_cognition(chain, "judgment:j1", "主动沟通减少了误解")
    await pevo.record_evidence(chain, "memory_events:evt-13", kind="supporting")
    versions = await pevo.get_versions()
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

# 与数据平台固定 env 文件位置一致（见 amo_core/persona_client.py）。
_AMO_ENV_FILE = "/AstrBot/data/amo_data.env"
DEFAULT_SUBJECT_ID = "沈心沫"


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


class PersonalityEvolutionClient:
    """数据平台人格演化路由的 fail-open HTTP 客户端（仅标准库）。"""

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
        self.subject_id = str(
            subject_id or os.environ.get("AMO_PERSONA_SUBJECT_ID") or DEFAULT_SUBJECT_ID
        )
        self.log = logger_obj or logger

    @classmethod
    def from_env(
        cls, *, timeout: float | None = None, logger_obj: Any = None
    ) -> "PersonalityEvolutionClient":
        _load_env_file()
        try:
            parsed_timeout = float(
                timeout
                if timeout is not None
                else os.environ.get("AMO_PERSONA_TIMEOUT", "3")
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

    # -- 同步 HTTP（在 to_thread 中调用；失败由外层 fail-open 兜住） ----------
    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        payload: dict | None = None,
    ) -> dict[str, Any]:
        url = self.base_url + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = (
            json.dumps(payload, ensure_ascii=False).encode("utf-8")
            if payload is not None
            else None
        )
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Authorization", f"Bearer {self.token}")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            body = resp.read().decode("utf-8")
        return json.loads(body) if body else {}

    async def _arequest(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        payload: dict | None = None,
    ) -> dict[str, Any] | None:
        if not self.enabled:
            return None
        try:
            return await asyncio.to_thread(
                self._request, method, path, params=params, payload=payload
            )
        except (urllib.error.URLError, OSError, ValueError, json.JSONDecodeError) as exc:
            self.log.warning("personality_evolution_unavailable: %s %s", path, exc)
            return None
        except Exception as exc:  # pragma: no cover - fail-open 兜底
            self.log.warning("personality_evolution_error: %s %s", path, exc)
            return None

    # -- 链阶段记录（fail-open；返回 chain_id 或 None） ----------------------
    async def _record_step(self, body: dict[str, Any]) -> dict[str, Any] | None:
        return await self._arequest("POST", "/v1/persona/evolution/steps", payload=body)

    async def record_experience(
        self,
        trait_key: str,
        trigger_event_ref: str,
        *,
        subject_id: str = "",
        chain_id: str = "",
        note: str = "",
    ) -> str | None:
        """经历阶段：链首。返回 chain_id（后续认知/证据都挂在它上面）。"""
        ref = (trigger_event_ref or "").strip()
        if not (trait_key or "").strip() or not ref:
            return None
        body = {
            "subject_id": subject_id or self.subject_id,
            "stage": "EXPERIENCE",
            "trait_key": trait_key.strip(),
            "trigger_event_ref": ref,
            "note": note,
        }
        if chain_id:
            body["chain_id"] = chain_id
        result = await self._record_step(body)
        return str(result.get("chain_id")) if result else None

    async def record_cognition(
        self,
        chain_id: str,
        cognition_ref: str,
        interpretation: str = "",
        *,
        note: str = "",
    ) -> dict[str, Any] | None:
        """认知阶段：经历形成的判断/解读（可回溯）。"""
        if not chain_id or not (cognition_ref or "").strip():
            return None
        return await self._record_step({
            "stage": "COGNITION",
            "chain_id": chain_id,
            "cognition_ref": cognition_ref.strip(),
            "interpretation": interpretation,
            "note": note,
        })

    async def record_state_delta(
        self,
        chain_id: str,
        state_delta: dict[str, Any],
        *,
        state_ref: str = "",
        note: str = "",
    ) -> dict[str, Any] | None:
        """状态变化阶段：即时状态（AMSM/psyche）痕迹；只记录，不等于人格变化。"""
        if not chain_id or not state_delta:
            return None
        return await self._record_step({
            "stage": "STATE_DELTA",
            "chain_id": chain_id,
            "state_delta": state_delta,
            "state_ref": state_ref,
            "note": note,
        })

    async def record_evidence(
        self,
        chain_id: str,
        evidence_ref: str,
        *,
        kind: str = "supporting",
        note: str = "",
        occurred_at: str = "",
    ) -> dict[str, Any] | None:
        """证据阶段：重复/新证据计数（同一经历重复出现平台侧不累加）。"""
        if not chain_id or not (evidence_ref or "").strip():
            return None
        body = {
            "stage": "EVIDENCE",
            "chain_id": chain_id,
            "evidence_ref": evidence_ref.strip(),
            "evidence_kind": kind if kind in ("supporting", "dissenting") else "supporting",
            "note": note,
        }
        if occurred_at:
            body["occurred_at"] = occurred_at
        return await self._record_step(body)

    async def evaluate(self, chain_id: str) -> dict[str, Any] | None:
        """评估阶段：是否越过漂移阈值（单次事件不会通过）。"""
        if not chain_id:
            return None
        return await self._record_step({"stage": "EVALUATION", "chain_id": chain_id})

    # -- 提案 / 冲突 / 确认 / 提交 -------------------------------------------
    async def propose(
        self,
        chain_id: str,
        new_value: dict[str, Any],
        reason: str,
        *,
        magnitude: float | None = None,
        direction: str = "",
    ) -> dict[str, Any] | None:
        if not chain_id or not new_value or not (reason or "").strip():
            return None
        body = {
            "chain_id": chain_id,
            "new_value": new_value,
            "reason": reason.strip(),
            "direction": direction,
        }
        if magnitude is not None:
            body["magnitude"] = magnitude
        return await self._arequest("POST", "/v1/persona/evolution/propose", payload=body)

    async def check_conflict(self, chain_id: str) -> dict[str, Any] | None:
        if not chain_id:
            return None
        return await self._arequest(
            "POST", "/v1/persona/evolution/check-conflict", payload={"chain_id": chain_id}
        )

    async def confirm(
        self, chain_id: str, *, authorized_by: str = ""
    ) -> dict[str, Any] | None:
        """确认。CORE 层调整必须带 authorized_by（用户/管理员明确授权）。"""
        if not chain_id:
            return None
        return await self._arequest(
            "POST",
            "/v1/persona/evolution/confirm",
            payload={"chain_id": chain_id, "authorized_by": authorized_by},
        )

    async def commit(self, chain_id: str) -> dict[str, Any] | None:
        """记录人格新版本（append-only；返回含 version/confidence/dissenting_evidence）。"""
        if not chain_id:
            return None
        return await self._arequest(
            "POST", "/v1/persona/evolution/commit", payload={"chain_id": chain_id}
        )

    # -- 读取（fail-open） ----------------------------------------------------
    async def get_versions(
        self, subject_id: str = "", *, limit: int = 20
    ) -> list[dict[str, Any]]:
        sid = subject_id or self.subject_id
        result = await self._arequest(
            "GET",
            "/v1/persona/versions",
            params={"subject_id": sid, "limit": str(max(1, min(int(limit), 200)))},
        )
        if not isinstance(result, dict):
            return []
        versions = result.get("versions")
        return list(versions) if isinstance(versions, list) else []

    async def get_chain(self, chain_id: str) -> dict[str, Any] | None:
        if not chain_id:
            return None
        result = await self._arequest(
            "GET", f"/v1/persona/evolution/chains/{urllib.parse.quote(chain_id)}"
        )
        return result if isinstance(result, dict) else None