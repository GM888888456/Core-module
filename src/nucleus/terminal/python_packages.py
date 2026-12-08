# -*- coding: utf-8 -*-
"""Python 包环境与包管理（方案 5.2 组件 7/8，方案 5.6）。

- ``PackageEnvironment``（组件 7）：包版本、依赖锁文件、安装目录、升级事务；
- ``NativeExtensionRegistry``（组件 8）：平台 wheel、ABI、架构、系统库依赖、
  签名状态；
- ``NexoraPackageManager``（方案 5.6）：解析 requirements/锁文件输入、
  确定性依赖图、带哈希锁文件、按平台/ABI/架构筛选、下载/校验/解包/安装/
  回滚、事务中断恢复、依赖冲突检测、离线导入、镜像与缓存、许可与安全公告
  元数据、安装脚本策略（禁止未经验证的任意安装脚本在高权限宿主上下文执行）。

包兼容分级（方案 5.6 表格）与 iOS 约束：不能把桌面 ``pip install`` 行为
原样复制到 iOS；不可安装包必须返回明确原因（无目标 wheel / 系统库缺失 /
平台 API 不存在 / 策略禁止 / ABI 不匹配）。验收标准是指定包能否被
解析、安装、导入、执行和卸载，而不是"支持 pip 命令"。
"""
from __future__ import annotations

import hashlib
import json
import shutil
import time
import uuid
import zipfile
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .python_embed import PythonRuntimeError
from .python_manifest import PackageDependency, version_satisfies

# ---------------------------------------------------------------------------
# 错误与拒绝原因（方案 5.6：不可安装包返回明确原因）
# ---------------------------------------------------------------------------


class PackageManagerError(PythonRuntimeError):
    kind = "package_manager"


class DependencyConflictError(PackageManagerError):
    kind = "dependency_conflict"


class InstallTransactionError(PackageManagerError):
    kind = "install_transaction"


#: 明确拒绝原因枚举（方案 5.6 iOS 包管理特别约束）。
REJECT_NO_TARGET_WHEEL = "no_target_wheel"
REJECT_MISSING_SYSTEM_LIBRARY = "missing_system_library"
REJECT_PLATFORM_API_UNAVAILABLE = "platform_api_unavailable"
REJECT_POLICY_FORBIDDEN = "policy_forbidden"
REJECT_ABI_MISMATCH = "abi_mismatch"
REJECT_TIER_UNSUPPORTED = "tier_unsupported"
REJECT_HASH_MISMATCH = "hash_mismatch"
REJECT_SCRIPT_POLICY = "install_script_policy"
REJECT_CONFLICT = "dependency_conflict"


class PackageTier(str, Enum):
    """包兼容分级（方案 5.6 表格 A–E）。"""

    PURE_PYTHON = "A"            # 纯 Python，不依赖平台二进制扩展
    ASYNCIO_NETWORK = "B"        # asyncio/网络库
    NATIVE_EXTENSION = "C"       # 原生扩展（C/C++/Rust）
    SYSTEM_API = "D"             # 系统 API 依赖（Linux 专属等）
    EXTERNAL_EXECUTABLE = "E"    # 外部可执行程序


#: 各分级在 iOS/iPadOS 上的支持结论（方案 5.6 表格）。
IOS_TIER_SUPPORT: Dict[str, str] = {
    PackageTier.PURE_PYTHON.value: "通常可移植；需验证文件/网络/子进程假设",
    PackageTier.ASYNCIO_NETWORK.value: "适配后支持；需验证事件循环、后台限制和 TLS/系统网络行为",
    PackageTier.NATIVE_EXTENSION.value: "必须提供 iOS arm64 可用构建并验证签名、链接和 ABI（受控构建流水线）",
    PackageTier.SYSTEM_API.value: "需要适配层或明确不支持",
    PackageTier.EXTERNAL_EXECUTABLE.value: "通常不能照搬；应以原生服务替代或标记不兼容",
}


@dataclass
class Rejection:
    """结构化拒绝原因（方案 5.6：明确原因，不静默失败）。"""

    code: str
    detail: str
    package: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"code": self.code, "detail": self.detail, "package": self.package}


