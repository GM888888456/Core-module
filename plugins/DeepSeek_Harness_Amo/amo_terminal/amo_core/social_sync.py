# -*- coding: utf-8 -*-
"""Amo 终端 · 社会系统同步（social_sync，蓝图 B1 §06 / 任务 T25）。

把数据平台 /v1/social 的关系统计接回 Terminal：

* **真源在平台**（relationships.trust_level + relationship_events 事件流）；
  psyche.trust 与 relationship_store 只是**单向同步的投影**，本地永不反写
  平台信任（一致性测试口径：T25「真源在平台」）。
* **fail-open**：平台不可达 / 未配 token / 任何异常 → 返回 None + debug 日志，
  绝不阻断回复与心跳（与 event_client.py 同语义）。
* **每段关系有自己的历史**：本地 relationship_history 镜像冲突/修复/信任演化
  （relationship_store.record_conflict/record_repair/apply_trust_sync），
  平台侧对应 POST /v1/social/conflict → /v1/social/repair（修复必须带证据）。

纯逻辑部分（payload 构造 / 视图解析 / 投影应用）不依赖网络与 astrbot，
宿主机与容器都能跑单测。

配置（环境变量，与 event_client.py / knowledge/data_platform.py 同源；
未设置时从固定 env 文件加载 AMO_DATA_* 白名单键）：

* ``AMO_DATA_API_URL`` / ``AMO_DATA_API_URLS``（逗号分隔候选清单）/
  候选地址回落（bridge / 宿主机通用兜底）
* ``AMO_DATA_API_TOKEN``：带 data:write:relationship + data:read scope 的 Bearer
* ``AMO_DATA_TIMEOUT``：单地址超时秒数（缺省 2.5）
"""
from __future__ import annotations

import os
import time
from typing import Any

#: 与 event_client.py 相同的缺省候选地址（按序尝试；空壳：通用兜底，
#: 不含部署专用服务名；AMO_DATA_API_URLS（逗号分隔）可整体覆盖）。
DEFAULT_CANDIDATE_URLS = (
    "http://host.docker.internal:8090",
    "http://127.0.0.1:8090",
)
_AMO_ENV_FILES = (
    "/AstrBot/data/amo_data.env",   # AstrBot 容器内
    "/data/astrbot/amo_data.env",   # 宿主机直跑
)
DEFAULT_TIMEOUT_SECONDS = 2.5


def _load_env_file() -> None:
    """未设置时从固定 env 文件加载 AMO_DATA_* 白名单键（event_client 同语义）。"""
    if os.environ.get("AMO_DATA_API_URL"):
        return
    for path in _AMO_ENV_FILES:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    key, _, val = line.partition("=")
                    key = key.strip()
                    if key.startswith("AMO_DATA_") and key not in os.environ:
                        os.environ[key] = val.strip()
            if os.environ.get("AMO_DATA_API_URL"):
                return
        except OSError:
            continue


def candidate_urls() -> list[str]:
    configured = str(os.environ.get("AMO_DATA_API_URL") or "").strip()
    if configured:
        return [configured.rstrip("/")]
    env_list = str(os.environ.get("AMO_DATA_API_URLS") or "").strip()
    if env_list:
        urls = [u.strip() for u in env_list.replace("，", ",").split(",") if u.strip()]
        if urls:
            return urls
    return list(DEFAULT_CANDIDATE_URLS)


# ─────────────────────────── 纯逻辑（可单测） ───────────────────────────


def build_interaction_payload(from_entity_id: str, to_entity_id: str, *,
                              quality: float = 0.5, channel: str = "PRIVATE",
                              excerpt: str = "", promise: str | None = None,
                              source_event_id: str | None = None) -> dict:
    """POST /v1/social/interaction 请求体。"""
    body: dict[str, Any] = {
        "from_entity_id": str(from_entity_id),
        "to_entity_id": str(to_entity_id),
        "channel": channel,
        "quality": max(0.0, min(1.0, float(quality))),
    }
    if excerpt:
        body["excerpt"] = str(excerpt)[:2000]
    if promise in ("kept", "broken"):
        body["promise"] = promise
    if source_event_id:
        body["source_event_id"] = str(source_event_id)
    return body


