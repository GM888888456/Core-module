# -*- coding: utf-8 -*-
"""Python 模块 manifest（方案 5.5）：对接 NEXORA 模块系统。

方案 5.5 建议 manifest 至少包含 id/name/version/runtime/entrypoint/
nexora_api/python/platforms/permissions/dependencies；并要求支持依赖锁定、
平台 wheel 约束、模块签名、文件摘要、许可证、来源仓库、最低宿主版本、
资源预算和可选能力声明。本模块把这些字段正式定义并版本化
（``PYTHON_MODULE_SCHEMA_VERSION``），schema 变更须递增版本号。

与 NEXORA 插件系统（``plugin_system.PluginManifest``，方案 4.7）的关系：
Python 模块 manifest 是插件 manifest 在 runtime=python 上的超集——
``id/version/permissions/entry`` 语义对齐，另加 runtime 判别字段与
Python 生态字段（python 版本区间、包依赖、wheel 约束、lock）。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .errors import ValidationError

#: manifest schema 版本（字段变更须递增；加载器拒绝高于自身的版本）。
PYTHON_MODULE_SCHEMA_VERSION = 1

#: runtime 判别字段固定值（方案 5.5：runtime: python）。
PYTHON_MODULE_RUNTIME = "python"

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_]*(?:\.[a-z0-9][a-z0-9_]*)*$")
_ENTRY_RE = re.compile(r"^[A-Za-z_][\w.]*(:[A-Za-z_]\w*)?$")
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(?:[-+][\w.]+)?$")


# ---------------------------------------------------------------------------
# 版本区间（与 plugin_system.dependency_satisfied 同语义，作用于单版本）
# ---------------------------------------------------------------------------


def _version_tuple(v: str) -> Tuple[int, ...]:
    parts = []
    for chunk in re.split(r"[.\-+]", str(v).strip()):
        m = re.match(r"^(\d+)", chunk)
        parts.append(int(m.group(1)) if m else 0)
    return tuple(parts) or (0,)


def version_satisfies(version: str, spec: str) -> bool:
    """单版本对区间的判定：支持 >=x, <=x, ==x, >x, <x 逗号组合；空串=任意。"""
    spec = (spec or "").strip()
    if not spec:
        return True
    ver = _version_tuple(version)
    for clause in spec.split(","):
        clause = clause.strip()
        if not clause:
            continue
        m = re.match(r"^(>=|<=|==|>|<|~=)?\s*(.+)$", clause)
        if not m:
            return False
        op, target = m.group(1) or "==", _version_tuple(m.group(2))
        checks = {
            ">=": ver >= target, "<=": ver <= target, "==": ver == target,
            ">": ver > target, "<": ver < target, "~=": ver >= target,
        }
        if not checks[op]:
            return False
    return True


# ---------------------------------------------------------------------------
# 子结构
# ---------------------------------------------------------------------------


@dataclass
class PackageDependency:
    """包依赖（方案 5.5 dependencies；tier 为方案 5.6 兼容分级可选声明）。"""

    name: str
    version: str = ""  # 版本区间，如 ">=1.2,<2"
    tier: str = ""     # A/B/C/D/E（方案 5.6 包兼容分级，可选）

    @classmethod
    def from_dict(cls, d: Any) -> "PackageDependency":
        if isinstance(d, str):
            return cls(name=d)
        return cls(
            name=str(d.get("name", "")),
            version=str(d.get("version", "") or ""),
            tier=str(d.get("tier", "") or ""),
        )

    def to_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"name": self.name}
        if self.version:
            out["version"] = self.version
        if self.tier:
            out["tier"] = self.tier
        return out


@dataclass
class ResourceBudget:
    """资源预算（方案 5.5：manifest 应支持资源预算声明）。"""

    max_memory_mb: int = 0
    max_cpu_seconds: float = 0.0
    max_concurrent_tasks: int = 0

    @classmethod
    def from_dict(cls, d: Optional[Dict[str, Any]]) -> "ResourceBudget":
        d = d or {}
        return cls(
            max_memory_mb=int(d.get("max_memory_mb", 0) or 0),
            max_cpu_seconds=float(d.get("max_cpu_seconds", 0) or 0),
            max_concurrent_tasks=int(d.get("max_concurrent_tasks", 0) or 0),
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "max_memory_mb": self.max_memory_mb,
            "max_cpu_seconds": self.max_cpu_seconds,
            "max_concurrent_tasks": self.max_concurrent_tasks,
        }


# ---------------------------------------------------------------------------
# manifest 主体
# ---------------------------------------------------------------------------


@dataclass
class PythonModuleManifest:
    """Python 模块 manifest（方案 5.5，schema 版本化）。"""

    schema_version: int = PYTHON_MODULE_SCHEMA_VERSION
    id: str = ""
    name: str = ""
    version: str = "0.0.0"
    runtime: str = PYTHON_MODULE_RUNTIME
    entrypoint: str = ""                 # package.main:create_module
    nexora_api: str = ">=1.0,<2.0"       # 宿主 NEXORA API 版本区间
    python: str = ""                     # 解释器版本区间，如 ">=3.10,<3.14"
    platforms: List[str] = field(default_factory=list)   # ios-arm64 / macos-arm64 / …
    permissions: List[str] = field(default_factory=list)  # llm.invoke / storage.read / …
    dependencies: List[PackageDependency] = field(default_factory=list)
    # -- 方案 5.5 扩展字段：依赖锁定 / wheel 约束 / 签名 / 摘要 / 许可 / 来源 /
    #    最低宿主版本 / 资源预算 / 可选能力 ----------------------------------
    lock_file: str = ""                  # 依赖锁文件（相对模块根）
    lock_hash: str = ""                  # 锁文件 sha256（完整性）
    wheel_constraints: Dict[str, Any] = field(default_factory=dict)
    # 例：{"only_binary": true, "require_abi": ["cp310"], "reject_tiers": ["D", "E"]}
    signature: Dict[str, Any] = field(default_factory=dict)
    # 例：{"algorithm": "ed25519", "value": "...", "verified": false}
    file_digests: Dict[str, str] = field(default_factory=dict)  # 路径 → sha256
    license: str = ""                    # SPDX 标识，如 "Apache-2.0"
    repository: str = ""                 # 来源仓库 URL
    min_host_version: str = "1.0"        # 最低宿主（NEXORA Core）版本
    resource_budget: ResourceBudget = field(default_factory=ResourceBudget)
    capabilities: List[str] = field(default_factory=list)  # streaming/background/…（可选能力声明）
    raw: Dict[str, Any] = field(default_factory=dict)

    # -- 构造与校验 -----------------------------------------------------------

    @classmethod
    def from_dict(cls, d: Dict[str, Any], *, source_path: str = "") -> "PythonModuleManifest":
        d = dict(d or {})
        schema_version = int(d.get("schema_version", 1) or 1)
        if schema_version > PYTHON_MODULE_SCHEMA_VERSION:
            raise ValidationError(
                f"manifest schema {schema_version} 高于当前支持 {PYTHON_MODULE_SCHEMA_VERSION}",
                module="python_manifest",
                suggestions=["升级框架或降低 manifest schema_version"],
                details={"schema_version": schema_version},
            )
        deps_raw = d.get("dependencies") or []
        deps: List[PackageDependency] = []
        if isinstance(deps_raw, dict):  # 兼容 {name: version} 简写
            deps = [PackageDependency(name=str(k), version=str(v or "")) for k, v in deps_raw.items()]
        else:
            deps = [PackageDependency.from_dict(x) for x in deps_raw]
        m = cls(
            schema_version=schema_version,
            id=str(d.get("id") or Path(source_path).parent.name or ""),
            name=str(d.get("name", "") or ""),
            version=str(d.get("version", "0.0.0") or "0.0.0"),
            runtime=str(d.get("runtime", PYTHON_MODULE_RUNTIME) or PYTHON_MODULE_RUNTIME),
            entrypoint=str(d.get("entrypoint") or d.get("entry") or ""),
            nexora_api=str(d.get("nexora_api", ">=1.0,<2.0") or ">=1.0,<2.0"),
            python=str(d.get("python", "") or ""),
            platforms=[str(p) for p in (d.get("platforms") or [])],
            permissions=[str(p) for p in (d.get("permissions") or [])],
            dependencies=deps,
            lock_file=str(d.get("lock_file") or d.get("lock") or ""),
            lock_hash=str(d.get("lock_hash") or ""),
            wheel_constraints=dict(d.get("wheel_constraints") or {}),
            signature=dict(d.get("signature") or {}),
            file_digests={str(k): str(v) for k, v in (d.get("file_digests") or {}).items()},
            license=str(d.get("license") or ""),
            repository=str(d.get("repository") or d.get("repo") or ""),
            min_host_version=str(d.get("min_host_version", "1.0") or "1.0"),
            resource_budget=ResourceBudget.from_dict(d.get("resource_budget")),
            capabilities=[str(c) for c in (d.get("capabilities") or [])],
            raw=d,
        )
        m.validate()
        return m

    def validate(self) -> None:
        """字段级校验（方案 5.5：schema 在代码中正式定义并版本化）。"""
        problems: List[str] = []
        if not self.id or not _ID_RE.match(self.id):
            problems.append(f"id 非法（需小写点分标识）：{self.id!r}")
        if self.runtime != PYTHON_MODULE_RUNTIME:
            problems.append(f"runtime 必须为 {PYTHON_MODULE_RUNTIME!r}，当前 {self.runtime!r}")
        if not _VERSION_RE.match(self.version):
            problems.append(f"version 需为 semver：{self.version!r}")
        if not self.entrypoint or not _ENTRY_RE.match(self.entrypoint):
            problems.append(f"entrypoint 需为 module.path:attr 形式：{self.entrypoint!r}")
        for dep in self.dependencies:
            if not dep.name:
                problems.append("存在缺少 name 的依赖项")
        if problems:
            raise ValidationError(
                "manifest 校验失败：" + "；".join(problems),
                module="python_manifest",
                details={"module_id": self.id, "problems": problems},
            )

    def to_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "schema_version": self.schema_version,
            "id": self.id,
            "name": self.name,
            "version": self.version,
            "runtime": self.runtime,
            "entrypoint": self.entrypoint,
            "nexora_api": self.nexora_api,
            "python": self.python,
            "platforms": list(self.platforms),
            "permissions": list(self.permissions),
            "dependencies": [dep.to_dict() for dep in self.dependencies],
            "lock_file": self.lock_file,
            "lock_hash": self.lock_hash,
            "wheel_constraints": dict(self.wheel_constraints),
            "signature": dict(self.signature),
            "file_digests": dict(self.file_digests),
            "license": self.license,
            "repository": self.repository,
            "min_host_version": self.min_host_version,
            "resource_budget": self.resource_budget.to_dict(),
            "capabilities": list(self.capabilities),
        }
        return {k: v for k, v in out.items() if v not in ("", {}, [], 0, 0.0)} or out

    @classmethod
    def discover(cls, path: Path) -> Optional["PythonModuleManifest"]:
        """在目录中查找 manifest 文件（nexora.python.yaml / manifest.json）。"""
        for name in ("nexora.python.yaml", "nexora.python.yml", "manifest.json", "python_manifest.json"):
            candidate = Path(path) / name
            if candidate.is_file():
                try:
                    return load_manifest_file(candidate)
                except ValidationError:
                    raise
                except Exception:  # noqa: BLE001 - 损坏 manifest 视为不存在
                    return None
        return None


# ---------------------------------------------------------------------------
# 加载与兼容检查
# ---------------------------------------------------------------------------


def _coerce_scalar(value: str) -> Any:
    """标量强制：纯整数→int，true/false/yes/no→bool，null/~→None，其余→str。

    版本串（如 ``1.0.0``、``">=3.10,<3.14"``）保持字符串；数值型字段由
    ``ResourceBudget``/``from_dict`` 显式 cast，故此处不做 float 强转。
    """
    v = value.strip()
    if (v.startswith('"') and v.endswith('"')) or (v.startswith("'") and v.endswith("'")):
        return v[1:-1]
    if re.match(r"^-?\d+$", v):
        return int(v)
    low = v.lower()
    if low in ("true", "yes"):
        return True
    if low in ("false", "no"):
        return False
    if low in ("null", "~", ""):
        return None
    return v


def _parse_manifest_yaml(text: str) -> Dict[str, Any]:
    """manifest 子集 YAML 解析（键值/嵌套字典/标量列表/字典列表）。

    覆盖方案 5.5 示例结构（``platforms:`` 标量列表、``dependencies:``
    字典列表、``resource_budget:`` 嵌套字典）；不依赖第三方 YAML 库。
    """
    lines: List[Tuple[int, str]] = []
    for raw in text.splitlines():
        if not raw.strip() or raw.strip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        lines.append((indent, raw.strip()))
    idx = 0

    def parse_mapping(indent: int) -> Dict[str, Any]:
        nonlocal idx
        result: Dict[str, Any] = {}
        while idx < len(lines):
            cur_indent, cur_text = lines[idx]
            if cur_indent < indent or cur_text.startswith("- "):
                break
            key, _, value = cur_text.partition(":")
            key = key.strip().strip("'\"")
            value = value.strip()
            idx += 1
            if value == "":
                if idx < len(lines) and lines[idx][0] > indent:
                    child_indent = lines[idx][0]
                    result[key] = (parse_list(child_indent)
                                   if lines[idx][1].startswith("- ")
                                   else parse_mapping(child_indent))
                else:
                    result[key] = {}
            else:
                result[key] = _coerce_scalar(value)
        return result

    def parse_list(indent: int) -> List[Any]:
        nonlocal idx
        result: List[Any] = []
        while idx < len(lines):
            cur_indent, cur_text = lines[idx]
            if cur_indent < indent or not cur_text.startswith("- "):
                break
            item_text = cur_text[2:].strip()
            idx += 1
            item_indent = indent + 2  # "- " 之后续接键的对齐列
            if ":" in item_text and not item_text.startswith(('"', "'")):
                item: Dict[str, Any] = {}
                k, _, v = item_text.partition(":")
                k = k.strip().strip("'\"")
                v = v.strip()
                if v == "":
                    if idx < len(lines) and lines[idx][0] > item_indent:
                        item[k] = parse_mapping(lines[idx][0])
                    else:
                        item[k] = {}
                else:
                    item[k] = _coerce_scalar(v)
                while (idx < len(lines) and lines[idx][0] == item_indent
                       and not lines[idx][1].startswith("- ")):
                    sk, _, sv = lines[idx][1].partition(":")
                    sk = sk.strip().strip("'\"")
                    sv = sv.strip()
                    idx += 1
                    if sv == "":
                        if idx < len(lines) and lines[idx][0] > item_indent:
                            item[sk] = parse_mapping(lines[idx][0])
                        else:
                            item[sk] = {}
                    else:
                        item[sk] = _coerce_scalar(sv)
                result.append(item)
            else:
                result.append(_coerce_scalar(item_text))
        return result

    if not lines:
        return {}
    first_indent = lines[0][0]
    if lines[0][1].startswith("- "):
        return cast_list(parse_list(first_indent))
    return cast_dict(parse_mapping(first_indent))


def cast_dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def cast_list(value: Any) -> List[Any]:
    return value if isinstance(value, list) else []


def load_manifest_file(path: Path) -> PythonModuleManifest:
    """加载 manifest 文件：JSON 或 manifest 子集 YAML（自含解析器）。"""
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    stripped = text.lstrip()
    if path.suffix == ".json" or stripped.startswith("{"):
        data = json.loads(text)
    else:
        data = _parse_manifest_yaml(text)
    if not isinstance(data, dict):
        raise ValidationError(
            f"manifest 文件 {path} 顶层需为映射", module="python_manifest")
    return PythonModuleManifest.from_dict(data, source_path=str(path))


def check_manifest(
    manifest: PythonModuleManifest,
    *,
    host_api: str,
    host_python: str,
    platform: str,
    available_packages: Dict[str, str],
) -> Tuple[bool, List[str]]:
    """加载前综合校验（方案 5.2 组件 6：验证 API 版本/依赖）。

    返回 ``(ok, reasons)``：reasons 为非空失败原因列表（结构化，可诊断）。
    """
    reasons: List[str] = []
    if manifest.runtime != PYTHON_MODULE_RUNTIME:
        reasons.append(f"runtime={manifest.runtime!r} ≠ python")
    if not version_satisfies(host_api, manifest.nexora_api):
        reasons.append(
            f"nexora_api 不兼容：host {host_api!r} 不满足 {manifest.nexora_api!r}")
    if manifest.python and not version_satisfies(host_python, manifest.python):
        reasons.append(
            f"python 版本不兼容：host {host_python!r} 不满足 {manifest.python!r}")
    if manifest.platforms and platform not in manifest.platforms:
        reasons.append(
            f"平台不匹配：当前 {platform!r} 不在 {manifest.platforms}")
    for dep in manifest.dependencies:
        available = available_packages.get(dep.name)
        if available is None:
            reasons.append(f"依赖缺失：{dep.name}（要求 {dep.version or '任意版本'}）")
        elif dep.version and not version_satisfies(available, dep.version):
            reasons.append(
                f"依赖版本不满足：{dep.name} 可用 {available!r}，要求 {dep.version!r}")
    return (not reasons), reasons


__all__ = [
    "PYTHON_MODULE_SCHEMA_VERSION", "PYTHON_MODULE_RUNTIME",
    "PackageDependency", "ResourceBudget", "PythonModuleManifest",
    "version_satisfies", "load_manifest_file", "check_manifest",
]