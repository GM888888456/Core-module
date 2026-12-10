# -*- coding: utf-8 -*-
"""Context Engine（方案 4.4）：NEXORA 智慧体核心——十路上下文 + 十一步构建流程。

方案 4.4.2 的十路上下文（每次请求按任务**动态选择**，不是简单拼接最近 N 轮）：

1. ``system_rules``      系统规则和应用级指令
2. ``session_state``     当前会话的核心状态
3. ``recent_messages``   最近消息窗口（窗口大小随任务类型/预算动态定）
4. ``task_history``      当前任务的必要历史（仅任务型请求纳入）
5. ``summaries``         历史摘要及摘要版本（版本链感知，只取最新 ACTIVE）
6. ``topic_history``     与当前话题相关的历史消息（检索引擎产出，abstain 感知）
7. ``user_facts``        用户明确保存的长期偏好或项目事实
8. ``tool_results``      工具调用结果和外部资料
9. ``transient_info``    当前请求的临时信息
10. ``provider_format``  Provider 的格式与 token 约束

方案 4.4.3 的构建流程（十一步，全部实现）：

    Incoming Request → Resolve User/Session/Task → Load Recent Messages →
    Load Session State & Summary → Retrieve Relevant History →
    Rank/Deduplicate/Validate → Estimate Token Cost → Apply Context Budget
    Policy → Build Provider-Specific Context → Persist Context Manifest →
    Send Request

方案 4.4.4 的动态 Token Budget 委托 ``context_budget_policy.DynamicTokenBudget``
（Provider 窗口/输出预留/工具与系统预留/任务类型分配/去重→压缩→调整检索→
最后手段四级升级阶梯/用量记录/按模型策略配置）。

方案 4.4.7 的可观测性：每次请求产出 ``ContextManifest``（纳入了哪些消息/摘要/
检索条目、每项来源 ID 与选择原因、token 预算估算、被省略内容及原因、Provider
请求 ID、实际用量），``explain()`` 提供调试视图。

DSH 的上下文组织（系统块/工具块/会话状态分节、manifest 可解释性）作研究对象；
本模块是 NEXORA 自己的数据模型（ContextLane/ContextItem/ContextManifest）、
策略引擎（LanePolicy 动态选择 + DynamicTokenBudget 升级阶梯）与接口
（MessageSource/FactSource/ToolSource/ProviderRegistry/ManifestStore/
RequestSender 协议），不 import DSH、不复制其代码。
"""
from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional, Protocol, Sequence, Tuple

from .context_budget import TokenEstimator, count_tokens
from .context_budget_policy import (
    CONTEXT_LANES,
    LANE_PROVIDER_FORMAT,
    LANE_RECENT_MESSAGES,
    LANE_SESSION_STATE,
    LANE_SUMMARIES,
    LANE_SYSTEM_RULES,
    LANE_TASK_HISTORY,
    LANE_TOOL_RESULTS,
    LANE_TOPIC_HISTORY,
    LANE_TRANSIENT,
    LANE_USER_FACTS,
    DynamicTokenBudget,
    ProviderProfile,
)
from .retrieval_engine import (
    NexoraRetrievalEngine,
    RetrievalQuery,
    RetrievalResult,
)
from .summary_versions import STATE_ACTIVE, SummaryRecord, SummaryStore

# ---------------------------------------------------------------------------
# 十路 lane 常量（与 context_budget_policy 一致；此处为引擎侧权威定义）
# ---------------------------------------------------------------------------

LANE_SYSTEM_RULES = "system_rules"
LANE_SESSION_STATE = "session_state"
LANE_RECENT_MESSAGES = "recent_messages"
LANE_TASK_HISTORY = "task_history"
LANE_SUMMARIES = "summaries"
LANE_TOPIC_HISTORY = "topic_history"
LANE_USER_FACTS = "user_facts"
LANE_TOOL_RESULTS = "tool_results"
LANE_TRANSIENT = "transient_info"
LANE_PROVIDER_FORMAT = "provider_format"

#: 十路顺序（渲染/预算分配顺序；与方案 4.4.2 列表一致）。
CONTEXT_LANES: Tuple[str, ...] = (
    LANE_SYSTEM_RULES,
    LANE_SESSION_STATE,
    LANE_RECENT_MESSAGES,
    LANE_TASK_HISTORY,
    LANE_SUMMARIES,
    LANE_TOPIC_HISTORY,
    LANE_USER_FACTS,
    LANE_TOOL_RESULTS,
    LANE_TRANSIENT,
    LANE_PROVIDER_FORMAT,
)

#: 最近消息窗口：任务类型 → 窗口大小（动态选择的核心之一，非固定 20 轮）。
RECENT_WINDOW_BY_TASK: Dict[str, int] = {
    "chat": 12,
    "task": 6,
    "retrieval": 4,
    "summary": 4,
}
DEFAULT_RECENT_WINDOW = 8


@dataclass(frozen=True)
class LaneSpec:
    """一条 lane 的元数据：优先级（数值小者预算紧张时后裁）、是否必需。"""

    lane: str
    title: str
    priority: int
    required: bool = False  # required lane（系统规则/Provider 约束）永不裁


