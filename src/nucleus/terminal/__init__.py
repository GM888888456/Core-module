# -*- coding: utf-8 -*-
"""nucleus.terminal —— Terminal 认知运行时门面（惰性导出）。

参照源 ``amo_data/nexora/__init__.py`` 的公共导出设计重建，改为**惰性**解析
（PEP 562 ``__getattr__``），保证并行迁移期任一子模块缺席都不炸整个门面：

- ``import nucleus.terminal``            永不触发子模块导入，恒成功；
- ``from nucleus.terminal import X``     X 就位时可用；缺席时抛带批次提示的
  ImportError（「待依赖就位」），而非静默 AttributeError；
- ``__all__``                            完整列出全部业务模块与重导出符号
  （33 子模块 + 62 符号），与源门面同名单。

模块分组（与源 __init__ 一致）：

- Terminal 原有 15：services / context_core / context_budget /
  context_budget_policy / context_engine / retrieval_engine / summary_versions /
  persona_models / behavior_policy / memory_tiers / memory_lifecycle /
  memory_service / worker_jobs / tool_registry / model_router；
- 框架核心（方案 4.1–4.11）11：errors / observability / storage / message /
  session / event_bus / scheduler / network / provider_hub / plugin_system /
  runtime；
- Python 一级运行时（方案 5.1–5.7）7：python_embed / python_asyncio_bridge /
  python_manifest / python_packages / python_sdk / python_ios_embed /
  python_runtime。

fusion / domains 不在本门面内（顶层 nucleus 门面负责）。
"""
from __future__ import annotations

import importlib
from typing import Any, Dict, List, Tuple

# ---------------------------------------------------------------------------
# 惰性解析表
# ---------------------------------------------------------------------------
#: 子模块名 → 同名列（33 个业务模块全量名单）。
_SUBMODULES: Tuple[str, ...] = (
    # Terminal 原有（15）
    "services",
    "context_core",
    "context_budget",
    "context_budget_policy",
    "context_engine",
    "retrieval_engine",
    "summary_versions",
    "persona_models",
    "behavior_policy",
    "memory_tiers",
    "memory_lifecycle",
    "memory_service",
    "worker_jobs",
    "tool_registry",
    "model_router",
    # 框架核心（方案 4.1–4.11，11）
    "errors",
    "observability",
    "storage",
    "message",
    "session",
    "event_bus",
    "scheduler",
    "network",
    "provider_hub",
    "plugin_system",
    "runtime",
    # Python 一级运行时（方案 5.1–5.7，7）
    "python_embed",
    "python_asyncio_bridge",
    "python_manifest",
    "python_packages",
    "python_sdk",
    "python_ios_embed",
    "python_runtime",
)

