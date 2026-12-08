# -*- coding: utf-8 -*-
"""CPython Embed 组成与解释器生命周期（方案 5.2 组件 1–4/6，方案 5.3）。

方案 5.2 要求 CPython Embed 由九个组件构成。各组件实现落点：

=====  ============================  ==========================================
5.2.1  CPython Distribution          ``CpythonDistribution``（本模块）
5.2.2  Standard Library              ``StandardLibraryProfile``（本模块）
5.2.3  Runtime Bootstrap             ``RuntimeBootstrap``（本模块）
5.2.4  Interpreter Lifecycle         ``InterpreterLifecycle``（本模块，5.3 状态机）
5.2.5  Asyncio Bridge                ``python_asyncio_bridge.AsyncioBridge``
5.2.6  Module Loader                 ``PythonModuleLoader``（本模块）
5.2.7  Package Environment           ``python_packages.PackageEnvironment``
5.2.8  Native Extension Registry     ``python_packages.NativeExtensionRegistry``
5.2.9  Python SDK                    ``python_sdk.NexoraSDK``
=====  ============================  ==========================================

5.3 解释器生命周期状态机::

    uninitialized → initializing → ready → stopping → stopped
         │               │          │  ↑
         │               ↓          ↓  └── degraded → restarting ──┐
         │             failed      failed            └→ initializing
         └── stopped/failed → initializing（显式重启/修复后重试）

要求（方案 5.3）：初始化失败返回结构化错误、不得静默半初始化；同一进程内
不得无控制地重复初始化/终结；跨语言调用遵守 GIL/线程规则；关闭顺序为
「停止新任务 → 取消协程 → 有限等待 → 释放资源」，不允许强制终止线程
假装安全取消；记录解释器版本/平台/ABI/stdlib 构建标识/已加载扩展列表。
"""
from __future__ import annotations

import hashlib
import importlib
import os
import platform as _platform
import sys
import sysconfig
import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Tuple

from .errors import NexoraError

# ---------------------------------------------------------------------------
# 错误模型（挂接统一错误体系：模块/类型/诊断 ID/恢复建议）
# ---------------------------------------------------------------------------


class PythonRuntimeError(NexoraError):
    """Python 一级运行时错误基类（方案 5.1–5.7 共用）。"""

    kind = "python_runtime"


class InterpreterInitError(PythonRuntimeError):
    """解释器初始化失败（方案 5.3：结构化错误，不得静默半初始化）。"""

    kind = "interpreter_init"


class InterpreterStateError(PythonRuntimeError):
    """生命周期状态机非法迁移/无控制重复初始化。"""

    kind = "interpreter_state"


class ModuleLoadError(PythonRuntimeError):
    """按 manifest 加载 Python 入口失败（方案 5.2 组件 6）。"""

    kind = "module_load"


# ---------------------------------------------------------------------------
# 5.2.1 CPython Distribution：固定并记录版本与构建参数
# ---------------------------------------------------------------------------

#: 框架固定的 CPython 主次版本（方案 5.2：固定并记录）。升级须显式修改此处
#: 并同步更新 manifest 的 python 版本区间与 iOS 嵌入构建。
PINNED_CPYTHON: Tuple[int, int] = (3, 10)


@dataclass
class CpythonDistribution:
    """CPython Distribution（方案 5.2 组件 1）。

    固定并记录 CPython 主次版本、补丁版本和构建参数。嵌入式平台
    （iOS/Android）必须随 App 构建交付经测试的构建，不得运行时下载替换。
    """

    major: int
    minor: int
    patch: int = 0
    implementation: str = "cpython"
    source: str = "system"  # system / embedded / xcframework / managed-build
    build_config: Dict[str, Any] = field(default_factory=dict)
    pinned: Tuple[int, int] = PINNED_CPYTHON

    @classmethod
    def from_running_interpreter(
        cls, *, source: str = "system", build_config: Optional[Dict[str, Any]] = None
    ) -> "CpythonDistribution":
        """记录当前解释器为发行描述（版本/实现/ABI 构建参数）。"""
        vi = sys.version_info
        cfg: Dict[str, Any] = dict(build_config or {})
        cfg.setdefault("ext_suffix", sysconfig.get_config_var("EXT_SUFFIX") or "")
        cfg.setdefault("abiflags", getattr(sys, "abiflags", "") or "")
        cfg.setdefault("build_platform", sysconfig.get_platform())
        return cls(
            major=vi[0],
            minor=vi[1],
            patch=vi[2],
            implementation=getattr(sys.implementation, "name", "cpython"),
            source=source,
            build_config=cfg,
        )

    def matches_pinned(self) -> Tuple[bool, str]:
        if (self.major, self.minor) != tuple(self.pinned):
            return False, (
                f"CPython {self.major}.{self.minor}.{self.patch} 不在固定版本 "
                f"{self.pinned[0]}.{self.pinned[1]}（升级须显式修改 PINNED_CPYTHON 并回归测试）"
            )
        return True, "ok"

    def describe(self) -> Dict[str, Any]:
        return {
            "implementation": self.implementation,
            "version": f"{self.major}.{self.minor}.{self.patch}",
            "pinned": f"{self.pinned[0]}.{self.pinned[1]}",
            "source": self.source,
            "build_config": dict(self.build_config),
        }


