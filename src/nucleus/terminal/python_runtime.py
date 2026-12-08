# -*- coding: utf-8 -*-
"""PythonRuntime：NEXORA 一级 Python 运行时统一入口（方案 5.1–5.7）。

Python Runtime 是 NEXORA 的**一级运行时**：框架管理 Python 模块
（manifest 加载、解释器生命周期、asyncio 桥、包环境、Core 桥接），
而不是仅提供一个"可以调用 Python"的临时接口（方案 5.1）。

组件落点（方案 5.2 九组件）::

    python_embed          组件 1–4、6：Distribution/Stdlib/Bootstrap/
                          Lifecycle/ModuleLoader（+ 方案 5.3 生命周期）
    python_asyncio_bridge 组件 5：AsyncioBridge（方案 5.4 事件循环所有权）
    python_packages       组件 7–8：PackageEnvironment/NativeExtensionRegistry
                          （+ 方案 5.6 包管理器）
    python_sdk            组件 9：NexoraSDK（方案 5.7 Core 桥接）
    python_manifest       方案 5.5：Python 模块 manifest
    python_ios_embed      iOS 嵌入接口契约（对齐 nexora-cpython-embed；
                          平台特定，未随本批迁移——见下方导入兜底与 TODO(lead)）

用法（数据平台/桌面框架侧）::

    runtime = PythonRuntime(PythonRuntimeConfig(data_dir="..."))
    runtime.start()
    runtime.load_module(manifest_dict)
    runtime.submit(asyncio.create_task(...), timeout=30, trace_id="...")
    runtime.health(); runtime.shutdown()

独立运行原则：启动不依赖外部 Python/网络/远端服务；Provider、包源、
SDK 服务都是可注入的可替换组件（方案 0.3）。
"""
from __future__ import annotations

import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from .errors import NexoraError
from .observability import SilentLogger
from .python_asyncio_bridge import (
    LOOP_OWNERSHIP_POLICY,
    AsyncioBridge,
    BridgeError,
    HostCallbackDispatcher,
)
from .python_embed import (
    CpythonDistribution,
    InterpreterLifecycle,
    InterpreterRecord,
    InterpreterState,
    InterpreterStrategy,
    PythonModuleLoader,
    PythonRuntimeError,
    RuntimeBootstrap,
    StandardLibraryProfile,
    current_platform_id,
)
try:  # python_ios_embed 为平台特定模块（iOS 嵌入契约），按审计结论不随本批迁移。
    from .python_ios_embed import (
        IOS_EMBED_INTERFACE_VERSION,
        contract_summary,
        validate_ios_embed,
    )
except ImportError:
    # TODO(lead): python_ios_embed 留在数据平台侧（/data/amo-data-platform）。
    #   以下兜底保证本模块导入安全、API 表面不变；若公开框架需要 iOS 嵌入
    #   契约，请迁移 python_ios_embed 或在此内联契约后移除本兜底。
    IOS_EMBED_INTERFACE_VERSION = "unavailable"  # type: ignore[assignment]

    def contract_summary() -> Dict[str, Any]:
        raise NexoraError(
            "python_ios_embed 未随公开框架批迁移：iOS 嵌入契约不可用",
            module="python_runtime",
            suggestions=["迁移 python_ios_embed", "或使用数据平台侧实现"],
        )

    def validate_ios_embed(capabilities: Dict[str, Any]) -> Dict[str, Any]:
        raise NexoraError(
            "python_ios_embed 未随公开框架批迁移：iOS 嵌入能力校验不可用",
            module="python_runtime",
            suggestions=["迁移 python_ios_embed", "或使用数据平台侧实现"],
        )
from .python_manifest import PythonModuleManifest, load_manifest_file
from .python_packages import (
    CompatibilityChecker,
    NativeExtensionRegistry,
    NexoraPackageManager,
    PackageEnvironment,
    PackageTier,
    current_platform_target,
)
from .python_sdk import SDK_API_VERSION, NexoraSDK, install_sdk_into, uninstall_sdk_from


class PythonRuntimeStateError(PythonRuntimeError):
    kind = "python_runtime_state"