#: 重导出符号 → (源子模块, 属性名)。与源 __init__ 的 from-import 一一对应。
_SYMBOLS: Dict[str, Tuple[str, str]] = {
    # services（注入边界）
    "ContextServices": ("services", "ContextServices"),
    "build_services": ("services", "build_services"),
    "NullConfig": ("services", "NullConfig"),
    "MappingConfig": ("services", "MappingConfig"),
    "StdLogger": ("services", "StdLogger"),
    "SilentLogger": ("services", "SilentLogger"),
    "MemoryKV": ("services", "MemoryKV"),
    "ListEventSink": ("services", "ListEventSink"),
    # 核心算法主类（源 __init__ 仅导出子模块；此处补常用入口符号，
    # 供 `from nucleus.terminal import ContextEngine` 与顶层门面常用入口解析）
    "ContextEngine": ("context_engine", "ContextEngine"),
    "MemoryLifecycle": ("memory_service", "MemoryLifecycle"),
    "ProviderRouter": ("model_router", "ProviderRouter"),
    # runtime（4.1 统一运行入口）
    "NexoraRuntime": ("runtime", "NexoraRuntime"),
    "NexoraConfig": ("runtime", "NexoraConfig"),
    "RuntimeState": ("runtime", "RuntimeState"),
    "PlatformAdapter": ("runtime", "PlatformAdapter"),
    # provider_hub（4.8 供应商中心）
    "ProviderHub": ("provider_hub", "ProviderHub"),
    "ProviderSpec": ("provider_hub", "ProviderSpec"),
    "ModelSpec": ("provider_hub", "ModelSpec"),
    "Capability": ("provider_hub", "Capability"),
    # storage / session / message（4.10 / 4.2 / 4.3）
    "StorageEngine": ("storage", "StorageEngine"),
    "SessionManager": ("session", "SessionManager"),
    "Session": ("session", "Session"),
    "Message": ("message", "Message"),
    "ContentPart": ("message", "ContentPart"),
    "MessageRole": ("message", "MessageRole"),
    "MessageSource": ("message", "MessageSource"),
    "MessageType": ("message", "MessageType"),
    "MessageStatus": ("message", "MessageStatus"),
    # event_bus / scheduler / network（4.5 / 4.6 / 4.9）
    "EventBus": ("event_bus", "EventBus"),
    "NexoraEvent": ("event_bus", "NexoraEvent"),
    "TaskScheduler": ("scheduler", "TaskScheduler"),
    "TaskSpec": ("scheduler", "TaskSpec"),
    "CancellationToken": ("scheduler", "CancellationToken"),
    "NetworkClient": ("network", "NetworkClient"),
    "WebSocketClient": ("network", "WebSocketClient"),
    "classify_network_exception": ("network", "classify_network_exception"),
    # plugin_system（4.7）
    "PluginHost": ("plugin_system", "PluginHost"),
    "PluginManifest": ("plugin_system", "PluginManifest"),
    "PluginContext": ("plugin_system", "PluginContext"),
    # python_runtime（5.1）
    "PythonRuntime": ("python_runtime", "PythonRuntime"),
    "PythonRuntimeConfig": ("python_runtime", "PythonRuntimeConfig"),
    # python_embed（5.2 / 5.3）
    "CpythonDistribution": ("python_embed", "CpythonDistribution"),
    "StandardLibraryProfile": ("python_embed", "StandardLibraryProfile"),
    "RuntimeBootstrap": ("python_embed", "RuntimeBootstrap"),
    "InterpreterLifecycle": ("python_embed", "InterpreterLifecycle"),
    "InterpreterState": ("python_embed", "InterpreterState"),
    "InterpreterStrategy": ("python_embed", "InterpreterStrategy"),
    "InterpreterRecord": ("python_embed", "InterpreterRecord"),
    "PythonModuleLoader": ("python_embed", "PythonModuleLoader"),
    # python_asyncio_bridge（5.2 / 5.4）
    "AsyncioBridge": ("python_asyncio_bridge", "AsyncioBridge"),
    "HostCallbackDispatcher": ("python_asyncio_bridge", "HostCallbackDispatcher"),
    "LOOP_OWNERSHIP_POLICY": ("python_asyncio_bridge", "LOOP_OWNERSHIP_POLICY"),
    # python_manifest（5.5）
    "PythonModuleManifest": ("python_manifest", "PythonModuleManifest"),
    "PackageDependency": ("python_manifest", "PackageDependency"),
    "ResourceBudget": ("python_manifest", "ResourceBudget"),
    # python_packages（5.2 / 5.6）
    "PackageEnvironment": ("python_packages", "PackageEnvironment"),
    "NativeExtensionRegistry": ("python_packages", "NativeExtensionRegistry"),
    "NexoraPackageManager": ("python_packages", "NexoraPackageManager"),
    "PackageTier": ("python_packages", "PackageTier"),
    "LockFile": ("python_packages", "LockFile"),
    # python_sdk（5.2 / 5.7）
    "NexoraSDK": ("python_sdk", "NexoraSDK"),
    "SDK_API_VERSION": ("python_sdk", "SDK_API_VERSION"),
    "install_sdk_into": ("python_sdk", "install_sdk_into"),
    # python_ios_embed（iOS 嵌入契约）
    "validate_ios_embed": ("python_ios_embed", "validate_ios_embed"),
    "IOS_OBLIGATIONS": ("python_ios_embed", "IOS_OBLIGATIONS"),
}

_SUBMODULE_SET = frozenset(_SUBMODULES)