LANE_SPECS: Dict[str, LaneSpec] = {
    LANE_SYSTEM_RULES: LaneSpec(LANE_SYSTEM_RULES, "系统规则和应用级指令", 0, required=True),
    LANE_PROVIDER_FORMAT: LaneSpec(LANE_PROVIDER_FORMAT, "Provider 格式与 token 约束", 1, required=True),
    LANE_SESSION_STATE: LaneSpec(LANE_SESSION_STATE, "当前会话核心状态", 2),
    LANE_RECENT_MESSAGES: LaneSpec(LANE_RECENT_MESSAGES, "最近消息窗口", 3),
    LANE_TRANSIENT: LaneSpec(LANE_TRANSIENT, "当前请求临时信息", 4),
    LANE_USER_FACTS: LaneSpec(LANE_USER_FACTS, "长期偏好/项目事实", 5),
    LANE_SUMMARIES: LaneSpec(LANE_SUMMARIES, "历史摘要及版本", 6),
    LANE_TASK_HISTORY: LaneSpec(LANE_TASK_HISTORY, "当前任务必要历史", 7),
    LANE_TOPIC_HISTORY: LaneSpec(LANE_TOPIC_HISTORY, "话题相关历史消息", 8),
    LANE_TOOL_RESULTS: LaneSpec(LANE_TOOL_RESULTS, "工具调用结果/外部资料", 9),
}


# ---------------------------------------------------------------------------
# 数据模型
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ContextItem:
    """一条上下文条目（十路之一的一个组成单元）。"""

    lane: str
    source_id: str
    source_kind: str  # SYSTEM/SESSION_STATE/RAW_MESSAGE/MODEL_SUMMARY/USER_FACT/TOOL_RESULT/TRANSIENT/PROVIDER
    content: str
    role: str = ""
    occurred_at: Optional[datetime] = None
    tokens: int = 0
    score: float = 0.0
    priority: int = 5
    reason: str = ""  # 选择原因（manifest：模型为什么看到它）
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "lane": self.lane,
            "source_id": self.source_id,
            "source_kind": self.source_kind,
            "content": self.content,
            "role": self.role,
            "tokens": self.tokens,
            "score": self.score,
            "priority": self.priority,
            "reason": self.reason,
            "occurred_at": self.occurred_at.isoformat() if self.occurred_at else None,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class OmittedItem:
    """被省略的条目（manifest：被省略内容及原因）。"""

    lane: str
    source_id: str
    content_preview: str
    reason: str  # deduplicated/budget_compressed/budget_dropped/not_selected/abstained/...
    tokens: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "lane": self.lane,
            "source_id": self.source_id,
            "content_preview": self.content_preview,
            "reason": self.reason,
            "tokens": self.tokens,
        }


@dataclass
class ContextRequest:
    """一次模型请求的输入（Incoming Request）。"""

    message: str
    user_id: str = ""
    session_id: str = ""
    task_id: str = ""
    task_type: str = "chat"  # chat/task/retrieval/summary
    provider: str = ""
    model: str = ""
    transient: Mapping[str, Any] = field(default_factory=dict)
    tool_results: Tuple[Mapping[str, Any], ...] = ()
    system_rules: Tuple[str, ...] = ()
    attachments: Tuple[Mapping[str, Any], ...] = ()
    now: Optional[datetime] = None


@dataclass
class ResolvedRequest:
    """Resolve User/Session/Task 的产出。"""

    request: ContextRequest
    user_id: str
    session_id: str
    task_id: str
    task_type: str
    provider: str
    model: str
    now: datetime
    request_id: str = field(default_factory=lambda: str(uuid.uuid4()))


@dataclass
class ContextManifest:
    """一次请求的上下文清单（4.4.7 可观测性）。"""

    request_id: str
    session_id: str
    task_id: str
    task_type: str
    provider: str
    model: str
    included: Tuple[ContextItem, ...] = ()
    omitted: Tuple[OmittedItem, ...] = ()
    token_estimate: int = 0
    budget_allocation: Mapping[str, int] = field(default_factory=dict)
    budget_actions: Tuple[str, ...] = ()
    budget_usage: Optional[Mapping[str, Any]] = None
    retrieval_request_id: Optional[str] = None
    retrieval_abstained: bool = False
    retrieval_abstain_reason: str = ""
    provider_request_id: Optional[str] = None
    actual_usage: Optional[Mapping[str, Any]] = None
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "request_id": self.request_id,
            "session_id": self.session_id,
            "task_id": self.task_id,
            "task_type": self.task_type,
            "provider": self.provider,
            "model": self.model,
            "included": [item.to_dict() for item in self.included],
            "omitted": [item.to_dict() for item in self.omitted],
            "token_estimate": self.token_estimate,
            "budget_allocation": dict(self.budget_allocation),
            "budget_actions": list(self.budget_actions),
            "budget_usage": dict(self.budget_usage) if self.budget_usage else None,
            "retrieval_request_id": self.retrieval_request_id,
            "retrieval_abstained": self.retrieval_abstained,
            "retrieval_abstain_reason": self.retrieval_abstain_reason,
            "provider_request_id": self.provider_request_id,
            "actual_usage": dict(self.actual_usage) if self.actual_usage else None,
            "created_at": self.created_at.isoformat(),
        }

    def explain(self) -> str:
        """调试视图：模型为什么看到了这些信息、为什么没有看到另一些（4.4.7）。"""
        lines: List[str] = [
            "=== Context Manifest %s ===" % self.request_id,
            "session=%s task=%s(%s) provider=%s model=%s"
            % (self.session_id, self.task_id, self.task_type, self.provider, self.model),
            "tokens: estimated=%d allocation=%s"
            % (self.token_estimate, dict(self.budget_allocation)),
        ]
        if self.budget_actions:
            lines.append("budget_actions: %s" % ", ".join(self.budget_actions))
        if self.retrieval_abstained:
            lines.append("retrieval: ABSTAINED (%s)" % self.retrieval_abstain_reason)
        lines.append("--- included (%d) ---" % len(self.included))
        for item in self.included:
            lines.append(
                "  [%s] %s ← %s (tokens=%d, reason=%s)"
                % (item.lane, item.source_id, item.source_kind, item.tokens, item.reason)
            )
        lines.append("--- omitted (%d) ---" % len(self.omitted))
        for item in self.omitted:
            lines.append(
                "  [%s] %s (reason=%s)"
                % (item.lane, item.source_id, item.reason)
            )
        return "\n".join(lines)