# ---------------------------------------------------------------------------
# 平台目标 / wheel / 候选包
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PlatformTarget:
    """平台目标：platform_id / ABI / CPU 架构 / OS 家族（方案 5.6 筛选维度）。"""

    platform_id: str  # ios-arm64 / macos-arm64 / linux-x86_64 …
    abi: str          # cp310 …
    arch: str         # arm64 / x86_64
    os_family: str    # ios / macos / linux / windows / android

    @property
    def is_ios(self) -> bool:
        return self.os_family == "ios"


def current_platform_target() -> PlatformTarget:
    import platform as _platform
    import sys as _sys

    from .python_embed import current_platform_id

    vi = _sys.version_info
    return PlatformTarget(
        platform_id=current_platform_id(),
        abi=f"cp{vi[0]}{vi[1]}",
        arch={"amd64": "x86_64", "x86_64": "x86_64", "arm64": "arm64",
              "aarch64": "arm64"}.get((_platform.machine() or "").lower(),
                                     (_platform.machine() or "unknown").lower()),
        os_family={"darwin": "macos", "linux": "linux"}.get(
            (_platform.system() or "").lower(), "unknown"),
    )


@dataclass
class WheelInfo:
    """平台 wheel 元数据（方案 5.2 组件 8 / 5.6 筛选）。"""

    filename: str
    sha256: str = ""
    abi_tag: str = ""
    platform_tag: str = ""
    arch: str = ""
    signed: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "filename": self.filename, "sha256": self.sha256,
            "abi_tag": self.abi_tag, "platform_tag": self.platform_tag,
            "arch": self.arch, "signed": self.signed,
        }


@dataclass
class PackageCandidate:
    """可安装的包候选（来自索引/镜像/离线包）。"""

    name: str
    version: str
    tier: str = PackageTier.PURE_PYTHON.value
    dependencies: List[PackageDependency] = field(default_factory=list)
    wheel: Optional[WheelInfo] = None
    license: str = ""
    advisories: List[Dict[str, Any]] = field(default_factory=list)  # 安全公告元数据
    requires_python: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name, "version": self.version, "tier": self.tier,
            "dependencies": [d.to_dict() for d in self.dependencies],
            "wheel": self.wheel.to_dict() if self.wheel else None,
            "license": self.license, "advisories": list(self.advisories),
            "requires_python": self.requires_python,
        }


# ---------------------------------------------------------------------------
# 锁文件（方案 5.6：带哈希的确定性锁文件）
# ---------------------------------------------------------------------------


@dataclass
class LockEntry:
    name: str
    version: str
    sha256: str = ""
    tier: str = ""
    wheel_filename: str = ""
    requires_python: str = ""
    license: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name, "version": self.version, "sha256": self.sha256,
            "tier": self.tier, "wheel_filename": self.wheel_filename,
            "requires_python": self.requires_python, "license": self.license,
        }


@dataclass
class LockFile:
    """依赖锁文件：确定性条目 + 哈希（方案 5.6）。"""

    version: int = 1
    target: str = ""
    entries: List[LockEntry] = field(default_factory=list)
    generated_at: float = 0.0

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "LockFile":
        return cls(
            version=int(d.get("version", 1) or 1),
            target=str(d.get("target", "")),
            entries=[LockEntry(**{k: v for k, v in e.items()
                                  if k in ("name", "version", "sha256", "tier",
                                           "wheel_filename", "requires_python", "license")})
                     for e in (d.get("entries") or [])],
            generated_at=float(d.get("generated_at", 0.0) or 0.0),
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "version": self.version, "target": self.target,
            "entries": [e.to_dict() for e in self.entries],
            "generated_at": self.generated_at or time.time(),
        }

    def find(self, name: str) -> Optional[LockEntry]:
        for entry in self.entries:
            if entry.name == name:
                return entry
        return None

    def save(self, path: Path) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2),
                        encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> "LockFile":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


# ---------------------------------------------------------------------------
# 5.2.7 Package Environment：安装目录 / 锁文件 / 已装索引 / 升级事务
# ---------------------------------------------------------------------------