# ---------------------------------------------------------------------------
# 5.2.2 Standard Library：必需 stdlib 与经测试的裁剪边界
# ---------------------------------------------------------------------------

#: 运行 NEXORA Python 一级运行时所必需的标准库（裁剪不得破坏；
#: 含框架常用模块：asyncio/json/sqlite3/ssl 等）。
REQUIRED_STDLIB_MODULES: frozenset = frozenset(
    {
        "abc", "asyncio", "base64", "binascii", "bisect", "collections",
        "collections.abc", "contextlib", "copy", "dataclasses", "datetime",
        "enum", "functools", "hashlib", "hmac", "heapq", "importlib",
        "importlib.metadata", "importlib.util", "io", "json", "logging",
        "math", "operator", "os", "pathlib", "queue", "random", "re",
        "secrets", "socket", "ssl", "sqlite3", "string", "struct", "sys",
        "textwrap", "threading", "time", "traceback", "types", "typing",
        "urllib.parse", "urllib.request", "uuid", "warnings", "weakref",
    }
)

#: 经测试可裁剪的标准库（体积敏感平台；不得与 REQUIRED 交集，
#: ``validate_trimming`` 强制校验「裁剪不破坏常用模块」）。
TRIM_CANDIDATE_STDLIB: frozenset = frozenset(
    {
        "curses", "distutils", "ensurepip", "idlelib", "lib2to3", "nt",
        "pydoc", "pydoc_data", "tkinter", "venv", "xdrlib",
    }
)


class StandardLibraryProfile:
    """Standard Library（方案 5.2 组件 2）：必需清单 + 裁剪校验。"""

    def __init__(
        self,
        *,
        required: frozenset = REQUIRED_STDLIB_MODULES,
        trimmable: frozenset = TRIM_CANDIDATE_STDLIB,
    ) -> None:
        self.required = required
        self.trimable = trimmable

    def missing_required(self, available: List[str]) -> List[str]:
        have = set(available)
        return sorted(m for m in self.required if m not in have)

    def check_available(self, available: List[str]) -> Tuple[bool, List[str]]:
        missing = self.missing_required(available)
        return (not missing), missing

    def validate_trimming(self, candidates: List[str]) -> Tuple[bool, List[str]]:
        """裁剪校验（方案 5.2：经测试的裁剪，不能破坏常用模块）。

        违规情形：候选包含必需模块（破坏常用模块），或候选不在经测试的
        裁剪允许清单内（未测试裁剪，须先补测试）。
        """
        bad = sorted(c for c in candidates if c in self.required or c not in self.trimable)
        return (not bad), bad

    def describe(self) -> Dict[str, Any]:
        return {
            "required_count": len(self.required),
            "trimmable_count": len(self.trimable),
        }


def available_stdlib_modules() -> List[str]:
    """探测当前环境实际可导入的必需 stdlib（初始化健康检查用）。"""
    found: List[str] = []
    for name in sorted(REQUIRED_STDLIB_MODULES):
        try:
            importlib.import_module(name)
            found.append(name)
        except Exception:  # noqa: BLE001 - 探测语义：不可导入即缺失
            continue
    return found


# ---------------------------------------------------------------------------
# 5.2.3 Runtime Bootstrap：python home / stdlib 路径 / 搜索路径 / 环境 / 启动参数
# ---------------------------------------------------------------------------


