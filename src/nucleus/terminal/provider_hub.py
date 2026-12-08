# -*- coding: utf-8 -*-
"""Provider Hub 模型供应商中心（方案 4.8）：统一接入不同模型服务。

能力对照（方案 4.8）：
- API Key、OAuth 或其他受支持认证配置               → SecretStore 注入口（iOS Keychain/桌面安全存储可注入）
- Provider、Model、Capability 三层抽象             → ProviderSpec / ModelSpec / Capability
- 文本生成、流式响应、工具调用、视觉输入等能力声明   → ModelSpec.capabilities
- 请求超时、重试和取消                             → per-provider timeout/retries + CancellationToken
- 速率限制和配额处理                               → TokenBucket + quota 分类 → 故障转移
- 错误分类与供应商故障转移                          → classify_error（复用 model_router 规范 5.3 分类）+ fallback 链
- Token 用量和成本记录                             → UsageRecord + usage_stats()
- 自定义 OpenAI-compatible endpoint                → OpenAICompatibleProvider(base_url=...)
- 本地模型 Provider 扩展接口                       → register_local_provider(任意实现 chat 协议的对象)

熔断（任务要求）：每 Provider 独立 CircuitBreaker（失败阈值→open→冷却→half-open 探测）。

密钥安全（方案 4.8）：密钥只经 SecretStore 存取，日志/导出经脱敏，不落明文。
"""
from __future__ import annotations

import asyncio
import json
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, AsyncIterator, Callable, Dict, List, Optional, Protocol, Tuple

from .errors import ProviderError, ValidationError
from .message import Message, TokenUsage
from .model_router import classify_error, ERROR_KINDS
from .network import NetworkClient, NetworkError, NetworkErrorKind, RequestSpec
from .observability import StructuredLogger

# ---------------------------------------------------------------------------
# 三层抽象：Provider / Model / Capability
# ---------------------------------------------------------------------------


class Capability(str, Enum):
    TEXT_GENERATION = "text_generation"
    STREAMING = "streaming"
    TOOL_CALLS = "tool_calls"
    VISION = "vision"
    EMBEDDINGS = "embeddings"
    AUDIO = "audio"


class ProviderKind(str, Enum):
    OPENAI_COMPATIBLE = "openai_compatible"
    LOCAL = "local"
    CUSTOM = "custom"


@dataclass
class ProviderSpec:
    provider_id: str
    kind: str = ProviderKind.OPENAI_COMPATIBLE.value
    base_url: str = ""
    #: SecretStore 中的键引用（不是明文密钥本身）
    auth_ref: str = ""
    auth_type: str = "api_key"  # api_key / oauth / none
    capabilities: List[str] = field(default_factory=list)
    config: Dict[str, Any] = field(default_factory=dict)  # timeout/retries/rate_limit...
    priority: int = 0          # 大者先
    enabled: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return {
            "provider_id": self.provider_id, "kind": self.kind, "base_url": self.base_url,
            "auth_ref": self.auth_ref, "auth_type": self.auth_type,
            "capabilities": self.capabilities, "config": self.config,
            "priority": self.priority, "enabled": self.enabled,
        }


@dataclass
class ModelSpec:
    model_id: str
    provider_id: str
    display_name: str = ""
    capabilities: List[str] = field(default_factory=lambda: [Capability.TEXT_GENERATION.value])
    context_window: int = 0
    max_output_tokens: int = 0
    #: 每 1K token 价格（成本记录用，USD 或任意货币单位，仅作记录）
    pricing: Dict[str, float] = field(default_factory=dict)  # {"input": x, "output": y}
    aliases: List[str] = field(default_factory=list)
    config: Dict[str, Any] = field(default_factory=dict)
    enabled: bool = True

    def has_capability(self, capability: str) -> bool:
        return capability in self.capabilities or capability in self.aliases

    def resolve_alias(self, model_id: str) -> str:
        return self.aliases[0] if self.aliases and model_id in self.aliases else model_id

    def to_dict(self) -> Dict[str, Any]:
        return {
            "model_id": self.model_id, "provider_id": self.provider_id,
            "display_name": self.display_name, "capabilities": self.capabilities,
            "context_window": self.context_window, "max_output_tokens": self.max_output_tokens,
            "pricing": self.pricing, "aliases": self.aliases, "config": self.config,
            "enabled": self.enabled,
        }


