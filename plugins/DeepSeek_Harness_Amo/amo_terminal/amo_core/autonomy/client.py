# -*- coding: utf-8 -*-
"""目标/自主数据平台客户端 2026-12-07（蓝图⑤⑨ 写侧桥接）。

薄客户端桥接数据平台（迁移 067 新表）：
    POST/GET /v1/goals            目标 CRUD + 状态机 + 结果
    POST /v1/behavior/commitments 承诺登记/兑现
    POST /v1/behavior/tasks       内部待办
    POST /v1/autonomy/cycles      生命循环记录
    POST /v1/autonomy/reflections 深度反思产物

与 ``motivation_client.py`` 同一套配置约定（AMO_DATA_API_URL /
AMO_DATA_API_TOKEN / AMO_DATA_TIMEOUT + /AstrBot/data/amo_data.env 白名单
加载）。**fail-open**：路由不可达/未配置/返回异常 → None，调用方回退
本地内存逻辑，绝不阻断生活模拟。只依赖标准库。
"""

from __future__ import annotations

import asyncio
import json
import os
import urllib.error
import urllib.request
from typing import Any

_AMO_ENV_FILE = "/AstrBot/data/amo_data.env"
_ENV_PREFIX = "AMO_DATA_"

_GOALS_PATH = "/v1/goals"
_COMMITMENTS_PATH = "/v1/behavior/commitments"
_TASKS_PATH = "/v1/behavior/tasks"
_CYCLES_PATH = "/v1/autonomy/cycles"
_REFLECTIONS_PATH = "/v1/autonomy/reflections"


def _load_env_file() -> None:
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
                if key.startswith(_ENV_PREFIX) and key not in os.environ:
                    os.environ[key] = val.strip()
    except OSError:
        pass


def _clamp_timeout(value: Any, default: float = 6.0) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        parsed = default
    if parsed != parsed or parsed in (float("inf"), float("-inf")):
        parsed = default
    return max(1.0, min(30.0, parsed))