def _import_submodule(name: str) -> Any:
    """导入 terminal 子模块；缺席时给出带批次提示的 ImportError。"""
    try:
        return importlib.import_module("." + name, __name__)
    except ImportError as exc:  # ModuleNotFoundError 是 ImportError 子类
        raise ImportError(
            "nucleus.terminal.%s 尚未就位（批次 A/B / python_* 迁移未完成，"
            "待依赖就位）；原始错误: %s" % (name, exc)
        ) from exc


def __getattr__(name: str) -> Any:
    """PEP 562 惰性属性：子模块与重导出符号按需解析并缓存。"""
    if name in _SUBMODULE_SET:
        mod = _import_submodule(name)
        globals()[name] = mod
        return mod
    entry = _SYMBOLS.get(name)
    if entry is not None:
        sub, attr = entry
        mod = _import_submodule(sub)
        value = getattr(mod, attr)
        globals()[name] = value
        return value
    raise AttributeError("module %r has no attribute %r" % (__name__, name))


def __dir__() -> List[str]:
    return sorted(set(globals()) | _SUBMODULE_SET | set(_SYMBOLS))


# ---------------------------------------------------------------------------
# 完整导出名单（与源 __init__ 同名单；缺席项访问时抛「待依赖就位」）
# ---------------------------------------------------------------------------
__all__: List[str] = [
    # --- services 注入边界 ---
    "ContextServices",
    "build_services",
    "NullConfig",
    "MappingConfig",
    "StdLogger",
    "SilentLogger",
    "MemoryKV",
    "ListEventSink",
    # --- 核心算法主类（常用入口补充） ---
    "ContextEngine",
    "MemoryLifecycle",
    "ProviderRouter",
    # --- Terminal 原有子模块 ---
    "services",
    "context_core",
    "context_budget",
    "context_budget_policy",
    "context_engine",
    "retrieval_engine",
    "summary_versions",
    "persona_models",
    "behavior_policy",
    "memory_tiers",
    "memory_lifecycle",
    "memory_service",
    "worker_jobs",
    "tool_registry",
    "model_router",
    # --- 框架核心（方案 4.1–4.11） ---
    "errors",
    "observability",
    "storage",
    "message",
    "session",
    "event_bus",
    "scheduler",
    "network",
    "provider_hub",
    "plugin_system",
    "runtime",
    "NexoraRuntime",
    "NexoraConfig",
    "RuntimeState",
    "PlatformAdapter",
    "StorageEngine",
    "SessionManager",
    "Session",
    "Message",
    "ContentPart",
    "MessageRole",
    "MessageSource",
    "MessageType",
    "MessageStatus",
    "EventBus",
    "NexoraEvent",
    "TaskScheduler",
    "TaskSpec",
    "CancellationToken",
    "NetworkClient",
    "WebSocketClient",
    "classify_network_exception",
    "ProviderHub",
    "ProviderSpec",
    "ModelSpec",
    "Capability",
    "PluginHost",
    "PluginManifest",
    "PluginContext",
    # --- Python 一级运行时（方案 5.1–5.7） ---
    "python_embed",
    "python_asyncio_bridge",
    "python_manifest",
    "python_packages",
    "python_sdk",
    # python_ios_embed 不导出：平台特定模块（Agent004 审计结论：留数据平台侧）；
    # 保留在 _SUBMODULES/_SYMBOLS，显式访问仍给清晰批次提示。
    "python_runtime",
    "PythonRuntime",
    "PythonRuntimeConfig",
    "CpythonDistribution",
    "StandardLibraryProfile",
    "RuntimeBootstrap",
    "InterpreterLifecycle",
    "InterpreterState",
    "InterpreterStrategy",
    "InterpreterRecord",
    "PythonModuleLoader",
    "AsyncioBridge",
    "HostCallbackDispatcher",
    "LOOP_OWNERSHIP_POLICY",
    "PythonModuleManifest",
    "PackageDependency",
    "ResourceBudget",
    "PackageEnvironment",
    "NativeExtensionRegistry",
    "NexoraPackageManager",
    "PackageTier",
    "LockFile",
    "NexoraSDK",
    "SDK_API_VERSION",
    "install_sdk_into",
    # validate_ios_embed / IOS_OBLIGATIONS 同上不导出（平台特定；_SYMBOLS 保留）。
]