# ---------------------------------------------------------------------------
# 密钥存取（方案 4.8：iOS Keychain / 桌面安全存储可注入；日志不落明文）
# ---------------------------------------------------------------------------


class SecretStore(Protocol):
    def get(self, ref: str) -> Optional[str]: ...
    def set(self, ref: str, secret: str) -> None: ...
    def delete(self, ref: str) -> bool: ...


class InMemorySecretStore:
    """默认内存 SecretStore（repr 脱敏）；平台适配层注入 Keychain/安全存储实现。"""

    def __init__(self) -> None:
        self._secrets: Dict[str, str] = {}

    def get(self, ref: str) -> Optional[str]:
        return self._secrets.get(ref)

    def set(self, ref: str, secret: str) -> None:
        self._secrets[ref] = secret

    def delete(self, ref: str) -> bool:
        return self._secrets.pop(ref, None) is not None

    def __repr__(self) -> str:  # 防止误打印泄漏
        return f"InMemorySecretStore(refs={sorted(self._secrets.keys())})"


# ---------------------------------------------------------------------------
# 熔断器（任务要求：熔断）
# ---------------------------------------------------------------------------


class CircuitState(str, Enum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


@dataclass
class CircuitBreaker:
    failure_threshold: int = 3
    cooldown_s: float = 30.0
    state: CircuitState = CircuitState.CLOSED
    consecutive_failures: int = 0
    opened_at: float = 0.0
    total_trips: int = 0
    last_error: str = ""

    def allow(self) -> bool:
        if self.state == CircuitState.CLOSED:
            return True
        if self.state == CircuitState.OPEN:
            if time.time() - self.opened_at >= self.cooldown_s:
                self.state = CircuitState.HALF_OPEN
                return True
            return False
        return True  # HALF_OPEN：放行探测请求

    def record_success(self) -> None:
        self.consecutive_failures = 0
        self.state = CircuitState.CLOSED

    def record_failure(self, error: str = "") -> None:
        self.consecutive_failures += 1
        self.last_error = error[:500]
        if self.state == CircuitState.HALF_OPEN or self.consecutive_failures >= self.failure_threshold:
            self.state = CircuitState.OPEN
            self.opened_at = time.time()
            self.total_trips += 1

    def snapshot(self) -> Dict[str, Any]:
        return {
            "state": self.state.value, "consecutive_failures": self.consecutive_failures,
            "opened_at": self.opened_at, "total_trips": self.total_trips, "last_error": self.last_error,
        }


# ---------------------------------------------------------------------------
# 速率限制（方案 4.8：速率限制和配额处理）
# ---------------------------------------------------------------------------


class TokenBucket:
    def __init__(self, capacity: float, refill_per_s: float) -> None:
        self.capacity = capacity
        self.refill_per_s = refill_per_s
        self._tokens = capacity
        self._updated = time.time()
        self._lock = asyncio.Lock()

    async def acquire(self, tokens: float = 1.0, timeout: float = 5.0) -> bool:
        deadline = time.time() + timeout
        async with self._lock:
            while True:
                now = time.time()
                self._tokens = min(self.capacity, self._tokens + (now - self._updated) * self.refill_per_s)
                self._updated = now
                if self._tokens >= tokens:
                    self._tokens -= tokens
                    return True
                wait = (tokens - self._tokens) / self.refill_per_s if self.refill_per_s > 0 else deadline - time.time()
                if time.time() + wait > deadline:
                    return False
                await asyncio.sleep(min(wait, 0.2))


# ---------------------------------------------------------------------------
# 用量与成本记录
# ---------------------------------------------------------------------------


@dataclass
class UsageRecord:
    request_id: str
    provider_id: str
    model_id: str
    ok: bool
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost: float = 0.0
    latency_ms: float = 0.0
    error_kind: str = ""
    error: str = ""
    ts: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "request_id": self.request_id, "provider_id": self.provider_id, "model_id": self.model_id,
            "ok": self.ok, "prompt_tokens": self.prompt_tokens, "completion_tokens": self.completion_tokens,
            "cost": self.cost, "latency_ms": self.latency_ms, "error_kind": self.error_kind,
            "error": self.error[:500], "ts": self.ts,
        }