@dataclass
class RuntimeBootstrap:
    """Runtime Bootstrap（方案 5.2 组件 3）。

    设置 Python home、stdlib 路径、模块搜索路径、环境变量和启动参数。
    ``apply()`` 在进程内生效并返回可回滚备份（初始化失败时恢复，
    方案 5.3：不得静默进入半初始化状态）。
    """

    python_home: str = ""
    stdlib_path: str = ""
    site_packages: Optional[str] = None  # None = 不加载 site（等价 -S 语义）
    extra_sys_path: List[str] = field(default_factory=list)
    env_overrides: Dict[str, str] = field(default_factory=dict)
    startup_flags: Dict[str, bool] = field(
        default_factory=lambda: {"isolated": False, "no_site": False, "optimize": False}
    )

    def apply(self) -> Dict[str, Any]:
        """应用 bootstrap；返回备份（供 ``restore`` 回滚）。"""
        backup: Dict[str, Any] = {
            "sys_path": list(sys.path),
            "env": {k: os.environ.get(k) for k in self.env_overrides},
        }
        for key, value in self.env_overrides.items():
            os.environ[key] = value
        if self.python_home:
            os.environ.setdefault("PYTHONHOME", self.python_home)
        insert: List[str] = []
        if self.stdlib_path:
            insert.append(self.stdlib_path)
        insert.extend(p for p in self.extra_sys_path if p)
        for path in reversed(insert):
            if path not in sys.path:
                sys.path.insert(0, path)
        if self.site_packages is None or self.startup_flags.get("no_site"):
            sys.path[:] = [p for p in sys.path if "site-packages" not in p and "dist-packages" not in p]
        return backup

    def restore(self, backup: Dict[str, Any]) -> None:
        sys.path[:] = list(backup.get("sys_path") or sys.path)
        for key, value in (backup.get("env") or {}).items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def describe(self) -> Dict[str, Any]:
        return {
            "python_home": self.python_home,
            "stdlib_path": self.stdlib_path,
            "site_packages": self.site_packages,
            "extra_sys_path": list(self.extra_sys_path),
            "env_overrides": dict(self.env_overrides),
            "startup_flags": dict(self.startup_flags),
        }


# ---------------------------------------------------------------------------
# 5.3 解释器生命周期：状态机 / GIL 线程规则 / 关闭顺序 / 运行记录
# ---------------------------------------------------------------------------


class InterpreterState(str, Enum):
    UNINITIALIZED = "uninitialized"
    INITIALIZING = "initializing"
    READY = "ready"
    STOPPING = "stopping"
    STOPPED = "stopped"
    FAILED = "failed"
    DEGRADED = "degraded"
    RESTARTING = "restarting"


#: 方案 5.3 状态机合法迁移（含错误分支）。
ALLOWED_INTERPRETER_TRANSITIONS: Dict[str, frozenset] = {
    InterpreterState.UNINITIALIZED.value: frozenset({
        InterpreterState.INITIALIZING.value, InterpreterState.FAILED.value}),
    InterpreterState.INITIALIZING.value: frozenset({
        InterpreterState.READY.value, InterpreterState.FAILED.value}),
    InterpreterState.READY.value: frozenset({
        InterpreterState.STOPPING.value, InterpreterState.DEGRADED.value,
        InterpreterState.FAILED.value}),
    InterpreterState.DEGRADED.value: frozenset({
        InterpreterState.RESTARTING.value, InterpreterState.STOPPING.value,
        InterpreterState.FAILED.value}),
    InterpreterState.RESTARTING.value: frozenset({InterpreterState.INITIALIZING.value}),
    InterpreterState.STOPPING.value: frozenset({
        InterpreterState.STOPPED.value, InterpreterState.FAILED.value}),
    InterpreterState.STOPPED.value: frozenset({InterpreterState.INITIALIZING.value}),
    InterpreterState.FAILED.value: frozenset({InterpreterState.INITIALIZING.value}),
}

#: 可从哪些状态显式（重）启动。
_RESTARTABLE_FROM = frozenset({
    InterpreterState.STOPPED.value, InterpreterState.FAILED.value,
    InterpreterState.RESTARTING.value,
})