@dataclass
class PythonRuntimeConfig:
    """PythonRuntime 配置（全部可注入；无隐式外部依赖）。"""

    data_dir: str = ""
    distribution_source: str = "system"  # system / embedded / xcframework
    bootstrap: RuntimeBootstrap = field(default_factory=RuntimeBootstrap)
    strategy: InterpreterStrategy = InterpreterStrategy.SINGLE
    loop_thread: bool = True
    drain_timeout: float = 10.0
    max_pending_tasks: int = 256
    allow_install_scripts: bool = False
    sdk_services: Dict[str, Any] = field(default_factory=dict)
    sdk_module_id: str = "nexora.runtime"
    logger: Optional[Any] = None


class PythonRuntime:
    """NEXORA 一级 Python 运行时（方案 5.1：框架管理 Python 模块）。"""

    def __init__(self, config: Optional[PythonRuntimeConfig] = None) -> None:
        self.config = config or PythonRuntimeConfig()
        cfg = self.config
        self.logger = cfg.logger or SilentLogger()

        # 方案 5.2 组件 7：包环境（安装目录/锁文件/升级事务）
        env_root = Path(cfg.data_dir) / "python_env" if cfg.data_dir else Path.cwd() / ".nexora" / "python_env"
        self.package_env = PackageEnvironment(env_root)
        self.package_env.ensure_layout()

        # 方案 5.2 组件 8：原生扩展注册表
        ext_registry_path = (env_root / "native_extensions.json") if cfg.data_dir else None
        self.extension_registry = NativeExtensionRegistry(ext_registry_path)

        # 方案 5.6：包管理器
        self.package_manager = NexoraPackageManager(
            self.package_env, allow_install_scripts=cfg.allow_install_scripts)

        # 方案 5.2 组件 4 + 方案 5.3：解释器生命周期
        self.lifecycle = InterpreterLifecycle(
            strategy=cfg.strategy,
            drain_timeout=cfg.drain_timeout,
            stdlib_profile=StandardLibraryProfile(),
            logger=self.logger,
        )

        # 方案 5.2 组件 5 + 方案 5.4：asyncio 桥（唯一事件循环所有权）
        self.dispatcher = HostCallbackDispatcher()
        self.bridge = AsyncioBridge(
            loop_thread=cfg.loop_thread,
            host_callback_dispatcher=self.dispatcher,
            drain_timeout=cfg.drain_timeout,
            max_pending_tasks=cfg.max_pending_tasks,
            logger=self.logger,
        )

        # 方案 5.2 组件 6：模块加载器
        self.loader = PythonModuleLoader()

        # 方案 5.2 组件 9 + 方案 5.7：Python SDK（Core 桥接）
        self.sdk = NexoraSDK(cfg.sdk_services, module_id=cfg.sdk_module_id)

        self._started_at: Optional[float] = None

    # -- 属性 -----------------------------------------------------------------

    @property
    def state(self) -> InterpreterState:
        return self.lifecycle.state

    @property
    def loop_ownership_policy(self) -> str:
        return LOOP_OWNERSHIP_POLICY

    # -- 启动 -----------------------------------------------------------------

    def start(self, *, allow_restart: bool = False) -> Dict[str, Any]:
        """启动一级运行时：bootstrap → 生命周期 → asyncio 桥 → SDK 注册。

        失败抛结构化错误（InterpreterInitError/StartupError 语义），
        状态机进入 failed，不静默半初始化（方案 5.3）。
        """
        try:
            distribution = CpythonDistribution.from_running_interpreter(
                source=self.config.distribution_source)
            record = self.lifecycle.initialize(
                self.config.bootstrap,
                distribution=distribution,
                allow_restart=allow_restart,
            )
            self.bridge.start()
            install_sdk_into(sys.modules, self.sdk)
            self._started_at = time.time()
            return {
                "state": self.lifecycle.state.value,
                "record": record.to_dict(),
                "loop_policy": LOOP_OWNERSHIP_POLICY,
                "sdk_api_version": SDK_API_VERSION,
            }
        except NexoraError:
            raise
        except Exception as exc:  # noqa: BLE001 - 统一结构化报告
            self.lifecycle.mark_failed(str(exc))
            raise PythonRuntimeError(
                f"PythonRuntime 启动失败：{exc}",
                module="python_runtime",
                details={"cause": type(exc).__name__, "message": str(exc)},
                suggestions=["查看 health()/diagnostics()", "修复后显式重启"],
            ) from exc

    # -- 任务提交（宿主 → Python，方案 5.4） ---------------------------------------

    def submit(self, coro: Any, **kwargs: Any) -> Any:
        """经桥接提交协程任务；关闭中/未就绪拒绝（停止新任务优先）。"""
        if not self.lifecycle.accepting_new_work:
            raise PythonRuntimeStateError(
                f"运行时状态 {self.lifecycle.state.value} 不接受新任务",
                module="python_runtime",
                suggestions=["等待 ready 状态", "或使用 shutdown 后的诊断接口"],
            )
        return self.bridge.submit(coro, **kwargs)

    # -- manifest 与模块加载（方案 5.2 组件 6 / 5.5） -------------------------------

    def load_module(
        self,
        manifest: Union[PythonModuleManifest, Dict[str, Any], Path, str],
        *,
        sdk: Optional[NexoraSDK] = None,
    ) -> Any:
        """按 manifest 加载 Python 入口（验证 API 版本/依赖/平台）。"""
        if isinstance(manifest, PythonModuleManifest):
            m = manifest
        elif isinstance(manifest, dict):
            m = PythonModuleManifest.from_dict(manifest)
        else:
            m = load_manifest_file(Path(manifest))
        return self.loader.load(
            m,
            sdk=sdk or self.sdk,
            package_index=self.package_env.installed_index(),
        )

    # -- 健康与诊断（方案 5.3 记录要求） ----------------------------------------------

    def health(self) -> Dict[str, Any]:
        return {
            "runtime": "python",
            "state": self.lifecycle.state.value,
            "strategy": self.config.strategy.value,
            "lifecycle": self.lifecycle.health(),
            "bridge": self.bridge.health(),
            "loop_ownership": LOOP_OWNERSHIP_POLICY,
            "sdk_api_version": SDK_API_VERSION,
            "platform": current_platform_id(),
            "packages_installed": len(self.package_env.installed_index()),
            "extensions_gaps_ios": len(self.extension_registry.ios_readiness()),
            "started_at": self._started_at,
        }

    def diagnostics(self) -> Dict[str, Any]:
        """诊断包：解释器记录 + 历史 + 桥接关闭报告 + 扩展注册表。"""
        record: Optional[InterpreterRecord] = self.lifecycle.record
        return {
            "interpreter": record.to_dict() if record else None,
            "lifecycle_history": self.lifecycle.history[-20:],
            "bridge_last_shutdown": self.bridge.shutdown_report,
            "native_extensions": self.extension_registry.all(),
            "ios_readiness_gaps": self.extension_registry.ios_readiness(),
            "loaded_modules": self.loader.loaded_ids(),
        }

    # -- 关闭（方案 5.3 强制顺序） -----------------------------------------------------

    def shutdown(self) -> Dict[str, Any]:
        """优雅关闭：停止新任务 → 取消协程 → 有限等待 → 释放资源。"""
        report = self.lifecycle.shutdown(
            cancel_hook=self.bridge.cancel_all,
            drain_hook=self.bridge.drain,
            release_hook=self._release_resources,
        )
        bridge_report = self.bridge.shutdown(drain_timeout=self.config.drain_timeout)
        report["bridge"] = bridge_report
        return report

    def _release_resources(self) -> None:
        # 释放顺序：SDK 注册卸载 → 宿主回调转发器排空（有限，不强杀线程）。
        uninstall_sdk_from(sys.modules)
        self.dispatcher.drain(timeout=min(self.config.drain_timeout, 5.0))

    # -- iOS 嵌入接口（对齐 nexora-cpython-embed） --------------------------------------

    def ios_embed_contract(self) -> Dict[str, Any]:
        """返回 iOS 嵌入契约摘要与当前能力声明校验入口。"""
        return contract_summary()

    def validate_ios_embed(self, capabilities: Dict[str, Any]) -> Dict[str, Any]:
        """校验嵌入侧能力声明（缺口分析，方案 5.6 明确原因）。"""
        return validate_ios_embed(capabilities)

    @property
    def ios_interface_version(self) -> str:
        return IOS_EMBED_INTERFACE_VERSION


__all__ = [
    "PythonRuntime", "PythonRuntimeConfig", "PythonRuntimeStateError",
    "PackageTier", "CompatibilityChecker", "current_platform_target",
]