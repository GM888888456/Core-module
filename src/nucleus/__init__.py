# -*- coding: utf-8 -*-
"""NEXORA 五模块融合核心 —— 顶层门面。

三层暴露（与仓库结构对应）：

- ``domains``  领域层：``DOMAIN_REGISTRY`` / ``SCOPE_CONTRACT`` + 五子域 + ids；
- ``terminal`` Terminal 认知运行时：常用入口惰性重导出（全量名单见
  ``nucleus.terminal.__all__``，本门面只挑宿主集成常用项）；
- ``fusion``   融合层：Agent000 产物；已就位则重导出其公开 API，未就位则
  try-import 惰性处理。

**并行迁移期纪律**：本门面任何子包缺席/损坏都不使 ``import nucleus`` 失败——
domains / fusion 用 try-import 聚合探测（损坏时降级为惰性重试），terminal
入口与子包走惰性 ``__getattr__``。``__version__`` 恒可用。

与源 ``amo_data/nexora/__init__.py`` 的差异：源门面是 nexora 单包的急切
from-import；本门面是 nucleus 三子包（domains/terminal/fusion）的聚合门面，
且全部惰性化以适配批次 A/B 与 python_* 的并行迁移。
"""
from __future__ import annotations

import importlib
from typing import Any, List, Tuple

__version__ = "0.1.0"

# ---------------------------------------------------------------------------
# 名单
# ---------------------------------------------------------------------------
#: 三个子包。
_SUBPACKAGES: Tuple[str, ...] = ("domains", "terminal", "fusion")

#: domains 公开符号（与 nucleus.domains.__all__ 的核心项一致）。
_DOMAINS_API: Tuple[str, ...] = ("DOMAIN_REGISTRY", "SCOPE_CONTRACT")

#: fusion 公开 API（与 nucleus.fusion.__all__ 一致，重导出用）。
_FUSION_API: Tuple[str, ...] = (
    # 子模块
    "authz", "events", "identity", "orchestration",
    # events
    "FusionEvent", "FusionEventBus", "FusionEventError", "DeliveryReport",
    "KNOWN_EVENT_TYPES", "WILDCARD", "RELATIONSHIP_CHANGED",
    "BANKING_QUOTE_CREATED", "BANKING_AUTHORIZED", "BANKING_EXECUTED",
    "BANKING_RECEIPT_ISSUED", "MEDICAL_QUOTE_CREATED",
    "FINANCE_AUTHORIZATION_REQUESTED", "PAYMENT_RECEIPT", "TREATMENT_EXECUTED",
    # identity
    "FusionIdentityError", "ReferenceGuard",
    "assert_person_reference", "assert_entity_reference", "validate_payload_ids",
    # authz
    "FusionAuthError", "ScopeDecision", "ACTION_SCOPES", "ADMIN_SCOPE",
    "check_scope", "require_scope", "scope_for_action", "validate_contract",
    "QuoteApiGuard",
    # orchestration
    "FusionError", "BankingChainOrchestrator", "MedicalChainOrchestrator",
    "RelationshipEventBridge",
)

#: terminal 常用入口（宿主集成高频项；全量见 nucleus.terminal.__all__）。
_TERMINAL_ENTRIES: Tuple[str, ...] = (
    # 4.1 统一运行入口
    "NexoraRuntime", "NexoraConfig", "RuntimeState", "PlatformAdapter",
    # 5.1 注入边界
    "ContextServices", "build_services",
    # 4.4 上下文引擎 / 4.8 供应商中心
    "ContextEngine",
    "ProviderHub", "ProviderSpec", "ModelSpec", "Capability",
    # 记忆 / 模型路由
    "MemoryLifecycle", "ProviderRouter",
    # 框架核心常用项
    "SessionManager", "Session", "Message",
    "EventBus", "NexoraEvent", "StorageEngine", "TaskScheduler", "PluginHost",
)

_DOMAINS_SET = frozenset(_DOMAINS_API)
_FUSION_SET = frozenset(_FUSION_API)
_TERMINAL_SET = frozenset(_TERMINAL_ENTRIES)


# ---------------------------------------------------------------------------
# eager probe：domains / fusion 已就位则立即重导出；损坏则降级惰性
# ---------------------------------------------------------------------------
def _probe(package: str, api: Tuple[str, ...]) -> bool:
    """尝试导入子包并重导出其公开符号；任何异常都吞掉（降级惰性）。"""
    try:
        mod = importlib.import_module("." + package, __name__)
    except Exception:  # 并行迁移期：子包损坏/缺席不炸门面
        return False
    globals()[package] = mod
    for name in api:
        try:
            globals()[name] = getattr(mod, name)
        except AttributeError:
            pass
    return True


_PROBE_DOMAINS_OK = _probe("domains", _DOMAINS_API)
_PROBE_FUSION_OK = _probe("fusion", _FUSION_API)


# ---------------------------------------------------------------------------
# 惰性 __getattr__：子包 / domains 符号 / terminal 入口 / fusion API
# ---------------------------------------------------------------------------
def __getattr__(name: str) -> Any:
    # 子包本身（terminal 缺席探针失败或尚未访问时惰性导入）
    if name in _SUBPACKAGES:
        mod = importlib.import_module("." + name, __name__)
        globals()[name] = mod
        if name == "fusion":
            for fn in _FUSION_API:
                globals().setdefault(fn, getattr(mod, fn, None))
        return mod

    # domains 公开符号（probe 失败时惰性兜底）
    if name in _DOMAINS_SET:
        mod = importlib.import_module(".domains", __name__)
        globals()["domains"] = mod
        value = getattr(mod, name)
        globals()[name] = value
        return value

    # terminal 常用入口（委托 nucleus.terminal 惰性门面）
    if name in _TERMINAL_SET:
        mod = importlib.import_module(".terminal", __name__)
        value = getattr(mod, name)  # 触发 terminal.__getattr__（缺席抛批次提示）
        globals()[name] = value
        return value

    # fusion 公开 API（probe 失败时惰性兜底）
    if name in _FUSION_SET:
        mod = importlib.import_module(".fusion", __name__)
        globals()["fusion"] = mod
        value = getattr(mod, name)
        globals()[name] = value
        return value

    raise AttributeError("module %r has no attribute %r" % (__name__, name))


def __dir__() -> List[str]:
    return sorted(
        set(globals())
        | set(_SUBPACKAGES)
        | _DOMAINS_SET
        | _TERMINAL_SET
        | _FUSION_SET
    )


# ---------------------------------------------------------------------------
# 完整导出名单
# ---------------------------------------------------------------------------
__all__: List[str] = (
    ["__version__"]
    + list(_SUBPACKAGES)
    + list(_DOMAINS_API)
    + list(_TERMINAL_ENTRIES)
    + list(_FUSION_API)
)