def build_conflict_payload(from_entity_id: str, to_entity_id: str, *,
                           kind: str = "MISUNDERSTANDING",
                           severity: str = "MEDIUM", summary: str = "",
                           source_event_id: str | None = None) -> dict:
    """POST /v1/social/conflict 请求体（蓝图 ⑧ 冲突产生）。"""
    body: dict[str, Any] = {
        "from_entity_id": str(from_entity_id),
        "to_entity_id": str(to_entity_id),
        "kind": str(kind or "MISUNDERSTANDING"),
        "severity": str(severity or "MEDIUM"),
    }
    if summary:
        body["summary"] = str(summary)[:2000]
    if source_event_id:
        body["source_event_id"] = str(source_event_id)
    return body


def build_repair_payload(from_entity_id: str, to_entity_id: str, *,
                         evidence: str, resolution: str = "",
                         source_event_id: str | None = None) -> dict:
    """POST /v1/social/repair 请求体（蓝图 ⑨：证据必填，空证据直接拒绝）。"""
    ev = str(evidence or "").strip()
    if not ev:
        raise ValueError("repair_requires_evidence")
    body: dict[str, Any] = {
        "from_entity_id": str(from_entity_id),
        "to_entity_id": str(to_entity_id),
        "evidence": ev[:4000],
    }
    if resolution:
        body["resolution"] = str(resolution)[:2000]
    if source_event_id:
        body["source_event_id"] = str(source_event_id)
    return body


def trust_from_view(view: Any) -> float | None:
    """从 GET /v1/social/relationship/{a}/{b} 视图取信任（0-1）；无效 → None。"""
    if not isinstance(view, dict):
        return None
    rel = view.get("relationship")
    if not isinstance(rel, dict):
        return None
    try:
        trust = float(rel.get("trust_level"))
    except (TypeError, ValueError):
        return None
    if trust < 0.0 or trust > 1.0:
        return None
    return trust


def view_summary(view: Any) -> dict:
    """关系视图 → 本地可用的状态摘要（信任/亲密/阶段/频率/未修复冲突数）。"""
    if not isinstance(view, dict) or not isinstance(view.get("relationship"), dict):
        return {}
    rel = view["relationship"]
    freq = view.get("frequency") if isinstance(view.get("frequency"), dict) else {}
    conflicts = view.get("conflicts") if isinstance(view.get("conflicts"), dict) else {}
    return {
        "trust": trust_from_view(view),
        "intimacy": _as_float(rel.get("intimacy_level")),
        "stage": str(rel.get("stage") or ""),
        "relation_type": str(rel.get("relation_type") or ""),
        "frequency_30d": int(freq.get("count") or 0),
        "open_conflicts": int(conflicts.get("open") or 0),
    }


def _as_float(value: Any) -> float | None:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v


def apply_platform_trust(store: Any, psyche: Any, target_person_id: str,
                         trust_01: float, *, person_id: str = "",
                         relation_type: str = "") -> dict:
    """平台信任 → 本地单向投影（T25：store + psyche 都只接收）。

    * relationship_store：0-100 口径边信任 + TRUST_SYNC 历史（变化≥0.5 才记）；
    * psyche.trust：0-1 口径 level（平台真源覆盖本地演化值，events 计数保留）。
    返回 ``{applied, store, psyche}``；store/psyche 缺失时对应项 False。
    """
    trust_01 = max(0.0, min(1.0, float(trust_01)))
    result: dict[str, Any] = {"applied": False, "store": False, "psyche": False}
    a = str(person_id or target_person_id or "")
    b = str(target_person_id or "")
    if store is not None and a and b and a != b:
        sync = store.apply_trust_sync(a, b, trust_01, source="platform_sync")
        result["store"] = bool(sync.get("updated"))
        result["applied"] = True
    if psyche is not None and b:
        try:
            row = psyche.trust.setdefault(b, {"level": 0.5, "events": 0})
            row["level"] = trust_01
            row["source"] = "platform_sync"
            row["synced_at"] = time.time()
            if relation_type:
                row["relation_type"] = relation_type
            result["psyche"] = True
            result["applied"] = True
        except Exception:
            result["psyche"] = False
    return result


# ─────────────────────────── fail-open 客户端 ───────────────────────────