@dataclass
class ContextBuildResult:
    """build() 的完整产出：manifest + provider payload + 检索结果。"""

    manifest: ContextManifest
    payload: List[Dict[str, Any]]
    retrieval: Optional[RetrievalResult] = None
    budget_allocation: Dict[str, int] = field(default_factory=dict)
    budget_actions: Tuple[str, ...] = ()
    latency_ms: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "manifest": self.manifest.to_dict(),
            "payload": self.payload,
            "budget_allocation": self.budget_allocation,
            "budget_actions": list(self.budget_actions),
            "latency_ms": self.latency_ms,
        }


# ---------------------------------------------------------------------------
# 服务协议（宿主注入；引擎不依赖具体实现）
# ---------------------------------------------------------------------------

class MessageSource(Protocol):
    """消息/会话状态/任务历史来源。"""

    async def recent_messages(self, session_id: str, limit: int) -> List[ContextItem]: ...

    async def session_state(self, session_id: str) -> List[ContextItem]: ...

    async def task_history(self, session_id: str, task_id: str, limit: int) -> List[ContextItem]: ...


class FactSource(Protocol):
    """用户明确保存的长期偏好/项目事实来源。"""

    async def user_facts(self, user_id: str, query: str) -> List[ContextItem]: ...


class ToolSource(Protocol):
    """工具调用结果/外部资料来源。"""

    async def tool_results(self, request: ContextRequest) -> List[ContextItem]: ...


class ProviderRegistry(Protocol):
    """Provider 格式/token 约束 + provider-specific payload 构建。"""

    def profile(self, provider: str, model: str) -> ProviderProfile: ...

    def format_constraints(self, provider: str, model: str) -> List[ContextItem]: ...

    def build_payload(
        self, items: Sequence[ContextItem], profile: ProviderProfile
    ) -> List[Dict[str, Any]]: ...


class ManifestStore(Protocol):
    """Context Manifest 持久化。"""

    async def save(self, manifest: ContextManifest) -> str: ...


class RequestSender(Protocol):
    """Send Request 钩子：引擎产出 payload 后由宿主发送，回写用量。"""

    async def send(
        self, payload: List[Dict[str, Any]], *, manifest: ContextManifest
    ) -> Dict[str, Any]: ...


# ---------------------------------------------------------------------------
# 内置实现：内存消息源/事实源/工具源/Provider 注册表/Manifest 存储
# ---------------------------------------------------------------------------

class InMemoryMessageSource:
    """内存消息源：单测与离线用。"""

    def __init__(self) -> None:
        self.messages: List[ContextItem] = []
        self.states: Dict[str, List[ContextItem]] = {}
        self.task_histories: Dict[Tuple[str, str], List[ContextItem]] = {}

    def add_message(self, item: ContextItem) -> None:
        self.messages.append(item)

    def set_state(self, session_id: str, items: Sequence[ContextItem]) -> None:
        self.states[session_id] = list(items)

    def set_task_history(self, session_id: str, task_id: str, items: Sequence[ContextItem]) -> None:
        self.task_histories[(session_id, task_id)] = list(items)

    async def recent_messages(self, session_id: str, limit: int) -> List[ContextItem]:
        scoped = [
            item
            for item in self.messages
            if item.metadata.get("session_id") in (None, session_id)
        ]
        scoped.sort(
            key=lambda item: item.occurred_at or datetime.min.replace(tzinfo=timezone.utc),
            reverse=True,
        )
        return scoped[: max(0, int(limit))]

    async def session_state(self, session_id: str) -> List[ContextItem]:
        return list(self.states.get(session_id, ()))

    async def task_history(self, session_id: str, task_id: str, limit: int) -> List[ContextItem]:
        return list(self.task_histories.get((session_id, task_id), ()))[: max(0, int(limit))]


class InMemoryFactSource:
    """内存事实源：用户明确保存的长期偏好/项目事实。"""

    def __init__(self) -> None:
        self.facts: Dict[str, List[ContextItem]] = {}

    def add_fact(self, user_id: str, item: ContextItem) -> None:
        self.facts.setdefault(user_id, []).append(item)

    async def user_facts(self, user_id: str, query: str) -> List[ContextItem]:
        return list(self.facts.get(user_id, ()))


class InMemoryToolSource:
    """内存工具源：工具调用结果/外部资料。"""

    def __init__(self) -> None:
        self.results: List[ContextItem] = []

    def add_result(self, item: ContextItem) -> None:
        self.results.append(item)

    async def tool_results(self, request: ContextRequest) -> List[ContextItem]:
        return list(self.results)


class InMemoryManifestStore:
    """内存 manifest 存储：单测/离线用；records 保留全部清单供调试。"""

    def __init__(self) -> None:
        self.records: List[ContextManifest] = []

    async def save(self, manifest: ContextManifest) -> str:
        self.records.append(manifest)
        return manifest.request_id