class InterpreterStrategy(str, Enum):
    """单解释器 / 子解释器策略（方案 5.2 组件 4：必须明确选择）。"""

    #: 默认：每进程单解释器。所有模块共享同一解释器与全局状态。
    SINGLE = "single_interpreter"
    #: 可选：按模块子解释器隔离（共享 CPython 构建与 GIL；隔离的是模块级
    #: 全局状态。3.12+ 才有 _xxsubinterpreters 公开 API，嵌入侧需按版本
    #: 提供隔离原语；框架侧默认不启用，须显式配置并做模块隔离审计）。
    SUBINTERPRETER = "subinterpreter"


#: GIL/线程规则（方案 5.3：所有跨语言调用必须明确线程/GIL 规则）。
GIL_THREAD_POLICY: Tuple[str, ...] = (
    "对 Python C API 的调用必须持有 GIL，且位于解释器已知的线程上；",
    "宿主线程进入 C API 前必须先取得 GIL（嵌入场景统一经桥接线程进入解释器）；",
    "Python 回调进入宿主时不得在 UI 线程内联执行，须转发宿主 executor 队列；",
    "取消只允许协作式取消（取消令牌 + 协程取消 + 有限等待），"
    "不允许强制终止线程假装实现安全取消。",
)


def stdlib_build_id(distribution: "CpythonDistribution") -> str:
    """stdlib 构建标识：实现/版本/平台/ABI 后缀的稳定摘要（方案 5.3 记录要求）。"""
    material = "|".join(
        [
            distribution.implementation,
            f"{distribution.major}.{distribution.minor}.{distribution.patch}",
            str(sysconfig.get_platform()),
            str(distribution.build_config.get("ext_suffix", "")),
        ]
    )
    return "STDLIB-" + hashlib.sha256(material.encode("utf-8")).hexdigest()[:16].upper()


def scan_loaded_extensions() -> List[str]:
    """已加载扩展模块列表（名称=文件；方案 5.3 记录要求）。"""
    exts: List[str] = []
    for name, mod in list(sys.modules.items()):
        if mod is None:
            continue
        file_attr = getattr(mod, "__file__", None) or ""
        loader = type(getattr(mod, "__loader__", None)).__name__
        if file_attr.endswith((".so", ".pyd", ".dylib", ".xcframework")) or "ExtensionFileLoader" in loader:
            exts.append(f"{name}={file_attr}")
    return sorted(exts)


@dataclass
class InterpreterRecord:
    """解释器运行记录（方案 5.3：版本/平台/ABI/stdlib 构建标识/已加载扩展）。"""

    version: str
    implementation: str
    strategy: str
    platform: str
    abi: str
    stdlib_build_id: str
    loaded_extensions: List[str]
    started_at: float
    distribution: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "version": self.version,
            "implementation": self.implementation,
            "strategy": self.strategy,
            "platform": self.platform,
            "abi": self.abi,
            "stdlib_build_id": self.stdlib_build_id,
            "loaded_extensions": list(self.loaded_extensions),
            "started_at": self.started_at,
            "distribution": dict(self.distribution),
        }