class PackageEnvironment:
    """Package Environment（方案 5.2 组件 7）。

    目录布局::

        <root>/
          site-packages/     # 已安装包（每包一个目录，原子换入）
          staging/           # 安装事务暂存区（中断可恢复）
          journals/          # 安装事务日志（JSONL，崩溃后恢复/清理）
          locks/             # 依赖锁文件（<module-or-env>.lock.json）
          cache/             # 下载缓存（镜像/离线包）
          registry.json      # 已装包索引 name → {version, path, installed_at}
    """

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.site_packages = self.root / "site-packages"
        self.staging = self.root / "staging"
        self.journals = self.root / "journals"
        self.locks = self.root / "locks"
        self.cache = self.root / "cache"
        self.registry_path = self.root / "registry.json"

    def ensure_layout(self) -> None:
        for d in (self.root, self.site_packages, self.staging, self.journals,
                  self.locks, self.cache):
            d.mkdir(parents=True, exist_ok=True)

    # -- 已装索引 --------------------------------------------------------------

    def _read_registry(self) -> Dict[str, Any]:
        if not self.registry_path.is_file():
            return {}
        try:
            return json.loads(self.registry_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return {}

    def _write_registry(self, registry: Dict[str, Any]) -> None:
        self.registry_path.write_text(
            json.dumps(registry, ensure_ascii=False, indent=2), encoding="utf-8")

    def installed_index(self) -> Dict[str, str]:
        """name → version（manifest 依赖校验用）。"""
        return {name: str(meta.get("version", ""))
                for name, meta in self._read_registry().items()}

    def installed_versions(self) -> Dict[str, Dict[str, Any]]:
        return dict(self._read_registry())

    def lock_path(self, name: str) -> Path:
        return self.locks / f"{name}.lock.json"

    # -- 升级事务（方案 5.2 组件 7：升级事务） ------------------------------------

    def upgrade_transaction(self, name: str, new_version: str) -> "_UpgradeTransaction":
        return _UpgradeTransaction(self, name, new_version)


class _UpgradeTransaction:
    """升级事务上下文：新目录暂存 → 原子换入 → 保留 .prev 供回滚。"""

    def __init__(self, env: PackageEnvironment, name: str, new_version: str) -> None:
        self._env = env
        self._name = name
        self._new_version = new_version
        self._final = env.site_packages / f"{name}-{new_version}"
        self._prev: Optional[Path] = None
        self._committed = False

    def __enter__(self) -> "_UpgradeTransaction":
        existing = sorted(p for p in self._env.site_packages.glob(f"{self._name}-*")
                          if not p.name.endswith(".prev"))
        if existing:
            self._prev = existing[-1]
        self._final.mkdir(parents=True, exist_ok=True)
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        if exc_type is None:
            self._committed = True
            self.commit()
        else:
            self.rollback()
        return False

    def commit(self) -> None:
        env = self._env
        registry = env._read_registry()
        if self._prev is not None and self._prev.exists():
            prev_final = env.site_packages / (self._prev.name + ".prev")
            if prev_final.exists():
                shutil.rmtree(prev_final)
            self._prev.rename(prev_final)  # 保留旧版供回滚
        registry[self._name] = {
            "version": self._new_version,
            "path": str(self._final),
            "installed_at": time.time(),
            "previous": self._prev.name if self._prev else None,
        }
        env._write_registry(registry)

    def rollback(self) -> None:
        if self._final.exists() and not self._committed:
            shutil.rmtree(self._final, ignore_errors=True)


# ---------------------------------------------------------------------------
# 5.2.8 Native Extension Registry
# ---------------------------------------------------------------------------


class NativeExtensionRegistry:
    """Native Extension Registry（方案 5.2 组件 8）。

    记录平台 wheel、ABI、架构、系统库依赖和签名状态；对 iOS 目标给出
    就绪缺口（无 arm64 wheel / 未签名 / 系统库依赖未声明等）。
    """

    def __init__(self, persist_path: Optional[Path] = None) -> None:
        self._records: Dict[str, Dict[str, Any]] = {}
        self._persist_path = Path(persist_path) if persist_path else None
        if self._persist_path and self._persist_path.is_file():
            try:
                self._records = json.loads(
                    self._persist_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                self._records = {}

    def register(self, name: str, *, version: str = "",
                 wheels: Optional[List[WheelInfo]] = None,
                 system_libraries: Optional[List[str]] = None,
                 signature_status: str = "unsigned",
                 build_pipeline: str = "") -> Dict[str, Any]:
        record = {
            "name": name,
            "version": version,
            "wheels": [w.to_dict() for w in (wheels or [])],
            "system_libraries": list(system_libraries or []),
            "signature_status": signature_status,  # unsigned/signed/verified/failed
            "build_pipeline": build_pipeline,
        }
        self._records[name] = record
        self.persist()
        return record

    def get(self, name: str) -> Optional[Dict[str, Any]]:
        return self._records.get(name)

    def all(self) -> Dict[str, Dict[str, Any]]:
        return dict(self._records)

    def ios_readiness(self) -> List[Dict[str, Any]]:
        """iOS 就绪缺口（方案 5.6：原生扩展须受控流水线构建并验证签名/链接/ABI）。"""
        gaps: List[Dict[str, Any]] = []
        for name, rec in sorted(self._records.items()):
            problems: List[str] = []
            arm64_wheels = [
                w for w in rec.get("wheels", [])
                if "ios" in str(w.get("platform_tag", "")) and w.get("arch") == "arm64"
            ]
            if not arm64_wheels:
                problems.append(REJECT_NO_TARGET_WHEEL)
            if rec.get("signature_status") != "verified":
                problems.append("signature_not_verified")
            if not rec.get("system_libraries"):
                problems.append("system_libraries_undeclared")
            if problems:
                gaps.append({"package": name, "gaps": problems, "record": rec})
        return gaps

    def persist(self) -> None:
        if self._persist_path is not None:
            self._persist_path.parent.mkdir(parents=True, exist_ok=True)
            self._persist_path.write_text(
                json.dumps(self._records, ensure_ascii=False, indent=2),
                encoding="utf-8")


# ---------------------------------------------------------------------------
# 兼容性检查（方案 5.6 分级 × iOS 约束）
# ---------------------------------------------------------------------------


class CompatibilityChecker:
    """按平台目标 + 兼容分级判定可安装性，返回明确拒绝原因。"""

    def __init__(self, target: PlatformTarget) -> None:
        self.target = target

    def check(self, candidate: PackageCandidate, *,
              verified_pipeline_build: bool = False) -> Tuple[bool, Optional[Rejection]]:
        tier = candidate.tier or PackageTier.PURE_PYTHON.value
        if self.target.is_ios:
            if tier == PackageTier.EXTERNAL_EXECUTABLE.value:
                return False, Rejection(
                    REJECT_TIER_UNSUPPORTED,
                    "E 级（外部可执行程序）在 iOS 通常不能照搬；应以原生服务替代",
                    candidate.name)
            if tier == PackageTier.SYSTEM_API.value:
                return False, Rejection(
                    REJECT_PLATFORM_API_UNAVAILABLE,
                    "D 级（系统 API 依赖）在 iOS 需要适配层或明确不支持",
                    candidate.name)
            if tier == PackageTier.NATIVE_EXTENSION.value:
                wheel = candidate.wheel
                if wheel is None:
                    return False, Rejection(
                        REJECT_NO_TARGET_WHEEL,
                        "C 级原生扩展缺少目标 wheel；须在受控构建流水线为 iOS arm64 构建",
                        candidate.name)
                if wheel.arch != self.target.arch or wheel.abi_tag != self.target.abi:
                    return False, Rejection(
                        REJECT_ABI_MISMATCH,
                        f"wheel ABI/架构不匹配：{wheel.abi_tag}/{wheel.arch} vs "
                        f"{self.target.abi}/{self.target.arch}", candidate.name)
                if not verified_pipeline_build and not wheel.signed:
                    return False, Rejection(
                        REJECT_POLICY_FORBIDDEN,
                        "C 级原生扩展须来自受控构建流水线并通过签名验证", candidate.name)
            # B 级：适配后支持（验证事件循环/后台/TLS）——不拒绝，记录验证要求。
            return True, None
        # 非 iOS：A/B 直接支持；C 需匹配 wheel；D/E 视平台允许情况。
        if tier == PackageTier.NATIVE_EXTENSION.value and candidate.wheel is None:
            return False, Rejection(
                REJECT_NO_TARGET_WHEEL,
                "C 级原生扩展需要目标平台 wheel", candidate.name)
        return True, None


# ---------------------------------------------------------------------------
# 安装事务（方案 5.6：下载/校验/解包/安装/回滚 + 中断恢复）
# ---------------------------------------------------------------------------


class _InstallJournal:
    """JSONL 事务日志：begin/phase/commit/abort，崩溃后可恢复或清理。"""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _append(self, event: str, **fields: Any) -> None:
        record = {"ts": time.time(), "event": event, **fields}
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    def begin(self, txn_id: str, packages: List[str]) -> None:
        self._append("begin", txn_id=txn_id, packages=packages)

    def phase(self, txn_id: str, package: str, phase: str, **fields: Any) -> None:
        self._append("phase", txn_id=txn_id, package=package, phase=phase, **fields)

    def commit(self, txn_id: str) -> None:
        self._append("commit", txn_id=txn_id)

    def abort(self, txn_id: str, reason: str) -> None:
        self._append("abort", txn_id=txn_id, reason=reason)

    @staticmethod
    def is_committed(path: Path) -> bool:
        """journal 是否已 commit（未 commit 的事务须恢复/清理）。"""
        committed = False
        began = False
        try:
            for line in Path(path).read_text(encoding="utf-8").splitlines():
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if rec.get("event") == "begin":
                    began = True
                elif rec.get("event") == "commit":
                    committed = True
                elif rec.get("event") == "abort":
                    return False
        except OSError:
            return False
        return began and committed


# ---------------------------------------------------------------------------
# NEXORA Package Manager（方案 5.6 主体）
# ---------------------------------------------------------------------------

#: 安装脚本策略：禁止未经验证的任意安装脚本在高权限宿主上下文执行。
ALLOW_INSTALL_SCRIPTS_DEFAULT = False


class NexoraPackageManager:
    """NEXORA Package Manager（方案 5.6）。

    用法（框架侧，数据平台/桌面）::

        pm = NexoraPackageManager(PackageEnvironment(root))
        lock = pm.generate_lock(specs, target, index)      # 确定性锁文件
        pm.install(lock, target, fetch=fetcher)            # 事务安装
        pm.recover_interrupted()                           # 崩溃后恢复

    用法（iOS 嵌入侧）：解析/锁定/筛选在受控构建流水线完成，设备侧只做
    ``import_offline``（随 App 交付的包）与卸载；任何动态获取都须遵循
    App Store 审核规则与签名要求（方案 5.6 iOS 特别约束）。
    """

    def __init__(
        self,
        env: PackageEnvironment,
        *,
        mirror_url: str = "",
        allow_install_scripts: bool = ALLOW_INSTALL_SCRIPTS_DEFAULT,
        fetcher: Optional[Callable[[PackageCandidate], bytes]] = None,
    ) -> None:
        self.env = env
        self.env.ensure_layout()
        self.mirror_url = mirror_url
        self.allow_install_scripts = allow_install_scripts
        self._fetcher = fetcher
        self._indexes: Dict[str, List[PackageCandidate]] = {}

    # -- 索引注册（镜像/缓存/离线来源统一入口） ------------------------------------

    def register_index(self, candidates: List[PackageCandidate]) -> None:
        for cand in candidates:
            self._indexes.setdefault(cand.name, []).append(cand)
        for name in self._indexes:
            # 确定性排序：版本降序 → tier → wheel 文件名（解析结果可复现）。
            self._indexes[name].sort(
                key=lambda c: _version_desc_key(c.version), reverse=True)

    def _candidates(self, name: str) -> List[PackageCandidate]:
        return list(self._indexes.get(name, []))

    # -- 解析：确定性依赖图 + 冲突检测（方案 5.6） ----------------------------------

    def resolve(
        self,
        specs: List[PackageDependency],
        target: PlatformTarget,
        *,
        checker: Optional[CompatibilityChecker] = None,
        verified_pipeline_builds: Optional[set] = None,
    ) -> List[PackageCandidate]:
        """解析传递依赖，生成确定性依赖图；冲突抛 ``DependencyConflictError``。"""
        checker = checker or CompatibilityChecker(target)
        verified = verified_pipeline_builds or set()
        chosen: Dict[str, Tuple[PackageCandidate, List[PackageDependency]]] = {}
        queue: List[PackageDependency] = sorted(
            specs, key=lambda d: d.name)  # 确定性：按名称排序入队
        while queue:
            spec = queue.pop(0)
            existing = chosen.get(spec.name)
            if existing is not None:
                prev_cand, prev_specs = existing
                if not version_satisfies(prev_cand.version, spec.version):
                    raise DependencyConflictError(
                        f"依赖冲突：{spec.name} 同时要求 {spec.version!r} 与已选 "
                        f"{prev_cand.version!r}（来自 {prev_specs}）",
                        module="python_runtime",
                        details={"package": spec.name,
                                 "new_spec": spec.version,
                                 "chosen": prev_cand.version},
                        suggestions=["放宽版本区间", "或引入兼容版本后重新锁定"],
                    )
                continue
            match = self._pick(spec, target, checker, verified)
            if match is None:
                raise PackageManagerError(
                    f"无法解析依赖：{spec.name} 要求 {spec.version or '任意版本'}"
                    f"（目标 {target.platform_id}）",
                    module="python_runtime",
                    details={"package": spec.name, "spec": spec.version,
                             "target": target.platform_id},
                    suggestions=["检查索引/镜像是否含该包", "检查平台 wheel 与 ABI 匹配"],
                )
            chosen[spec.name] = (match, [spec.version] if spec.version else ["*"])
            for dep in match.dependencies:
                queue.append(dep)
            queue.sort(key=lambda d: d.name)
        return [cand for cand, _ in chosen.values()]

    def _pick(
        self,
        spec: PackageDependency,
        target: PlatformTarget,
        checker: CompatibilityChecker,
        verified: set,
    ) -> Optional[PackageCandidate]:
        for cand in self._candidates(spec.name):
            if spec.version and not version_satisfies(cand.version, spec.version):
                continue
            if cand.requires_python and not version_satisfies(_host_python(), cand.requires_python):
                continue
            ok, _rej = checker.check(cand, verified_pipeline_build=cand.name in verified)
            if ok:
                return cand
        return None

    # -- 锁文件（方案 5.6：带哈希） --------------------------------------------------

    def generate_lock(
        self,
        specs: List[PackageDependency],
        target: PlatformTarget,
        **resolve_kwargs: Any,
    ) -> LockFile:
        resolved = self.resolve(specs, target, **resolve_kwargs)
        entries = [
            LockEntry(
                name=c.name, version=c.version,
                sha256=(c.wheel.sha256 if c.wheel else ""),
                tier=c.tier,
                wheel_filename=(c.wheel.filename if c.wheel else ""),
                requires_python=c.requires_python, license=c.license,
            )
            for c in sorted(resolved, key=lambda c: c.name)
        ]
        return LockFile(version=1, target=target.platform_id, entries=entries,
                        generated_at=time.time())

    # -- 安装事务 -------------------------------------------------------------------

    def install(
        self,
        source: Any,
        target: PlatformTarget,
        *,
        fetch: Optional[Callable[[PackageCandidate], bytes]] = None,
        verified_pipeline_builds: Optional[set] = None,
    ) -> Dict[str, Any]:
        """按锁文件/候选列表执行安装事务；失败回滚，中断可恢复。

        ``source`` 为 ``LockFile`` 或 ``List[PackageCandidate]``。
        ``fetch(candidate) -> bytes`` 提供下载（缺省时尝试本地缓存/镜像）。
        """
        verified = verified_pipeline_builds or set()
        checker = CompatibilityChecker(target)
        if isinstance(source, LockFile):
            candidates = self._candidates_from_lock(source)
        else:
            candidates = list(source)
        txn_id = "txn-" + uuid.uuid4().hex[:12]
        journal = _InstallJournal(self.env.journals / f"{txn_id}.jsonl")
        journal.begin(txn_id, [c.name for c in candidates])

        installed: List[Dict[str, Any]] = []
        staged: List[Path] = []
        try:
            for cand in candidates:
                ok, rej = checker.check(cand, verified_pipeline_build=cand.name in verified)
                if not ok:
                    raise InstallTransactionError(
                        f"包 {c.name} 不可安装：{rej.code} — {rej.detail}",
                        module="python_runtime",
                        details={"package": cand.name, "rejection": rej.to_dict()},
                        suggestions=["按拒绝原因修复（换 wheel/适配层/原生服务替代）"],
                    )
                payload = (fetch or self._default_fetch)(cand)
                expected = cand.wheel.sha256 if (cand.wheel and cand.wheel.sha256) else ""
                if expected and hashlib.sha256(payload).hexdigest() != expected:
                    raise InstallTransactionError(
                        f"包 {cand.name} 哈希校验失败（期望 {expected[:12]}…）",
                        module="python_runtime",
                        details={"package": cand.name, "code": REJECT_HASH_MISMATCH},
                        suggestions=["重新从镜像/离线源获取", "检查锁文件哈希"],
                    )
                self._maybe_run_install_scripts(cand, payload)
                dest_dir = self.env.site_packages / f"{cand.name}-{cand.version}"
                stage_dir = self.env.staging / f"{txn_id}-{cand.name}-{cand.version}"
                stage_dir.mkdir(parents=True, exist_ok=True)
                self._unpack(payload, stage_dir)
                staged.append(stage_dir)
                journal.phase(txn_id, cand.name, "unpacked", stage=str(stage_dir))
                if dest_dir.exists():
                    shutil.rmtree(dest_dir)
                stage_dir.rename(dest_dir)  # 原子换入（同卷 rename）
                journal.phase(txn_id, cand.name, "installed", path=str(dest_dir))
                installed.append({"name": cand.name, "version": cand.version,
                                  "path": str(dest_dir)})
            registry = self.env._read_registry()
            for item in installed:
                registry[item["name"]] = {
                    "version": item["version"], "path": item["path"],
                    "installed_at": time.time(), "target": target.platform_id,
                }
            self.env._write_registry(registry)
            journal.commit(txn_id)
            return {"txn_id": txn_id, "installed": installed, "target": target.platform_id}
        except Exception as exc:
            # 回滚：清除暂存、已换入目录与注册表残留；journal 记录 abort。
            for stage_dir in staged:
                shutil.rmtree(stage_dir, ignore_errors=True)
            for item in installed:
                shutil.rmtree(Path(item["path"]), ignore_errors=True)
            self.env._write_registry(self.env._read_registry())  # 注册表未提交则无变化
            journal.abort(txn_id, str(exc))
            if isinstance(exc, InstallTransactionError):
                raise
            raise InstallTransactionError(
                f"安装事务失败已回滚：{exc}", module="python_runtime",
                details={"txn_id": txn_id, "cause": type(exc).__name__}) from exc

    def _candidates_from_lock(self, lock: LockFile) -> List[PackageCandidate]:
        out: List[PackageCandidate] = []
        for entry in lock.entries:
            cands = [c for c in self._candidates(entry.name) if c.version == entry.version]
            if not cands:
                raise PackageManagerError(
                    f"锁文件条目 {entry.name}=={entry.version} 在索引中不存在",
                    module="python_runtime",
                    details={"package": entry.name, "version": entry.version})
            out.append(cands[0])
        return out

    def _default_fetch(self, cand: PackageCandidate) -> bytes:
        """默认获取：缓存命中 → 镜像（若配置）；否则明确失败。"""
        cache_file = self.env.cache / (cand.wheel.filename if cand.wheel
                                       else f"{cand.name}-{cand.version}.whl")
        if cache_file.is_file():
            return cache_file.read_bytes()
        if self.mirror_url and cand.wheel:
            # 镜像下载在框架侧由网络层（方案 4.9）承担；此处给出明确边界。
            raise PackageManagerError(
                f"需要网络下载 {cand.name} {cand.version}（镜像 {self.mirror_url}）；"
                "请提供 fetch 回调或预置缓存/离线包",
                module="python_runtime",
                details={"package": cand.name, "mirror": self.mirror_url,
                         "code": REJECT_NO_TARGET_WHEEL if not cand.wheel else ""},
            )
        raise PackageManagerError(
            f"无可用来源：{cand.name} {cand.version}（无缓存、无镜像、无 fetch）",
            module="python_runtime",
            details={"package": cand.name, "version": cand.version})

    def _maybe_run_install_scripts(self, cand: PackageCandidate, payload: bytes) -> None:
        """安装脚本策略（方案 5.6：禁止未经验证的任意安装脚本）。"""
        if not self.allow_install_scripts:
            return  # 默认不执行任何安装脚本
        signature = cand.wheel.signed if cand.wheel else False
        if not signature:
            raise InstallTransactionError(
                f"包 {cand.name} 含安装脚本但未通过签名验证，策略禁止执行",
                module="python_runtime",
                details={"package": cand.name, "code": REJECT_SCRIPT_POLICY},
                suggestions=["使用已签名来源", "或保持 allow_install_scripts=False"],
            )

    @staticmethod
    def _unpack(payload: bytes, dest: Path) -> None:
        """解包 wheel（zip）；非 zip 内容按单文件安装处理。"""
        try:
            import io

            with zipfile.ZipFile(io.BytesIO(payload)) as zf:
                zf.extractall(dest)
        except zipfile.BadZipFile:
            (dest / "payload.bin").write_bytes(payload)

    # -- 事务中断恢复（方案 5.6） ------------------------------------------------------

    def recover_interrupted(self) -> List[Dict[str, Any]]:
        """扫描 journals：未 commit 的事务清理暂存并标记；已 commit 的跳过。"""
        results: List[Dict[str, Any]] = []
        for journal_path in sorted(self.env.journals.glob("*.jsonl")):
            if _InstallJournal.is_committed(journal_path):
                continue
            txn_id = journal_path.stem
            cleaned = 0
            for stage in self.env.staging.glob(f"{txn_id}-*"):
                shutil.rmtree(stage, ignore_errors=True)
                cleaned += 1
            journal = _InstallJournal(journal_path)
            journal.abort(txn_id, "recovered: interrupted transaction cleaned")
            results.append({"txn_id": txn_id, "staging_cleaned": cleaned})
        return results

    # -- 卸载 / 离线导入 -----------------------------------------------------------------

    def uninstall(self, name: str) -> Dict[str, Any]:
        registry = self.env._read_registry()
        meta = registry.pop(name, None)
        if meta is None:
            raise PackageManagerError(
                f"包 {name} 未安装", module="python_runtime")
        path = Path(meta.get("path", ""))
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        self.env._write_registry(registry)
        return {"removed": name, "path": str(path)}

    def import_offline(
        self,
        wheel_path: Path,
        target: PlatformTarget,
        *,
        candidate: Optional[PackageCandidate] = None,
        expected_sha256: str = "",
    ) -> Dict[str, Any]:
        """离线包导入（方案 5.6）：校验哈希/签名/分级后安装；明确拒绝原因。"""
        wheel_path = Path(wheel_path)
        if not wheel_path.is_file():
            raise PackageManagerError(
                f"离线包不存在：{wheel_path}", module="python_runtime")
        payload = wheel_path.read_bytes()
        digest = hashlib.sha256(payload).hexdigest()
        if expected_sha256 and digest != expected_sha256:
            raise InstallTransactionError(
                "离线包哈希不匹配", module="python_runtime",
                details={"code": REJECT_HASH_MISMATCH, "expected": expected_sha256,
                         "actual": digest})
        cand = candidate or PackageCandidate(
            name=wheel_path.stem.split("-")[0],
            version=_version_from_wheel_name(wheel_path.name),
            wheel=WheelInfo(filename=wheel_path.name, sha256=digest),
        )
        ok, rej = CompatibilityChecker(target).check(cand)
        if not ok:
            raise InstallTransactionError(
                f"离线包不可安装到 {target.platform_id}：{rej.code} — {rej.detail}",
                module="python_runtime", details={"rejection": rej.to_dict()})
        return self.install([cand], target, fetch=lambda _c: payload)


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------


def _host_python() -> str:
    import sys

    vi = sys.version_info
    return f"{vi[0]}.{vi[1]}.{vi[2]}"


def _version_desc_key(version: str) -> Tuple[int, ...]:
    from .python_manifest import _version_tuple

    return _version_tuple(version)


def _version_from_wheel_name(filename: str) -> str:
    # wheel 名形如 name-version(-…)-….whl；取第二段作版本近似。
    parts = filename.split("-")
    return parts[1] if len(parts) >= 2 else "0.0.0"


__all__ = [
    "PackageTier", "IOS_TIER_SUPPORT", "Rejection", "PlatformTarget",
    "current_platform_target", "WheelInfo", "PackageCandidate", "LockEntry",
    "LockFile", "PackageEnvironment", "NativeExtensionRegistry",
    "CompatibilityChecker", "NexoraPackageManager", "PackageManagerError",
    "DependencyConflictError", "InstallTransactionError",
    "REJECT_NO_TARGET_WHEEL", "REJECT_MISSING_SYSTEM_LIBRARY",
    "REJECT_PLATFORM_API_UNAVAILABLE", "REJECT_POLICY_FORBIDDEN",
    "REJECT_ABI_MISMATCH", "REJECT_TIER_UNSUPPORTED", "REJECT_HASH_MISMATCH",
    "REJECT_SCRIPT_POLICY", "REJECT_CONFLICT",
]