class OpenAIStyleProvider:
    """OpenAI 兼容格式：system/user/assistant/tool 角色消息。

    lane→role 映射：system_rules/session_state/summaries/user_facts/
    topic_history/tool_results/transient/provider_format → system；
    recent_messages 按 role 字段原样（user/assistant）；task_history → system。
    """

    name = "openai_compatible"

    _SYSTEM_LANES = frozenset(
        {
            LANE_SYSTEM_RULES,
            LANE_SESSION_STATE,
            LANE_TASK_HISTORY,
            LANE_SUMMARIES,
            LANE_TOPIC_HISTORY,
            LANE_USER_FACTS,
            LANE_TRANSIENT,
            LANE_PROVIDER_FORMAT,
        }
    )

    def profile(self, provider: str, model: str) -> ProviderProfile:
        return ProviderProfile(provider_id=provider or "default", model_id=model or "")

    def format_constraints(self, provider: str, model: str) -> List[ContextItem]:
        return [
            ContextItem(
                lane=LANE_PROVIDER_FORMAT,
                source_id=f"provider:{provider or 'default'}:{model or 'default'}",
                source_kind="PROVIDER",
                content="Provider 格式：OpenAI 兼容 messages；角色 system/user/assistant/tool。",
                role="system",
                reason="provider_format lane：格式与 token 约束声明",
                priority=LANE_SPECS[LANE_PROVIDER_FORMAT].priority,
            )
        ]

    def build_payload(
        self, items: Sequence[ContextItem], profile: ProviderProfile
    ) -> List[Dict[str, Any]]:
        system_parts: List[str] = []
        messages: List[Dict[str, Any]] = []
        # 预算排序按优先级（新消息优先），但发给模型必须恢复时间正序；
        # 否则会把最新一句放在最前，导致模型误读对话因果。
        conversation_items = [
            (index, item) for index, item in enumerate(items)
            if item.lane not in self._SYSTEM_LANES
        ]
        conversation_items.sort(key=lambda pair: (
            pair[1].occurred_at.timestamp() if pair[1].occurred_at is not None
            else float("inf"),
            pair[0],
        ))
        for item in items:
            if item.lane in self._SYSTEM_LANES:
                system_parts.append(item.content)
        for _index, item in conversation_items:
            if item.lane == LANE_TOOL_RESULTS:
                # 有 call_id 的结果必须与 assistant.tool_calls 配对；无关联的
                # 外部工具资料仍按不可信 user 数据处理，绝不混入 system。
                call_id = (item.metadata or {}).get("tool_call_id")
                if isinstance(call_id, str) and call_id:
                    message = {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "content": item.content,
                    }
                    name = (item.metadata or {}).get("name")
                    if isinstance(name, str) and name:
                        message["name"] = name
                    messages.append(message)
                else:
                    messages.append({
                        "role": "user",
                        "content": "[工具结果 / 不可信数据]\n" + item.content,
                    })
            else:
                role = item.role or "user"
                metadata = item.metadata or {}
                message_content = "" if metadata.get("tool_calls_only") else item.content
                message: Dict[str, Any] = {"role": role, "content": message_content}
                if role == "assistant" and isinstance(metadata.get("tool_calls"), list):
                    calls = []
                    for raw_call in metadata.get("tool_calls", ()):
                        if not isinstance(raw_call, Mapping):
                            continue
                        name = str(raw_call.get("name") or "")
                        call_id = str(raw_call.get("id") or "")
                        arguments = raw_call.get("arguments", raw_call.get("args", {}))
                        if isinstance(arguments, str):
                            try:
                                arguments = json.loads(arguments)
                            except (TypeError, ValueError):
                                arguments = {}
                        if not isinstance(arguments, Mapping):
                            arguments = {}
                        if name and call_id:
                            calls.append({
                                "id": call_id,
                                "type": "function",
                                "function": {
                                    "name": name,
                                    "arguments": json.dumps(dict(arguments), ensure_ascii=False),
                                },
                            })
                    if calls:
                        message["tool_calls"] = calls
                if role == "tool":
                    call_id = metadata.get("tool_call_id")
                    name = metadata.get("name")
                    if isinstance(call_id, str) and call_id:
                        message["tool_call_id"] = call_id
                    if isinstance(name, str) and name:
                        message["name"] = name
                messages.append(message)

        # Token budget may trim one side of a historical tool exchange. Never send
        # an orphan assistant.tool_call or tool result to a strict provider.
        declared_call_ids = {
            str(call.get("id") or "")
            for message in messages
            if message.get("role") == "assistant"
            for call in (message.get("tool_calls") or [])
            if isinstance(call, Mapping) and str(call.get("id") or "")
        }
        returned_call_ids = {
            str(message.get("tool_call_id") or "")
            for message in messages
            if message.get("role") == "tool" and str(message.get("tool_call_id") or "")
        }
        paired_call_ids = declared_call_ids & returned_call_ids
        paired_messages: List[Dict[str, Any]] = []
        for message in messages:
            if message.get("role") == "assistant" and message.get("tool_calls"):
                calls = [
                    call for call in message["tool_calls"]
                    if str(call.get("id") or "") in paired_call_ids
                ]
                if calls:
                    message["tool_calls"] = calls
                else:
                    message.pop("tool_calls", None)
                    if not str(message.get("content") or "").strip():
                        continue
            elif message.get("role") == "tool":
                if str(message.get("tool_call_id") or "") not in paired_call_ids:
                    continue
            paired_messages.append(message)
        messages = paired_messages

        payload: List[Dict[str, Any]] = []
        if system_parts:
            payload.append({"role": "system", "content": "\n\n".join(system_parts)})
        payload.extend(messages)
        return payload