class InterpreterLifecycle:
    """Interpreter Lifecycle（方案 5.2 组件 4 + 方案 5.3 全部要求）。

    - 状态机：uninitialized → initializing → ready → stopping → stopped，
      错误分支 initializing→failed、ready→degraded→restarting/failed；
    - 初始化失败抛出结构化 ``InterpreterInitError`` 并回滚 bootstrap 副作用；
    - 同一进程内重复初始化/终结须显式 ``allow_restart``，否则拒绝；
    - ``shutdown()`` 强制顺序：停止新任务 → 取消协程（cancel_hook）→
      有限等待（drain_hook，返回未能完成的任务诊断）→ 释放资源（release_hook）。
      有限等待超时后记录未完成任务并继续释放，绝不强杀线程。
    """

    def __init__(
        self,
        *,
        strategy: InterpreterStrategy = InterpreterStrategy.SINGLE,
        drain_timeout: float = 10.0,
        stdlib_profile: Optional[StandardLibraryProfile] = None,
        logger: Optional[Any] = None,
    ) -> None:
        self._state = InterpreterState.UNINITIALIZED
        self._lock = threading.RLock()
        self._record: Optional[InterpreterRecord] = None
        self._bootstrap_backup: Optional[Dict[str, Any]] = None
        self._history: List[Dict[str, Any]] = []
        self._accepting_new_work = False
        self._strategy = strategy
        self._drain_timeout = drain_timeout
        self._stdlib_profile = stdlib_profile or StandardLibraryProfile()
        self._logger = logger

    # -- 状态访问 ------------------------------------------------------------

    @property
    def state(self) -> InterpreterState:
        return self._state

    @property
    def record(self) -> Optional[InterpreterRecord]:
        return self._record

    @property
    def strategy(self) -> InterpreterStrategy:
        return self._strategy

    @property
    def accepting_new_work(self) -> bool:
        return self._accepting_new_work

    @property
    def history(self) -> List[Dict[str, Any]]:
        return list(self._history)

    def _set_state(self, to: InterpreterState, *, note: str = "") -> None:
        allowed = ALLOWED_INTERPRETER_TRANSITIONS.get(self._state.value, frozenset())
        if to.value not in allowed:
            raise InterpreterStateError(
                f"非法状态迁移 {self._state.value} → {to.value}",
                module="python_runtime",
                details={"from": self._state.value, "to": to.value, "note": note},
                suggestions=["检查生命周期调用顺序；迁移表见 ALLOWED_INTERPRETER_TRANSITIONS"],
            )
        self._history.append({
            "ts": time.time(), "from": self._state.value, "to": to.value, "note": note,
        })
        self._state = to

    # -- 初始化 --------------------------------------------------------------

    def initialize(
        self,
        bootstrap: RuntimeBootstrap,
        *,
        distribution: Optional[CpythonDistribution] = None,
        allow_restart: bool = False,
    ) -> InterpreterRecord:
        """初始化解释器环境；失败抛 ``InterpreterInitError``（结构化）。"""
        with self._lock:
            current = self._state.value
            if current in (
                InterpreterState.INITIALIZING.value,
                InterpreterState.READY.value,
                InterpreterState.STOPPING.value,
            ):
                raise InterpreterStateError(
                    f"当前状态 {current} 下禁止重复初始化（方案 5.3：不得无控制地重复初始化）",
                    module="python_runtime",
                )
            if current not in _RESTARTABLE_FROM and current != InterpreterState.UNINITIALIZED.value:
                raise InterpreterStateError(
                    f"状态 {current} 不允许进入 initializing", module="python_runtime")
            if current in (InterpreterState.STOPPED.value, InterpreterState.FAILED.value) and not allow_restart:
                raise InterpreterStateError(
                    f"从 {current} 重启须显式 allow_restart=True",
                    module="python_runtime",
                    suggestions=["确认旧实例已完整关闭后传 allow_restart=True"],
                )

            self._set_state(InterpreterState.INITIALIZING)
            try:
                if distribution is None:
                    distribution = CpythonDistribution.from_running_interpreter()
                ok, why = distribution.matches_pinned()
                if not ok:
                    raise InterpreterInitError(
                        f"CPython Distribution 校验失败：{why}",
                        module="python_runtime",
                        details=distribution.describe(),
                        suggestions=["使用固定版本的 CPython 构建", "或显式更新 PINNED_CPYTHON 并回归"],
                    )
                if distribution.implementation != "cpython":
                    raise InterpreterInitError(
                        f"仅支持 CPython，当前实现 {distribution.implementation}",
                        module="python_runtime", details=distribution.describe())

                available = available_stdlib_modules()
                missing = self._stdlib_profile.missing_required(available)
                if missing:
                    raise InterpreterInitError(
                        f"标准库缺失（裁剪破坏了必需模块）：{', '.join(missing[:8])}"
                        + ("…" if len(missing) > 8 else ""),
                        module="python_runtime",
                        details={"missing": missing},
                        suggestions=["恢复被裁剪的标准库模块", "或在 StandardLibraryProfile 中显式豁免"],
                    )

                self._bootstrap_backup = bootstrap.apply()

                self._accepting_new_work = True
                self._set_state(InterpreterState.READY)
                self._record = InterpreterRecord(
                    version=f"{distribution.major}.{distribution.minor}.{distribution.patch}",
                    implementation=distribution.implementation,
                    strategy=self._strategy.value,
                    platform=_platform.platform(),
                    abi=str(distribution.build_config.get("ext_suffix", "")),
                    stdlib_build_id=stdlib_build_id(distribution),
                    loaded_extensions=scan_loaded_extensions(),
                    started_at=time.time(),
                    distribution=distribution.describe(),
                )
                return self._record
            except Exception as exc:  # noqa: BLE001 - 统一转结构化错误
                # 回滚半初始化副作用（sys.path/env），状态 → failed，绝不静默。
                if self._bootstrap_backup is not None:
                    try:
                        bootstrap.restore(self._bootstrap_backup)
                    except Exception:  # noqa: BLE001 - 回滚尽力而为
                        pass
                    self._bootstrap_backup = None
                self._accepting_new_work = False
                if self._state.value == InterpreterState.INITIALIZING:
                    self._set_state(InterpreterState.FAILED, note=str(exc))
                if isinstance(exc, NexoraError):
                    raise
                raise InterpreterInitError(
                    f"解释器初始化失败：{exc}",
                    module="python_runtime",
                    details={"cause": type(exc).__name__, "message": str(exc)},
                    suggestions=["查看 diagnostic 详情", "修复后显式重启（allow_restart=True）"],
                ) from exc

    # -- 降级 / 重启 / 失败 ----------------------------------------------------

    def mark_degraded(self, reason: str) -> None:
        with self._lock:
            if self._state.value != InterpreterState.READY.value:
                raise InterpreterStateError(
                    f"仅 ready 状态可降级，当前 {self._state.value}", module="python_runtime")
            self._accepting_new_work = False
            self._set_state(InterpreterState.DEGRADED, note=reason)

    def begin_restart(self) -> None:
        """degraded → restarting（调用方随后以 allow_restart=True 重新 initialize）。"""
        with self._lock:
            if self._state.value != InterpreterState.DEGRADED.value:
                raise InterpreterStateError(
                    f"仅 degraded 状态可进入 restarting，当前 {self._state.value}",
                    module="python_runtime")
            self._set_state(InterpreterState.RESTARTING)

    def mark_failed(self, reason: str) -> None:
        with self._lock:
            if self._state.value in (
                InterpreterState.STOPPED.value, InterpreterState.FAILED.value):
                return
            self._accepting_new_work = False
            self._set_state(InterpreterState.FAILED, note=reason)

    # -- 健康检查 -------------------------------------------------------------

    def health(self) -> Dict[str, Any]:
        rec = self._record
        return {
            "state": self._state.value,
            "strategy": self._strategy.value,
            "accepting_new_work": self._accepting_new_work,
            "version": rec.version if rec else None,
            "stdlib_build_id": rec.stdlib_build_id if rec else None,
            "uptime_s": round(time.time() - rec.started_at, 3) if (rec and self._state.value == InterpreterState.READY.value) else None,
            "history_tail": self._history[-5:],
        }

    # -- 关闭（方案 5.3 强制顺序） ----------------------------------------------

    def shutdown(
        self,
        *,
        cancel_hook: Optional[Callable[[str], Any]] = None,
        drain_hook: Optional[Callable[[float], List[Dict[str, Any]]]] = None,
        release_hook: Optional[Callable[[], None]] = None,
        drain_timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        """优雅关闭：停止新任务 → 取消协程 → 有限等待 → 释放资源。

        有限等待（drain_timeout）后仍未完成的任务记入 ``unclean_tasks``
        诊断并继续释放资源——不允许强制终止线程假装安全取消。
        """
        with self._lock:
            if self._state.value in (InterpreterState.STOPPED.value, InterpreterState.FAILED.value):
                return {"state": self._state.value, "note": "already closed"}
            if self._state.value not in (InterpreterState.READY.value, InterpreterState.DEGRADED.value):
                raise InterpreterStateError(
                    f"状态 {self._state.value} 下不允许关闭（须先 ready/degraded）",
                    module="python_runtime")

            report: Dict[str, Any] = {
                "cancelled": 0, "unclean_tasks": [], "released": False,
                "drain_timeout_s": drain_timeout if drain_timeout is not None else self._drain_timeout,
            }
            # 1) 停止新任务（拒绝后续提交）
            self._accepting_new_work = False
            self._set_state(InterpreterState.STOPPING)
            try:
                # 2) 取消协程（协作式）
                if cancel_hook is not None:
                    report["cancelled"] = int(cancel_hook("interpreter shutting down") or 0)
                # 3) 有限等待
                if drain_hook is not None:
                    report["unclean_tasks"] = list(drain_hook(report["drain_timeout_s"]) or [])
                if report["unclean_tasks"] and self._logger is not None:
                    self._logger.warning(
                        "interpreter shutdown: unfinished tasks remain (not force-killed)",
                        module="python_runtime",
                        fields={"unclean": report["unclean_tasks"][:10]},
                    )
                # 4) 释放资源
                if release_hook is not None:
                    release_hook()
                    report["released"] = True
                self._accepting_new_work = False
                self._set_state(InterpreterState.STOPPED)
            except Exception as exc:  # noqa: BLE001
                if self._state.value == InterpreterState.STOPPING:
                    self._set_state(InterpreterState.FAILED, note=str(exc))
                if isinstance(exc, NexoraError):
                    raise
                raise PythonRuntimeError(
                    f"解释器关闭失败：{exc}", module="python_runtime",
                    details={"cause": type(exc).__name__}) from exc
            return report


# ---------------------------------------------------------------------------
# 5.2.6 Module Loader：按 manifest 加载 Python 入口，验证 API 版本/依赖
# ---------------------------------------------------------------------------


def current_platform_id() -> str:
    """归一化平台标识（ios-arm64 / macos-arm64 / linux-x86_64 …）。"""
    system = (_platform.system() or "").lower()
    machine = (_platform.machine() or "").lower()
    os_family = {
        "darwin": "macos", "linux": "linux", "ios": "ios",
        "windows": "windows", "android": "android",
    }.get(system, system or "unknown")
    arch = {"amd64": "x86_64", "x86_64": "x86_64", "arm64": "arm64", "aarch64": "arm64"}.get(machine, machine or "unknown")
    return f"{os_family}-{arch}"


class PythonModuleLoader:
    """Module Loader（方案 5.2 组件 6）。

    按 manifest 加载 Python 入口（``package.main:create_module``），
    加载前验证：runtime=python、nexora_api 版本区间、python 版本区间、
    平台匹配、依赖满足（对照包环境索引）。加载实例登记在 ``loaded``。
    """

    def __init__(self, *, host_api: str = "1.0") -> None:
        self.host_api = host_api
        self.loaded: Dict[str, Any] = {}

    def load(
        self,
        manifest: Any,
        *,
        sdk: Optional[Any] = None,
        package_index: Optional[Dict[str, str]] = None,
        platform_id: Optional[str] = None,
        host_python: Optional[str] = None,
    ) -> Any:
        from .python_manifest import PythonModuleManifest, check_manifest

        if not isinstance(manifest, PythonModuleManifest):
            raise ModuleLoadError(
                "manifest 必须为 PythonModuleManifest（先经 from_dict/load 校验）",
                module="python_runtime",
                suggestions=["使用 python_manifest.load_manifest_file 或 PythonModuleManifest.from_dict"],
            )
        ok, reasons = check_manifest(
            manifest,
            host_api=self.host_api,
            host_python=host_python or _platform.python_version(),
            platform=platform_id or current_platform_id(),
            available_packages=package_index or {},
        )
        if not ok:
            raise ModuleLoadError(
                f"manifest {manifest.id} 校验未通过：{'; '.join(reasons)}",
                module="python_runtime",
                details={"module_id": manifest.id, "reasons": reasons},
                suggestions=["修复 manifest 字段/依赖/平台声明后重试"],
            )

        mod_name, _, attr = manifest.entrypoint.partition(":")
        attr = attr or "create_module"
        try:
            module = importlib.import_module(mod_name)
            factory = getattr(module, attr, None)
        except ImportError as exc:
            raise ModuleLoadError(
                f"入口模块导入失败 {mod_name!r}：{exc}",
                module="python_runtime",
                details={"entrypoint": manifest.entrypoint},
                suggestions=["确认模块位于 sys.path/包环境内", "检查依赖是否已安装"],
            ) from exc
        if factory is None or not callable(factory):
            raise ModuleLoadError(
                f"入口工厂缺失：{mod_name}:{attr} 不可调用",
                module="python_runtime", details={"entrypoint": manifest.entrypoint})
        instance = factory(sdk)
        self.loaded[manifest.id] = instance
        return instance

    def unload(self, module_id: str) -> bool:
        return self.loaded.pop(module_id, None) is not None

    def loaded_ids(self) -> List[str]:
        return sorted(self.loaded)