class AutonomyPlatformClient:
    """goals/behavior/autonomy 端点的薄客户端；全部 fail-open。"""

    def __init__(self, *, base_url: str | None = None,
                 token: str | None = None, timeout: float | None = None):
        _load_env_file()
        self.base_url = (base_url if base_url is not None
                         else os.environ.get("AMO_DATA_API_URL", "")).rstrip("/")
        self.token = token if token is not None else os.environ.get(
            "AMO_DATA_API_TOKEN", "")
        self.timeout = _clamp_timeout(
            timeout if timeout is not None else os.environ.get("AMO_DATA_TIMEOUT"))

    @property
    def enabled(self) -> bool:
        return bool(self.base_url)

    # --- 底层 -----------------------------------------------------------------

    def _request(self, method: str, path: str,
                 payload: dict | None = None) -> dict | list | None:
        if not self.enabled:
            return None
        url = self.base_url + path
        data = None
        headers = {"Accept": "application/json"}
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if self.token:
            headers["Authorization"] = "Bearer %s" % self.token
        req = urllib.request.Request(url, data=data, headers=headers,
                                     method=method.upper())
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                body = resp.read().decode("utf-8", "replace")
                if not body:
                    return {}
                return json.loads(body)
        except (urllib.error.URLError, OSError, ValueError, TimeoutError):
            return None  # fail-open

    @staticmethod
    def _unwrap(result, key: str):
        if isinstance(result, dict) and key in result:
            return result[key]
        return result

    # --- goals ------------------------------------------------------------------

    def create_goal(self, goal: dict) -> dict | None:
        result = self._request("POST", _GOALS_PATH, dict(goal or {}))
        return result if isinstance(result, dict) and "id" in result else None

    def list_goals(self, *, owner: str = "", status: str = "",
                   horizon: str = "", source: str = "",
                   limit: int = 100) -> list | None:
        params = ["limit=%d" % max(1, min(500, int(limit)))]
        if owner:
            params.append("owner=%s" % owner)
        if status:
            params.append("status=%s" % status)
        if horizon:
            params.append("horizon=%s" % horizon)
        if source:
            params.append("source=%s" % source)
        result = self._request("GET", _GOALS_PATH + "?" + "&".join(params))
        items = self._unwrap(result, "goals")
        return items if isinstance(items, list) else None

    def transition_goal(self, goal_id: str, to: str, *,
                        failure_reason: str = "", review: str = "",
                        deferred_until: str = "") -> dict | None:
        payload: dict[str, Any] = {"to": to}
        if failure_reason:
            payload["failure_reason"] = failure_reason
        if review:
            payload["review"] = review
        if deferred_until:
            payload["deferred_until"] = deferred_until
        result = self._request("POST", "%s/%s/transition" % (_GOALS_PATH, goal_id),
                               payload)
        return result if isinstance(result, dict) and "id" in result else None

    def modify_goal(self, goal_id: str, changes: dict) -> dict | None:
        result = self._request("POST", "%s/%s/modify" % (_GOALS_PATH, goal_id),
                               {"changes": dict(changes or {})})
        return result if isinstance(result, dict) and "id" in result else None

    def goal_outcome(self, goal_id: str, achieved: bool, *,
                     review: str = "", failure_reason: str = "") -> dict | None:
        payload: dict[str, Any] = {"achieved": bool(achieved)}
        if review:
            payload["review"] = review
        if failure_reason:
            payload["failure_reason"] = failure_reason
        result = self._request("POST", "%s/%s/outcome" % (_GOALS_PATH, goal_id),
                               payload)
        return result if isinstance(result, dict) and "id" in result else None

    # --- behavior ----------------------------------------------------------------

    def create_commitment(self, *, owner: str, text: str,
                          to_party: str = "", due_at: str = "") -> dict | None:
        payload = {"owner": owner, "text": text, "to_party": to_party}
        if due_at:
            payload["due_at"] = due_at
        result = self._request("POST", _COMMITMENTS_PATH, payload)
        return result if isinstance(result, dict) and "id" in result else None

    def resolve_commitment(self, commitment_id: str, kept: bool,
                           evidence: str = "") -> dict | None:
        payload: dict[str, Any] = {"kept": bool(kept)}
        if evidence:
            payload["evidence"] = evidence
        result = self._request(
            "POST", "%s/%s/resolve" % (_COMMITMENTS_PATH, commitment_id), payload)
        return result if isinstance(result, dict) and "id" in result else None

    def create_task(self, *, owner: str, title: str,
                    goal_id: str = "", kind: str = "task") -> dict | None:
        payload = {"owner": owner, "title": title, "kind": kind}
        if goal_id:
            payload["goal_id"] = goal_id
        result = self._request("POST", _TASKS_PATH, payload)
        return result if isinstance(result, dict) and "id" in result else None

    # --- autonomy -----------------------------------------------------------------

    def record_cycle(self, owner: str, cycle: dict) -> dict | None:
        payload = {
            "owner": owner,
            "cycle_key": cycle.get("cycle_id", ""),
            "mode": cycle.get("mode", "autonomous"),
            "trigger_kind": cycle.get("trigger_kind", ""),
            "trigger_ref": cycle.get("trigger_ref", ""),
            "phase": cycle.get("phase", "IDLE"),
            "perception_snapshot": cycle.get("perception_snapshot") or {},
            "goal_id": (cycle.get("goal") or {}).get("platform_id")
            if isinstance(cycle.get("goal"), dict) else None,
            "plan": cycle.get("plan") or {},
            "action": cycle.get("action") or {},
            "outcome": cycle.get("outcome") or {},
            "model_calls": int(cycle.get("model_calls") or 0),
            "model_budget": int(cycle.get("model_budget") or 0),
            "status": cycle.get("status", "completed"),
            "skip_reason": cycle.get("skip_reason") or None,
        }
        if payload["goal_id"] is None and isinstance(cycle.get("goal"), dict):
            payload["goal_id"] = cycle["goal"].get("id") or None
        result = self._request("POST", _CYCLES_PATH, payload)
        return result if isinstance(result, dict) and "id" in result else None

    def list_cycles(self, *, owner: str = "", mode: str = "",
                    limit: int = 50) -> list | None:
        params = ["limit=%d" % max(1, min(200, int(limit)))]
        if owner:
            params.append("owner=%s" % owner)
        if mode:
            params.append("mode=%s" % mode)
        result = self._request("GET", _CYCLES_PATH + "?" + "&".join(params))
        items = self._unwrap(result, "cycles")
        return items if isinstance(items, list) else None

    def record_reflection(self, owner: str, reflection: dict) -> dict | None:
        payload = {
            "owner": owner,
            "reflection_key": reflection.get("reflection_id", ""),
            "replayed_episodes": reflection.get("replayed_episodes") or [],
            "lessons": reflection.get("lessons") or [],
            "goal_adjustments": reflection.get("goal_adjustments") or [],
            "persona_inputs": reflection.get("persona_inputs") or [],
            "model_used": bool(reflection.get("model_used")),
        }
        result = self._request("POST", _REFLECTIONS_PATH, payload)
        return result if isinstance(result, dict) and "id" in result else None


def sync_driver(client: AutonomyPlatformClient, driver, *,
                owner: str = "") -> None:
    """把 GoalDriver 的本地变更同步到平台（on_sync 回调适配，fail-open）。

    upsert→create_goal；transition/outcome/modify 按 op 分派。平台不可达
    时静默跳过（本地内存目标继续工作）。
    """
    if not client.enabled or driver is None:
        return
    if owner and not getattr(driver, "_owner", None):
        driver._owner = owner  # type: ignore[attr-defined]

    def _on_sync(op: str, payload: dict) -> None:
        goal_id = payload.get("id") or ""
        try:
            if op == "upsert":
                body = dict(payload)
                body.setdefault("owner", owner)
                client.create_goal(body)
            elif op == "transition":
                client.transition_goal(
                    goal_id, payload.get("status", "FORMED"),
                    failure_reason=payload.get("failure_reason", ""),
                    review=payload.get("review", ""))
            elif op == "outcome":
                achieved = payload.get("status") == "ACHIEVED"
                client.goal_outcome(
                    goal_id, achieved,
                    review=payload.get("review", ""),
                    failure_reason=payload.get("failure_reason", ""))
            elif op == "modify":
                changes = {k: payload.get(k) for k in
                           ("title", "horizon", "priority", "deadline",
                            "cost_estimate", "success_criteria",
                            "dependencies", "authorization")
                           if payload.get(k) is not None}
                client.modify_goal(goal_id, changes)
        except Exception:
            pass  # fail-open：同步失败不阻断本地

    driver.on_sync = _on_sync


__all__ = ["AutonomyPlatformClient", "sync_driver"]