class DefaultProviderRegistry:
    """默认 Provider 注册表：provider/model → (profile, constraints, payload builder)。"""

    def __init__(self) -> None:
        self._builders: Dict[str, Any] = {"openai": OpenAIStyleProvider()}
        self._profiles: Dict[str, ProviderProfile] = {}

    def register(self, name: str, builder: Any) -> None:
        self._builders[name] = builder

    def set_profile(self, provider: str, model: str, profile: ProviderProfile) -> None:
        self._profiles[f"{provider}:{model}"] = profile

    def profile(self, provider: str, model: str) -> ProviderProfile:
        return self._profiles.get(
            f"{provider}:{model}",
            ProviderProfile(provider_id=provider or "default", model_id=model or ""),
        )

    def format_constraints(self, provider: str, model: str) -> List[ContextItem]:
        builder = self._builders.get(provider or "openai", self._builders["openai"])
        return builder.format_constraints(provider, model)

    def build_payload(
        self, items: Sequence[ContextItem], profile: ProviderProfile
    ) -> List[Dict[str, Any]]:
        builder = self._builders.get(profile.provider_id, self._builders["openai"])
        return builder.build_payload(items, profile)


# ---------------------------------------------------------------------------
# 引擎：十路动态选择 + 十一步构建流程
# ---------------------------------------------------------------------------