@dataclass
class ProviderResponse:
    text: str = ""
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)
    finish_reason: str = ""
    usage: TokenUsage = field(default_factory=TokenUsage)
    model: str = ""
    provider_id: str = ""
    latency_ms: float = 0.0
    raw: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ChatRequest:
    messages: List[Dict[str, Any]] = field(default_factory=list)
    model: str = ""
    capability: str = Capability.TEXT_GENERATION.value
    temperature: Optional[float] = None
    max_tokens: Optional[int] = None
    tools: Optional[List[Dict[str, Any]]] = None
    stream: bool = False
    timeout: Optional[float] = None
    cancellation: Optional[Any] = None  # CancellationToken 或兼容对象

    @classmethod
    def from_messages(cls, messages: List[Message], **kw: Any) -> "ChatRequest":
        """从统一消息模型（4.3）构建请求——Provider 不得绕过统一消息接口（方案 2.3）。"""
        return cls(messages=[m.to_dict() for m in messages], **kw)


# ---------------------------------------------------------------------------
# Provider 适配协议
# ---------------------------------------------------------------------------


class ChatProvider(Protocol):
    provider_id: str

    async def chat(self, request: ChatRequest, *, api_key: Optional[str],
                   timeout: float, trace_id: str) -> ProviderResponse: ...

    def close(self) -> None: ...


class LocalModelProvider:
    """本地模型 Provider 扩展接口（方案 4.8）：实现 chat() 即可注册。"""

    provider_id = "local"

    async def chat(self, request: ChatRequest, *, api_key: Optional[str],
                   timeout: float, trace_id: str) -> ProviderResponse:  # pragma: no cover
        raise NotImplementedError