class SocialSyncClient:
    """数据平台 /v1/social 客户端：全 fail-open，任何异常 → None。

    ``configured`` 为 False（无 token）时所有方法直接返回 None，不发请求。
    """

    def __init__(self, *, api_url: str = "", token: str = "",
                 timeout: float | None = None):
        _load_env_file()
        self.api_url = str(api_url or os.environ.get("AMO_DATA_API_URL") or "").strip()
        self.token = str(token or os.environ.get("AMO_DATA_API_TOKEN") or "").strip()
        try:
            self.timeout = float(
                timeout if timeout is not None
                else os.environ.get("AMO_DATA_TIMEOUT", DEFAULT_TIMEOUT_SECONDS))
        except (TypeError, ValueError):
            self.timeout = DEFAULT_TIMEOUT_SECONDS

    @property
    def configured(self) -> bool:
        return bool(self.token)

    def _urls(self) -> list[str]:
        if self.api_url:
            return [self.api_url.rstrip("/")]
        return candidate_urls()

    def _request(self, method: str, path: str,
                 body: dict | None = None) -> Any:
        """同步 HTTP（urllib，避免引依赖）；fail-open：异常 → None。"""
        if not self.configured:
            return None
        import json
        import urllib.error
        import urllib.request

        payload = json.dumps(body, ensure_ascii=False).encode("utf-8") \
            if body is not None else None
        for base in self._urls():
            url = base + path
            req = urllib.request.Request(url, data=payload, method=method)
            req.add_header("Authorization", "Bearer " + self.token)
            if payload is not None:
                req.add_header("Content-Type", "application/json")
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    raw = resp.read().decode("utf-8")
                    return json.loads(raw) if raw else None
            except Exception:
                continue
        return None

    # -- 读 ----------------------------------------------------------------
    def pull_relationship(self, entity_a: str, entity_b: str) -> Any:
        """GET /v1/social/relationship/{a}/{b} 全景视图；失败 → None。"""
        return self._request("GET", f"/v1/social/relationship/{entity_a}/{entity_b}")

    def find_entity_by_name(self, name: str) -> str | None:
        """按 canonical_name/别名找平台实体 UUID（UID→UUID 映射用）；无 → None。"""
        query = str(name or "").strip()
        if not query:
            return None
        import urllib.parse
        data = self._request(
            "GET", "/v1/relations/entities?q=" + urllib.parse.quote(query) + "&limit=5")
        if not isinstance(data, dict):
            return None
        items = data.get("entities") or data.get("items") or []
        for item in items:
            if not isinstance(item, dict):
                continue
            names = {str(item.get("canonical_name") or "")}
            aliases = item.get("aliases")
            if isinstance(aliases, list):
                names.update(str(x) for x in aliases)
            if query in names:
                entity_id = item.get("id")
                return str(entity_id) if entity_id else None
        return None

    # -- 写（全部 fail-open；本地镜像由调用方先落库） -------------------------
    def push_interaction(self, from_entity_id: str, to_entity_id: str, *,
                         quality: float = 0.5, excerpt: str = "",
                         promise: str | None = None,
                         source_event_id: str | None = None) -> Any:
        return self._request("POST", "/v1/social/interaction",
                             build_interaction_payload(
                                 from_entity_id, to_entity_id, quality=quality,
                                 excerpt=excerpt, promise=promise,
                                 source_event_id=source_event_id))

    def push_conflict(self, from_entity_id: str, to_entity_id: str, *,
                      kind: str = "MISUNDERSTANDING", severity: str = "MEDIUM",
                      summary: str = "",
                      source_event_id: str | None = None) -> Any:
        return self._request("POST", "/v1/social/conflict",
                             build_conflict_payload(
                                 from_entity_id, to_entity_id, kind=kind,
                                 severity=severity, summary=summary,
                                 source_event_id=source_event_id))

    def push_repair(self, from_entity_id: str, to_entity_id: str, *,
                    evidence: str, resolution: str = "",
                    source_event_id: str | None = None) -> Any:
        try:
            body = build_repair_payload(
                from_entity_id, to_entity_id, evidence=evidence,
                resolution=resolution, source_event_id=source_event_id)
        except ValueError:
            return None  # 无证据修复：本地与平台都拒绝（蓝图 ⑨）。
        return self._request("POST", "/v1/social/repair", body)


__all__ = [
    "DEFAULT_CANDIDATE_URLS", "candidate_urls", "build_interaction_payload",
    "build_conflict_payload", "build_repair_payload", "trust_from_view",
    "view_summary", "apply_platform_trust", "SocialSyncClient",
]