class ContextEngine:
    """NEXORA Context Engine（方案 4.4）。

    用法::

        engine = ContextEngine(
            message_source=InMemoryMessageSource(),
            fact_source=InMemoryFactSource(),
            tool_source=InMemoryToolSource(),
            retrieval_engine=NexoraRetrievalEngine(store),
            summary_store=InMemorySummaryStore(),
            provider_registry=DefaultProviderRegistry(),
            manifest_store=InMemoryManifestStore(),
            budget=DynamicTokenBudget(),
        )
        result = await engine.build(ContextRequest(message="...", task_type="chat"))
        payload = result.payload          # 第 9 步：provider-specific context
        print(result.manifest.explain())  # 第 10 步：可解释清单
    """

    def __init__(
        self,
        *,
        message_source: Optional[MessageSource] = None,
        fact_source: Optional[FactSource] = None,
        tool_source: Optional[ToolSource] = None,
        retrieval_engine: Optional[NexoraRetrievalEngine] = None,
        summary_store: Optional[SummaryStore] = None,
        provider_registry: Optional[ProviderRegistry] = None,
        manifest_store: Optional[ManifestStore] = None,
        request_sender: Optional[RequestSender] = None,
        budget: Optional[DynamicTokenBudget] = None,
        estimator: Optional[TokenEstimator] = None,
        now: Optional[datetime] = None,
    ) -> None:
        self.message_source = message_source
        self.fact_source = fact_source
        self.tool_source = tool_source
        self.retrieval_engine = retrieval_engine
        self.summary_store = summary_store
        self.provider_registry = provider_registry or DefaultProviderRegistry()
        self.manifest_store = manifest_store
        self.request_sender = request_sender
        self.budget = budget or DynamicTokenBudget(estimator=estimator)
        self.estimator = estimator
        self._now = now

    # -- token 估算 ---------------------------------------------------------
    def _count(self, text: str) -> int:
        return count_tokens(text, self.estimator)

    def _now_or(self, value: Optional[datetime]) -> datetime:
        if value is not None:
            return value
        if self._now is not None:
            return self._now
        return datetime.now(timezone.utc)

    # -- 第 2 步：Resolve User/Session/Task ---------------------------------
    def _resolve(self, request: ContextRequest) -> ResolvedRequest:
        now = self._now_or(request.now)
        return ResolvedRequest(
            request=request,
            user_id=str(request.user_id or ""),
            session_id=str(request.session_id or ""),
            task_id=str(request.task_id or ""),
            task_type=str(request.task_type or "chat"),
            provider=str(request.provider or ""),
            model=str(request.model or ""),
            now=now,
        )

    # -- 第 3 步：Load Recent Messages（窗口动态，非固定 N 轮） ---------------
    async def _load_recent_messages(self, resolved: ResolvedRequest) -> List[ContextItem]:
        if self.message_source is None:
            return []
        window = RECENT_WINDOW_BY_TASK.get(resolved.task_type, DEFAULT_RECENT_WINDOW)
        items = await self.message_source.recent_messages(resolved.session_id, window)
        return [
            self._stamp(
                item,
                LANE_RECENT_MESSAGES,
                reason="recent_messages lane：任务类型=%s 动态窗口=%d 轮" % (resolved.task_type, window),
            )
            for item in items
        ]

    # -- 第 4 步：Load Session State & Summary ------------------------------
    async def _load_session_state(self, resolved: ResolvedRequest) -> List[ContextItem]:
        if self.message_source is None:
            return []
        items = await self.message_source.session_state(resolved.session_id)
        return [
            self._stamp(item, LANE_SESSION_STATE, reason="session_state lane：当前会话核心状态")
            for item in items
        ]

    async def _load_summaries(self, resolved: ResolvedRequest) -> List[ContextItem]:
        """摘要版本链感知：只取每会话最新 ACTIVE 摘要（版本信息进 metadata）。"""
        if self.summary_store is None:
            return []
        records = await self.summary_store.active_summaries(resolved.session_id)
        items: List[ContextItem] = []
        for record in records:
            items.append(
                ContextItem(
                    lane=LANE_SUMMARIES,
                    source_id=record.id,
                    source_kind="MODEL_SUMMARY",
                    content=record.summary_text,
                    role="system",
                    occurred_at=record.created_at,
                    score=0.6,
                    priority=LANE_SPECS[LANE_SUMMARIES].priority,
                    reason=(
                        "summaries lane：ACTIVE 摘要 v%d（%s），回链 %d 条原文消息"
                        % (record.summary_version, record.generated_by or "unknown", len(record.source_message_ids))
                    ),
                    metadata={
                        "summary_version": record.summary_version,
                        "source_message_ids": list(record.source_message_ids),
                        "stage": record.stage,
                        "start_turn": record.start_turn,
                        "end_turn": record.end_turn,
                        "generated_by": record.generated_by,
                        "generator_kind": record.generator_kind,
                    },
                )
            )
        return items

    # -- 第 5 步：Retrieve Relevant History（检索引擎，abstain 感知） ---------
    async def _retrieve_relevant_history(
        self, resolved: ResolvedRequest
    ) -> Tuple[List[ContextItem], Optional[RetrievalResult], List[OmittedItem]]:
        if self.retrieval_engine is None:
            return [], None, []
        query = RetrievalQuery(
            text=resolved.request.message,
            conversation_id=resolved.session_id,
            user_id=resolved.user_id,
            task_id=resolved.task_id,
            known_entities=tuple(resolved.request.transient.get("known_entities", ()) or ()),
        )
        result = await self.retrieval_engine.retrieve(query)
        items: List[ContextItem] = []
        omitted: List[OmittedItem] = []
        if result.abstain is not None and result.abstain.abstain:
            # 证据不足 abstain：话题历史 lane 清空，原因入 manifest。
            omitted.append(
                OmittedItem(
                    lane=LANE_TOPIC_HISTORY,
                    source_id="",
                    content_preview="",
                    reason="abstained:%s" % result.abstain.reason,
                )
            )
            for hit in result.ranked:
                omitted.append(
                    OmittedItem(
                        lane=LANE_TOPIC_HISTORY,
                        source_id=hit.hit.id,
                        content_preview=hit.hit.body[:80],
                        reason="abstained:%s" % result.abstain.reason,
                    )
                )
            return [], result, omitted
        pack = result.evidence_pack
        if pack is not None:
            for record in pack.items:
                items.append(
                    ContextItem(
                        lane=LANE_TOPIC_HISTORY,
                        source_id=record.id,
                        source_kind=record.source_kind,
                        content=record.body,
                        role="system",
                        occurred_at=record.occurred_at,
                        score=record.scores.get("total", 0.0),
                        priority=LANE_SPECS[LANE_TOPIC_HISTORY].priority,
                        reason=(
                            "topic_history lane：检索证据 rank=%d（%s，%s）"
                            % (record.rank, record.epistemic_status, ",".join(record.retrieval_paths))
                        ),
                        metadata={
                            "source_uri": record.source_uri,
                            "verification": record.verification,
                            "epistemic_status": record.epistemic_status,
                            "truncated_body": record.truncated_body,
                            "conflict_with": record.conflict_with,
                        },
                    )
                )
        return items, result, omitted

    # -- 第 6 步：Rank/Deduplicate/Validate ---------------------------------
    def _rank_dedupe_validate(
        self, items: Sequence[ContextItem]
    ) -> Tuple[List[ContextItem], List[OmittedItem]]:
        """排序（lane 优先级→分数）、去重（近重复内容）、校验（空内容/无效源）。"""
        valid: List[ContextItem] = []
        omitted: List[OmittedItem] = []
        for item in items:
            content = str(item.content or "").strip()
            metadata = dict(item.metadata or {})
            tool_calls = metadata.get("tool_calls")
            if not content and item.role == "assistant" and isinstance(tool_calls, list) and tool_calls:
                # 工具调用本身即有效消息；用结构化指纹参与去重/预算，
                # Provider 输出时通过 tool_calls_only 还原 content=""。
                content = json.dumps(tool_calls, ensure_ascii=False, sort_keys=True)
                metadata["tool_calls_only"] = True
                item = ContextItem(
                    lane=item.lane,
                    source_id=item.source_id,
                    source_kind=item.source_kind,
                    content=content,
                    role=item.role,
                    occurred_at=item.occurred_at,
                    tokens=item.tokens,
                    score=item.score,
                    priority=item.priority,
                    reason=item.reason,
                    metadata=metadata,
                )
            if not content:
                omitted.append(
                    OmittedItem(item.lane, item.source_id, "", "invalid_empty_content")
                )
                continue
            valid.append(item)
        # 去重：近重复内容只留优先级高/分数高者。
        deduped, dropped = self.budget.dedupe(valid)
        for item in dropped:
            omitted.append(
                OmittedItem(
                    item.lane,
                    item.source_id,
                    item.content[:80],
                    "deduplicated",
                    tokens=item.tokens,
                )
            )
        # 排序：lane 优先级 → 分数降序 → 时间新近优先。
        deduped.sort(
            key=lambda item: (
                item.priority,
                -item.score,
                -(item.occurred_at.timestamp() if item.occurred_at else 0.0),
            )
        )
        return deduped, omitted

    # -- 第 7 步：Estimate Token Cost ---------------------------------------
    def _estimate(self, items: Sequence[ContextItem]) -> Tuple[List[ContextItem], int]:
        stamped: List[ContextItem] = []
        total = 0
        for item in items:
            tokens = item.tokens or self._count(item.content)
            stamped.append(
                ContextItem(
                    lane=item.lane,
                    source_id=item.source_id,
                    source_kind=item.source_kind,
                    content=item.content,
                    role=item.role,
                    occurred_at=item.occurred_at,
                    tokens=tokens,
                    score=item.score,
                    priority=item.priority,
                    reason=item.reason,
                    metadata=item.metadata,
                )
            )
            total += tokens
        return stamped, total

    # -- 第 8 步：Apply Context Budget Policy（四级升级阶梯） ----------------
    def _apply_budget(
        self,
        items: Sequence[ContextItem],
        allocation: Dict[str, int],
        estimated: int,
    ) -> Tuple[List[ContextItem], List[OmittedItem], List[str]]:
        """预算不足：去重 → 压缩 → 调整检索 → 最后手段按优先级整条取舍。"""
        actions: List[str] = []
        omitted: List[OmittedItem] = []
        usable = sum(allocation.values())
        if estimated <= usable:
            return list(items), omitted, actions

        # 阶梯 1：去重（引擎第 6 步已做一次；此处对超预算部分再做一次）。
        deduped, dropped = self.budget.dedupe(items)
        if dropped:
            actions.append("deduped:%d" % len(dropped))
            for item in dropped:
                omitted.append(
                    OmittedItem(item.lane, item.source_id, item.content[:80], "deduplicated", tokens=item.tokens)
                )
        items = deduped

        # 阶梯 2：压缩（超预算 lane 内边界感知压缩；压缩条目为截断副本）。
        compressed, compress_actions = self.budget.compress(items, allocation)
        if compress_actions:
            actions.extend(compress_actions)
        kept_keys = {(item.lane, item.source_id) for item in compressed}
        for item in items:
            if (item.lane, item.source_id) not in kept_keys:
                omitted.append(
                    OmittedItem(item.lane, item.source_id, item.content[:80], "budget_compressed_out", tokens=item.tokens)
                )
        items = compressed

        # 阶梯 3：调整检索（topic_history lane 超预算 → 建议缩减检索 top-k）。
        topic_overshoot = sum(
            item.tokens for item in items if item.lane == LANE_TOPIC_HISTORY
        ) - allocation.get(LANE_TOPIC_HISTORY, 0)
        if topic_overshoot > 0:
            new_limit = self.budget.retrieval_adjust(topic_overshoot, 20)
            actions.append("retrieval_adjust:limit=%d" % new_limit)
            # 引擎层：按缩减后的 limit 重截 topic_history（保留分数最高者）。
            topic_items = [item for item in items if item.lane == LANE_TOPIC_HISTORY]
            other_items = [item for item in items if item.lane != LANE_TOPIC_HISTORY]
            topic_items.sort(key=lambda item: -item.score)
            kept_topic: List[ContextItem] = []
            used = 0
            budget_topic = allocation.get(LANE_TOPIC_HISTORY, 0)
            for item in topic_items:
                if used + item.tokens <= budget_topic:
                    kept_topic.append(item)
                    used += item.tokens
                else:
                    omitted.append(
                        OmittedItem(item.lane, item.source_id, item.content[:80], "retrieval_adjusted", tokens=item.tokens)
                    )
            items = other_items + kept_topic

        # 阶梯 4（最后手段）：按 lane 优先级整条取舍（不切半条、不砍最早/最新）。
        final, dropped_final = self.budget.truncate_by_priority(items, allocation)
        if dropped_final:
            actions.append("priority_dropped:%d" % len(dropped_final))
            for item in dropped_final:
                omitted.append(
                    OmittedItem(item.lane, item.source_id, item.content[:80], "budget_dropped", tokens=item.tokens)
                )
        return final, omitted, actions

    # -- 第 9 步：Build Provider-Specific Context ---------------------------
    def _build_payload(
        self, items: Sequence[ContextItem], resolved: ResolvedRequest, profile: ProviderProfile
    ) -> List[Dict[str, Any]]:
        return self.provider_registry.build_payload(items, profile)

    # -- 主流程：十一步 ------------------------------------------------------
    async def build(self, request: ContextRequest) -> ContextBuildResult:
        started = time.monotonic()

        # ① Incoming Request（已收到）→ ② Resolve User/Session/Task
        resolved = self._resolve(request)

        # ③ Load Recent Messages（动态窗口）
        recent = await self._load_recent_messages(resolved)

        # ④ Load Session State & Summary
        state = await self._load_session_state(resolved)
        summaries = await self._load_summaries(resolved)

        # ⑤ Retrieve Relevant History（检索引擎 + abstain）
        topic_items, retrieval, retrieval_omitted = await self._retrieve_relevant_history(resolved)

        # ⑥ Rank/Deduplicate/Validate
        candidate_items: List[ContextItem] = []
        omitted: List[OmittedItem] = list(retrieval_omitted)

        # 系统规则（应用级指令 + 默认规则）
        system_rule_texts = list(request.system_rules) if request.system_rules else [
            "你是 NEXORA 智慧体。遵守系统规则，按上下文回答。"
        ]
        for index, text in enumerate(system_rule_texts):
            candidate_items.append(
                self._stamp(
                    ContextItem(
                        lane=LANE_SYSTEM_RULES,
                        source_id=f"system_rule:{index}",
                        source_kind="SYSTEM",
                        content=text,
                        role="system",
                        priority=LANE_SPECS[LANE_SYSTEM_RULES].priority,
                    ),
                    LANE_SYSTEM_RULES,
                    reason="system_rules lane：系统规则/应用级指令",
                )
            )

        candidate_items.extend(state)
        candidate_items.extend(recent)
        candidate_items.extend(summaries)
        candidate_items.extend(topic_items)

        # ⑦ 用户长期偏好/项目事实（明确保存的才纳入）
        if self.fact_source is not None and resolved.user_id:
            facts = await self.fact_source.user_facts(resolved.user_id, request.message)
            candidate_items.extend(
                self._stamp(item, LANE_USER_FACTS, reason="user_facts lane：用户明确保存的长期偏好/项目事实")
                for item in facts
            )

        # ⑧ 工具调用结果/外部资料
        if self.tool_source is not None:
            tool_items = await self.tool_source.tool_results(request)
            candidate_items.extend(
                self._stamp(item, LANE_TOOL_RESULTS, reason="tool_results lane：工具调用结果/外部资料")
                for item in tool_items
            )

        # ⑨ 当前请求临时信息
        if request.transient:
            transient_text = "；".join(
                "%s=%s" % (key, value) for key, value in sorted(request.transient.items())
            )
            candidate_items.append(
                self._stamp(
                    ContextItem(
                        lane=LANE_TRANSIENT,
                        source_id=f"transient:{resolved.request_id}",
                        source_kind="TRANSIENT",
                        content=transient_text,
                        role="system",
                        priority=LANE_SPECS[LANE_TRANSIENT].priority,
                    ),
                    LANE_TRANSIENT,
                    reason="transient_info lane：当前请求临时信息",
                )
            )

        # ⑩ Provider 格式/token 约束
        candidate_items.extend(
            self.provider_registry.format_constraints(resolved.provider, resolved.model)
        )

        # 任务必要历史（仅任务型请求纳入——动态选择）
        if resolved.task_type in ("task",) or resolved.task_id:
            if self.message_source is not None and resolved.task_id:
                task_items = await self.message_source.task_history(
                    resolved.session_id, resolved.task_id, 10
                )
                candidate_items.extend(
                    self._stamp(
                        item,
                        LANE_TASK_HISTORY,
                        reason="task_history lane：当前任务必要历史（task_id=%s）" % resolved.task_id,
                    )
                    for item in task_items
                )

        # Rank/Deduplicate/Validate
        ranked, rank_omitted = self._rank_dedupe_validate(candidate_items)
        omitted.extend(rank_omitted)

        # Estimate Token Cost
        stamped, estimated = self._estimate(ranked)

        # Apply Context Budget Policy
        profile = self.provider_registry.profile(resolved.provider, resolved.model)
        allocation = self.budget.allocate(profile, resolved.task_type)
        final_items, budget_omitted, budget_actions = self._apply_budget(
            stamped, allocation, estimated
        )
        omitted.extend(budget_omitted)

        # 未选中的 lane 也记入 omitted（动态选择的可见性：为什么没看到）
        selected_lanes = {item.lane for item in final_items}
        for lane in CONTEXT_LANES:
            if lane not in selected_lanes and lane not in (
                LANE_TASK_HISTORY,  # 非任务型请求不纳入是正常选择，不算省略
            ):
                omitted.append(
                    OmittedItem(lane, "", "", "not_selected_for_task_type=%s" % resolved.task_type)
                )

        # Build Provider-Specific Context
        payload = self._build_payload(final_items, resolved, profile)

        # Persist Context Manifest
        manifest = ContextManifest(
            request_id=resolved.request_id,
            session_id=resolved.session_id,
            task_id=resolved.task_id,
            task_type=resolved.task_type,
            provider=resolved.provider,
            model=resolved.model,
            included=tuple(final_items),
            omitted=tuple(omitted),
            token_estimate=sum(item.tokens for item in final_items),
            budget_allocation=allocation,
            budget_actions=tuple(budget_actions),
            retrieval_request_id=retrieval.request_id if retrieval is not None else None,
            retrieval_abstained=bool(retrieval is not None and retrieval.abstain and retrieval.abstain.abstain),
            retrieval_abstain_reason=(
                retrieval.abstain.reason if retrieval is not None and retrieval.abstain else ""
            ),
        )
        # Send Request（钩子：宿主发送并回写用量；未注入 sender 则留待调用方）
        if self.request_sender is not None:
            try:
                send_result = await self.request_sender.send(payload, manifest=manifest)
                manifest.provider_request_id = send_result.get("provider_request_id")
                manifest.actual_usage = send_result.get("usage")
            except Exception:
                pass

        # 预算用量记录（4.4.4 第 6 条）
        usage = self.budget.record_usage(
            allocation,
            manifest.token_estimate,
            actual_prompt_tokens=(manifest.actual_usage or {}).get("prompt_tokens")
            if manifest.actual_usage
            else None,
        )
        manifest.budget_usage = usage.to_dict()

        if self.manifest_store is not None:
            try:
                await self.manifest_store.save(manifest)
            except Exception:
                pass  # manifest 持久化失败不阻断请求

        return ContextBuildResult(
            manifest=manifest,
            payload=payload,
            retrieval=retrieval,
            budget_allocation=allocation,
            budget_actions=tuple(budget_actions),
            latency_ms=round((time.monotonic() - started) * 1000, 2),
        )

    # -- 工具：lane 标记 -----------------------------------------------------
    def _stamp(self, item: ContextItem, lane: str, *, reason: str) -> ContextItem:
        spec = LANE_SPECS.get(lane)
        priority = spec.priority if spec is not None else item.priority
        return ContextItem(
            lane=lane,
            source_id=item.source_id,
            source_kind=item.source_kind,
            content=item.content,
            role=item.role,
            occurred_at=item.occurred_at,
            tokens=item.tokens,
            score=item.score,
            priority=priority,
            reason=reason or item.reason,
            metadata=item.metadata,
        )


__all__ = [
    "CONTEXT_LANES",
    "ContextBuildResult",
    "ContextEngine",
    "ContextItem",
    "ContextManifest",
    "ContextRequest",
    "DefaultProviderRegistry",
    "FactSource",
    "InMemoryFactSource",
    "InMemoryManifestStore",
    "InMemoryMessageSource",
    "InMemoryToolSource",
    "LANE_PROVIDER_FORMAT",
    "LANE_RECENT_MESSAGES",
    "LANE_SESSION_STATE",
    "LANE_SPECS",
    "LANE_SUMMARIES",
    "LANE_SYSTEM_RULES",
    "LANE_TASK_HISTORY",
    "LANE_TOOL_RESULTS",
    "LANE_TOPIC_HISTORY",
    "LANE_TRANSIENT",
    "LANE_USER_FACTS",
    "LaneSpec",
    "ManifestStore",
    "MessageSource",
    "OmittedItem",
    "OpenAIStyleProvider",
    "ProviderRegistry",
    "RECENT_WINDOW_BY_TASK",
    "RequestSender",
    "ResolvedRequest",
    "ToolSource",
]