class OpenAICompatibleProvider:
    """自定义 OpenAI-compatible endpoint（方案 4.8）：chat/completions + SSE 流式。"""

    def __init__(self, provider_id: str, base_url: str, *, network: NetworkClient,
                 extra_headers: Optional[Dict[str, str]] = None) -> None:
        self.provider_id = provider_id
        self.base_url = base_url.rstrip("/")
        self.network = network
        self.extra_headers = extra_headers or {}

    async def chat(self, request: ChatRequest, *, api_key: Optional[str],
                   timeout: float, trace_id: str) -> ProviderResponse:
        payload: Dict[str, Any] = {"model": request.model, "messages": request.messages, "stream": False}
        if request.temperature is not None:
            payload["temperature"] = request.temperature
        if request.max_tokens is not None:
            payload["max_tokens"] = request.max_tokens
        if request.tools:
            payload["tools"] = request.tools
        headers = dict(self.extra_headers)
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        started = time.time()
        resp = await self.network.request(
            "POST", f"{self.base_url}/chat/completions",
            headers=headers, json_body=payload, timeout=timeout, trace_id=trace_id, retries=0,
            cancellation=request.cancellation,
        )
        data = resp.json()
        return self._parse(data, started)

    async def stream(self, request: ChatRequest, *, api_key: Optional[str],
                     timeout: float, trace_id: str) -> AsyncIterator[str]:
        payload: Dict[str, Any] = {"model": request.model, "messages": request.messages, "stream": True}
        if request.temperature is not None:
            payload["temperature"] = request.temperature
        if request.max_tokens is not None:
            payload["max_tokens"] = request.max_tokens
        headers = dict(self.extra_headers)
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        headers["Accept"] = "text/event-stream"
        spec = RequestSpec(method="POST", url=f"{self.base_url}/chat/completions",
                           headers=headers, body=json.dumps(payload).encode(),
                           timeout=timeout, trace_id=trace_id, stream=True)
        async for chunk in self.network.stream("POST", spec.url, headers=headers,
                                               body=spec.body, timeout=timeout):
            for line in chunk.decode(errors="replace").splitlines():
                line = line.strip()
                if line.startswith("data:"):
                    data = line[5:].strip()
                    if data and data != "[DONE]":
                        yield data

    def _parse(self, data: Dict[str, Any], started: float) -> ProviderResponse:
        choice = (data.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        usage_raw = data.get("usage") or {}
        usage = TokenUsage(
            prompt_tokens=int(usage_raw.get("prompt_tokens", 0) or 0),
            completion_tokens=int(usage_raw.get("completion_tokens", 0) or 0),
            total_tokens=int(usage_raw.get("total_tokens", 0) or 0),
            cached_tokens=int((usage_raw.get("prompt_tokens_details") or {}).get("cached_tokens", 0) or 0),
            model=data.get("model", ""),
        )
        return ProviderResponse(
            text=message.get("content") or "",
            tool_calls=message.get("tool_calls") or [],
            finish_reason=choice.get("finish_reason", ""),
            usage=usage,
            model=data.get("model", ""),
            provider_id=self.provider_id,
            latency_ms=(time.time() - started) * 1000,
            raw=data,
        )

    def close(self) -> None:
        pass


# ---------------------------------------------------------------------------
# Provider Hub
# ---------------------------------------------------------------------------


class ProviderHub:
    def __init__(
        self,
        *,
        network: Optional[NetworkClient] = None,
        secrets: Optional[SecretStore] = None,
        logger: Optional[StructuredLogger] = None,
        usage_ring: int = 500,
    ) -> None:
        self.network = network or NetworkClient()
        self.secrets: SecretStore = secrets or InMemorySecretStore()
        self.logger = logger
        self._providers: Dict[str, ProviderSpec] = {}
        self._models: Dict[str, ModelSpec] = {}
        self._adapters: Dict[str, ChatProvider] = {}
        self._breakers: Dict[str, CircuitBreaker] = {}
        self._buckets: Dict[str, TokenBucket] = {}
        self._usage: List[UsageRecord] = []
        self._usage_ring = usage_ring
        self._default_provider_for: Dict[str, str] = {}  # capability → provider_id

    # -- 注册 ---------------------------------------------------------------------------

    def register_provider(self, spec: ProviderSpec, *, adapter: Optional[ChatProvider] = None) -> None:
        if not spec.provider_id:
            raise ValidationError("provider_id required", module="provider_hub")
        self._providers[spec.provider_id] = spec
        if adapter is not None:
            self._adapters[spec.provider_id] = adapter
        cfg = spec.config or {}
        self._breakers[spec.provider_id] = CircuitBreaker(
            failure_threshold=int(cfg.get("circuit_failure_threshold", 3)),
            cooldown_s=float(cfg.get("circuit_cooldown_s", 30.0)),
        )
        if "rate_limit_capacity" in cfg:
            self._buckets[spec.provider_id] = TokenBucket(
                capacity=float(cfg["rate_limit_capacity"]),
                refill_per_s=float(cfg.get("rate_limit_refill_per_s", 1.0)),
            )
        if spec.capabilities:
            for cap in spec.capabilities:
                self._default_provider_for.setdefault(cap, spec.provider_id)
        if self.logger:
            self.logger.info("provider_hub", "provider registered", provider_id=spec.provider_id,
                             kind=spec.kind, base_url=spec.base_url)

    def register_model(self, spec: ModelSpec) -> None:
        if spec.provider_id not in self._providers:
            raise ValidationError(f"unknown provider: {spec.provider_id}", module="provider_hub")
        self._models[spec.model_id] = spec
        if self.logger:
            self.logger.info("provider_hub", "model registered", model_id=spec.model_id,
                             provider_id=spec.provider_id, capabilities=spec.capabilities)

    def register_local_provider(self, provider_id: str, impl: LocalModelProvider, *,
                                models: Optional[List[ModelSpec]] = None) -> None:
        """本地模型扩展接口：任何实现 chat() 协议的对象都可注册（方案 4.8）。"""
        spec = ProviderSpec(provider_id=provider_id, kind=ProviderKind.LOCAL.value, auth_type="none")
        self.register_provider(spec, adapter=impl)  # type: ignore[arg-type]
        for m in models or []:
            m.provider_id = provider_id
            self.register_model(m)

    # -- 查询 ---------------------------------------------------------------------------

    def providers(self) -> List[Dict[str, Any]]:
        out = []
        for pid, spec in self._providers.items():
            d = spec.to_dict()
            d["circuit"] = self._breakers[pid].snapshot() if pid in self._breakers else {}
            out.append(d)
        return out

    def models(self) -> List[Dict[str, Any]]:
        return [m.to_dict() for m in self._models.values()]

    def models_for(self, capability: str) -> List[ModelSpec]:
        """按能力筛模型，按 Provider priority/熔断状态排序（路由候选）。"""
        candidates = [m for m in self._models.values() if m.enabled and m.has_capability(capability)]
        def sort_key(m: ModelSpec) -> Tuple[int, int, str]:
            p = self._providers.get(m.provider_id)
            breaker = self._breakers.get(m.provider_id)
            circuit_rank = 0 if (breaker and breaker.state == CircuitState.CLOSED) else (
                1 if (breaker and breaker.state == CircuitState.HALF_OPEN) else 2)
            return (circuit_rank, -(p.priority if p else 0), m.provider_id)
        return sorted(candidates, key=sort_key)

    def get_model(self, model_id: str) -> Optional[ModelSpec]:
        for m in self._models.values():
            if m.model_id == model_id or model_id in m.aliases:
                return m
        return None

    # -- 路由 + 调用（fallback/熔断/限速/重试/取消） ----------------------------------------

    async def complete(self, request: ChatRequest) -> ProviderResponse:
        model = self._resolve_model(request)
        candidates = self._candidates_for(model, request.capability)
        if not candidates:
            raise ProviderError(
                f"no available provider/model for capability '{request.capability}' (model={request.model!r})",
                module="provider_hub",
                suggestions=["register_provider/register_model 后重试", "检查能力声明与熔断状态"],
            )
        attempts: List[Dict[str, Any]] = []
        last_error: Optional[BaseException] = None
        for spec, ms in self._candidates_for(model, request.capability):
            if request.cancellation is not None and getattr(request.cancellation, "cancelled", False):
                raise ProviderError("request cancelled", module="provider_hub", kind="cancelled")
            breaker = self._breakers[spec.provider_id]
            if not breaker.allow():
                attempts.append({"provider_id": spec.provider_id, "skipped": "circuit_open"})
                continue
            bucket = self._buckets.get(spec.provider_id)
            if bucket is not None:
                acquired = await bucket.acquire(1.0, timeout=float(spec.config.get("rate_limit_timeout", 5.0)))
                if not acquired:
                    attempts.append({"provider_id": spec.provider_id, "skipped": "rate_limited"})
                    last_error = ProviderError("rate limit exceeded", module="provider_hub", kind="quota_exceeded")
                    continue
            response = await self._call_with_retry(spec, ms, request, attempts)
            if response is not None:
                return response
        raise ProviderError(
            f"all providers failed for model '{model.model_id}': " + "; ".join(
                f"{a.get('provider_id', '?')}:{a.get('error', a.get('skipped', '?'))}" for a in attempts[-4:]),
            module="provider_hub",
            details={"attempts": attempts, "model_id": model.model_id},
            suggestions=["查看熔断状态 providers()", "检查 API Key/配额", "配置备用 Provider"],
        )

    async def stream(self, request: ChatRequest) -> AsyncIterator[str]:
        """流式输出（方案 4.8：流式响应）；按候选顺序尝试首个支持流式的可用 Provider。"""
        request.stream = True
        model = self._resolve_model(request)
        candidates = self._candidates_for(model, request.capability)
        for spec, ms in candidates:
            breaker = self._breakers[spec.provider_id]
            if not breaker.allow():
                continue
            adapter = self._adapters.get(spec.provider_id)
            stream_fn = getattr(adapter, "stream", None)
            if stream_fn is None:
                continue
            api_key = self._api_key_for(spec)
            trace_id = uuid.uuid4().hex
            try:
                async for chunk in stream_fn(request, api_key=api_key,
                                             timeout=float(spec.config.get("timeout", 60.0)),
                                             trace_id=trace_id):
                    yield chunk
                breaker.record_success()
                return
            except Exception as exc:
                breaker.record_failure(str(exc))
                continue
        raise ProviderError("no streaming provider available", module="provider_hub",
                            suggestions=["确认 Provider 声明 streaming 能力且熔断未打开"])

    async def _call_with_retry(
        self, spec: ProviderSpec, model: ModelSpec, request: ChatRequest,
        attempts: List[Dict[str, Any]],
    ) -> Optional[ProviderResponse]:
        adapter = self._adapters.get(spec.provider_id)
        if adapter is None:
            attempts.append({"provider_id": spec.provider_id, "error": "no_adapter"})
            return None
        cfg = spec.config or {}
        max_retries = int(cfg.get("retries", 1))
        timeout = float(request.timeout or cfg.get("timeout", 60.0))
        api_key = self._api_key_for(spec)
        trace_id = uuid.uuid4().hex
        last_kind = ""
        for attempt in range(1, max_retries + 2):
            if request.cancellation is not None and getattr(request.cancellation, "cancelled", False):
                raise ProviderError("request cancelled", module="provider_hub", kind="cancelled")
            started = time.time()
            try:
                response = await asyncio.wait_for(
                    adapter.chat(request, api_key=api_key, timeout=timeout, trace_id=trace_id),
                    timeout=timeout + 5.0,
                )
                response.provider_id = spec.provider_id
                response.model = response.model or model.model_id
                self._breakers[spec.provider_id].record_success()
                self._record_usage(model, response, ok=True, latency_ms=(time.time() - started) * 1000)
                if self.logger:
                    self.logger.info("provider_hub", "completion ok", provider_id=spec.provider_id,
                                     model_id=model.model_id, latency_ms=round(response.latency_ms, 1),
                                     prompt_tokens=response.usage.prompt_tokens,
                                     completion_tokens=response.usage.completion_tokens)
                return response
            except asyncio.CancelledError:
                raise
            except asyncio.TimeoutError:
                last_kind = "timeout"
                error_text = f"timeout after {timeout}s"
            except Exception as exc:
                last_kind = classify_error(exc)
                error_text = f"{type(exc).__name__}: {exc}"
            self._breakers[spec.provider_id].record_failure(error_text)
            attempts.append({"provider_id": spec.provider_id, "attempt": attempt,
                             "error_kind": last_kind, "error": error_text[:300]})
            if self.logger:
                self.logger.warning("provider_hub", "provider call failed", provider_id=spec.provider_id,
                                    model_id=model.model_id, attempt=attempt, kind=last_kind,
                                    error=error_text[:300])
            # 配额类错误不重试本 provider，直接故障转移
            if last_kind in ("quota_exceeded", "capability_not_supported"):
                break
            if attempt <= max_retries:
                await asyncio.sleep(min(0.5 * (2 ** (attempt - 1)), 5.0))
        self._record_usage(model, None, ok=False, error_kind=last_kind, error=error_text,
                            latency_ms=(time.time() - started) * 1000)
        return None

    def _resolve_model(self, request: ChatRequest) -> ModelSpec:
        if request.model:
            model = self.get_model(request.model)
            if model is None:
                raise ProviderError(f"unknown model: {request.model}", module="provider_hub",
                                    suggestions=["register_model 注册后重试", "检查模型 ID/别名"])
            return model
        candidates = self.models_for(request.capability)
        if not candidates:
            raise ProviderError(f"no model registered for capability '{request.capability}'",
                                module="provider_hub")
        return candidates[0]

    def _candidates_for(self, model: ModelSpec, capability: str) -> List[Tuple[ProviderSpec, ModelSpec]]:
        """候选链：模型自身 Provider 优先，故障转移时按优先级尝试其他同能力模型。"""
        out: List[Tuple[ProviderSpec, ModelSpec]] = []
        seen_models = set()
        spec = self._providers.get(model.provider_id)
        if spec is not None and spec.enabled:
            out.append((spec, model))
            seen_models.add(model.model_id)
        for m in self.models_for(capability):
            if m.model_id in seen_models:
                continue
            p = self._providers.get(m.provider_id)
            if p is None or not p.enabled:
                continue
            out.append((p, m))
            seen_models.add(m.model_id)
        return out

    def _api_key_for(self, spec: ProviderSpec) -> Optional[str]:
        if spec.auth_type == "none" or not spec.auth_ref:
            return None
        return self.secrets.get(spec.auth_ref)

    # -- 用量与成本 ------------------------------------------------------------------------

    def _record_usage(self, model: ModelSpec, response: Optional[ProviderResponse], *, ok: bool,
                      latency_ms: float = 0.0, error_kind: str = "", error: str = "") -> None:
        prompt = response.usage.prompt_tokens if response else 0
        completion = response.usage.completion_tokens if response else 0
        cost = (prompt / 1000.0) * float(model.pricing.get("input", 0.0)) + \
               (completion / 1000.0) * float(model.pricing.get("output", 0.0))
        rec = UsageRecord(
            request_id=uuid.uuid4().hex[:16],
            provider_id=model.provider_id, model_id=model.model_id, ok=ok,
            prompt_tokens=prompt, completion_tokens=completion, cost=cost,
            latency_ms=latency_ms, error_kind=error_kind, error=error,
        )
        self._usage.append(rec)
        if len(self._usage) > self._usage_ring:
            del self._usage[: len(self._usage) - self._usage_ring]

    def usage_records(self, limit: int = 100) -> List[Dict[str, Any]]:
        return [u.to_dict() for u in self._usage[-limit:]]

    def usage_stats(self) -> Dict[str, Any]:
        ok = [u for u in self._usage if u.ok]
        per_model: Dict[str, Dict[str, float]] = {}
        for u in self._usage:
            d = per_model.setdefault(u.model_id, {"requests": 0, "ok": 0, "prompt_tokens": 0,
                                                  "completion_tokens": 0, "cost": 0.0, "latency_ms_sum": 0.0})
            d["requests"] += 1
            d["ok"] += 1 if u.ok else 0
            d["prompt_tokens"] += u.prompt_tokens
            d["completion_tokens"] += u.completion_tokens
            d["cost"] += u.cost
            d["latency_ms_sum"] += u.latency_ms
        return {
            "total": len(self._usage),
            "ok": len(ok),
            "failed": len(self._usage) - len(ok),
            "total_cost": sum(u.cost for u in self._usage),
            "per_model": per_model,
            "circuits": {pid: b.snapshot() for pid, b in self._breakers.items()},
        }

    def close(self) -> None:
        for adapter in self._adapters.values():
            try:
                adapter.close()
            except Exception:
                pass


__all__ = [
    "ProviderHub", "ProviderSpec", "ModelSpec", "Capability", "ProviderKind",
    "ChatRequest", "ProviderResponse", "UsageRecord", "ChatProvider", "LocalModelProvider",
    "OpenAICompatibleProvider", "SecretStore", "InMemorySecretStore",
    "CircuitBreaker", "CircuitState", "TokenBucket",
]