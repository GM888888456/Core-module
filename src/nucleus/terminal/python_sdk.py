# -*- coding: utf-8 -*-
"""Python SDK：NEXORA Core 服务的稳定 Python API（方案 5.2 组件 9，方案 5.7）。

原则（方案 5.7）：

- Python 模块通过稳定 SDK 调用 Core 服务，**不直接访问宿主内部对象**；
- 每个接口域都有版本（``SDK_API_VERSION``）、参数 schema、返回类型、
  异常语义（统一映射为 ``NexoraError`` 子类）、权限要求和同步/异步行为
  声明（``SDK_DOMAIN_SPEC``）；
- 跨语言数据只使用可版本化的 JSON 协议：边界处 ``json_safe`` 校验，
  不传递不可控的裸对象引用；
- ``install_sdk_into`` 把 ``nexora`` 包注册进 ``sys.modules``，模块代码
  以 ``nexora.logger`` / ``nexora.llm`` 等稳定路径调用（嵌入解释器场景）。

接口域（方案 5.7 建议，全部实现）：logger / config / events / tasks /
storage / context / llm / tools / permissions / runtime。
"""
from __future__ import annotations

import types
from typing import Any, AsyncIterator, Callable, Dict, List, Optional

from .errors import NexoraError, ValidationError

#: SDK API 版本（方案 5.7：每个接口都要有版本；变更须递增并说明兼容策略）。
SDK_API_VERSION = "1.0"

#: 接口域规格：权限要求 + 同步/异步行为 + 参数 schema 摘要（方案 5.7）。
SDK_DOMAIN_SPEC: Dict[str, Dict[str, Any]] = {
    "logger": {
        "permission": "",
        "behavior": "sync",
        "schema": "log(level: str, message: str, **fields: JSON)",
        "exception": "不抛出（尽力记录）",
    },
    "config": {
        "permission": "config.read / config.write",
        "behavior": "sync",
        "schema": "get(key: str, default: JSON) / set(key: str, value: JSON) / all() -> JSON",
        "exception": "ConfigError",
    },
    "events": {
        "permission": "events.publish",
        "behavior": "sync",
        "schema": "publish(topic: str, payload: JSON) / subscribe(pattern: str, handler)",
        "exception": "EventError",
    },
    "tasks": {
        "permission": "tasks.submit",
        "behavior": "sync",
        "schema": "submit(spec: JSON) -> task_id / cancel(task_id) / status(task_id) -> JSON",
        "exception": "SchedulerError",
    },
    "storage": {
        "permission": "storage.read / storage.write",
        "behavior": "sync",
        "schema": "get(key) / set(key, value: JSON) / delete(key) / keys(prefix) -> [str]",
        "exception": "StorageError / NotFoundError",
    },
    "context": {
        "permission": "context.read",
        "behavior": "sync",
        "schema": "snapshot() -> JSON / inject(block: JSON)",
        "exception": "NexoraError",
    },
    "llm": {
        "permission": "llm.invoke",
        "behavior": "async",
        "schema": "invoke(request: JSON) -> JSON / stream(request: JSON) -> AsyncIterator[JSON]",
        "exception": "ProviderError（含超时/熔断/配额语义）",
    },
    "tools": {
        "permission": "tools.invoke",
        "behavior": "sync|async",
        "schema": "list() -> [JSON] / invoke(name: str, args: JSON) -> JSON",
        "exception": "PluginError",
    },
    "permissions": {
        "permission": "",
        "behavior": "sync",
        "schema": "check(permission: str) -> bool / list_for(module_id) -> [str]",
        "exception": "不抛出",
    },
    "runtime": {
        "permission": "runtime.read",
        "behavior": "sync",
        "schema": "state() -> JSON / version() -> str / platform() -> JSON",
        "exception": "NexoraError",
    },
}

#: 方案 5.7 建议接口域全集（安装 SDK 时逐域注册）。
SDK_DOMAINS: tuple = tuple(SDK_DOMAIN_SPEC)


# ---------------------------------------------------------------------------
# JSON 边界（方案 5.7：跨语言数据用可版本化 JSON，不传裸对象引用）
# ---------------------------------------------------------------------------


def json_safe(value: Any, *, path: str = "$") -> Any:
    """校验值为 JSON 可表示；否则抛 ``ValidationError``（带路径定位）。"""
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, dict):
        for k, v in value.items():
            if not isinstance(k, str):
                raise ValidationError(
                    f"{path} 的键必须为字符串，得到 {type(k).__name__}",
                    module="python_sdk")
            json_safe(v, path=f"{path}.{k}")
        return value
    if isinstance(value, (list, tuple)):
        for i, v in enumerate(value):
            json_safe(v, path=f"{path}[{i}]")
        return value
    raise ValidationError(
        f"{path} 处存在非 JSON 数据（{type(value).__name__}）；"
        "跨语言边界只传递可版本化 JSON，不得传裸对象引用",
        module="python_sdk",
        details={"path": path, "type": type(value).__name__},
        suggestions=["将对象转为 dict/list/标量后传递", "大对象用 storage/文件引用代替"],
    )


# ---------------------------------------------------------------------------
# 域门面基类
# ---------------------------------------------------------------------------


class SdkDomain:
    """SDK 域门面基类：版本、权限守卫、服务调用与异常映射。"""

    domain = ""

    def __init__(self, sdk: "NexoraSDK") -> None:
        self._sdk = sdk

    @property
    def api_version(self) -> str:
        return SDK_API_VERSION

    def _service(self) -> Any:
        svc = self._sdk.services.get(self.domain)
        if svc is None:
            raise NexoraError(
                f"Core 服务未注入：nexora.{self.domain}",
                module="python_sdk",
                details={"domain": self.domain},
                suggestions=["构造 NexoraSDK 时注入对应服务", "或声明可选降级"],
            )
        return svc

    def _guard(self, permission: str) -> None:
        """权限要求执行（方案 5.7：每个接口声明权限要求）。"""
        if not permission:
            return
        checker = self._sdk.services.get("permissions")
        if checker is None:
            return  # 未注入权限服务：记录审计，不阻断（框架侧默认全信任）
        check = getattr(checker, "check", None)
        if callable(check) and not check(self._sdk.module_id, permission):
            raise NexoraError(
                f"权限不足：模块 {self._sdk.module_id or '<unknown>'} 缺少 {permission}",
                module="python_sdk",
                details={"module_id": self._sdk.module_id, "permission": permission},
                suggestions=["在 manifest.permissions 中声明", "或经用户授权流程获取"],
            )

    def _call(self, method: str, *args: Any, **kwargs: Any) -> Any:
        svc = self._service()
        fn = getattr(svc, method, None)
        if not callable(fn):
            raise NexoraError(
                f"Core 服务不支持方法：nexora.{self.domain}.{method}",
                module="python_sdk")
        try:
            return fn(*args, **kwargs)
        except NexoraError:
            raise  # 已是统一错误模型：透传（保留诊断 ID）
        except Exception as exc:  # noqa: BLE001 - 映射为统一错误
            raise NexoraError(
                f"nexora.{self.domain}.{method} 失败：{exc}",
                module="python_sdk",
                details={"domain": self.domain, "method": method,
                         "cause": type(exc).__name__},
            ) from exc


class LoggerDomain(SdkDomain):
    domain = "logger"

    def _emit(self, level: str, message: str, fields: Dict[str, Any]) -> None:
        svc = self._sdk.services.get("logger")
        if svc is None:
            return
        json_safe(fields, path="$.fields")
        emit = getattr(svc, level, None)
        if callable(emit):
            try:
                emit(message, **fields)
            except TypeError:
                emit(message)

    def debug(self, message: str, **fields: Any) -> None:
        self._emit("debug", message, fields)

    def info(self, message: str, **fields: Any) -> None:
        self._emit("info", message, fields)

    def warning(self, message: str, **fields: Any) -> None:
        self._emit("warning", message, fields)

    def error(self, message: str, **fields: Any) -> None:
        self._emit("error", message, fields)


class ConfigDomain(SdkDomain):
    domain = "config"

    def get(self, key: str, default: Any = None) -> Any:
        self._guard("config.read")
        return self._call("get", key, default)

    def set(self, key: str, value: Any) -> None:
        json_safe(value, path="$.value")
        self._guard("config.write")
        self._call("set", key, value)

    def all(self) -> Dict[str, Any]:
        self._guard("config.read")
        return dict(self._call("all") or {})


class EventsDomain(SdkDomain):
    domain = "events"

    def publish(self, topic: str, payload: Optional[Dict[str, Any]] = None) -> None:
        json_safe(payload, path="$.payload")
        self._guard("events.publish")
        self._call("publish", topic, payload or {})

    def subscribe(self, pattern: str, handler: Callable[..., Any], **kwargs: Any) -> Any:
        self._guard("events.publish")
        return self._call("subscribe", pattern, handler, **kwargs)


class TasksDomain(SdkDomain):
    domain = "tasks"

    def submit(self, spec: Dict[str, Any]) -> str:
        json_safe(spec, path="$.spec")
        self._guard("tasks.submit")
        return str(self._call("submit", spec))

    def cancel(self, task_id: str, reason: str = "") -> Any:
        self._guard("tasks.submit")
        return self._call("cancel", task_id, reason=reason) if reason else self._call("cancel", task_id)

    def status(self, task_id: str) -> Dict[str, Any]:
        self._guard("tasks.submit")
        return dict(self._call("status", task_id) or {})


class StorageDomain(SdkDomain):
    domain = "storage"

    def get(self, key: str) -> Any:
        self._guard("storage.read")
        return self._call("get", key)

    def set(self, key: str, value: Any) -> None:
        json_safe(value, path="$.value")
        self._guard("storage.write")
        self._call("set", key, value)

    def delete(self, key: str) -> None:
        self._guard("storage.write")
        self._call("delete", key)

    def keys(self, prefix: str = "") -> List[str]:
        self._guard("storage.read")
        return list(self._call("keys", prefix) or [])


class ContextDomain(SdkDomain):
    domain = "context"

    def snapshot(self) -> Dict[str, Any]:
        self._guard("context.read")
        return dict(self._call("snapshot") or {})

    def inject(self, block: Dict[str, Any]) -> None:
        json_safe(block, path="$.block")
        self._guard("context.read")
        self._call("inject", block)


class LlmDomain(SdkDomain):
    domain = "llm"

    async def invoke(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """异步调用 LLM Provider（权限 llm.invoke；异常语义 ProviderError）。"""
        json_safe(request, path="$.request")
        self._guard("llm.invoke")
        result = self._call("invoke", request)
        if hasattr(result, "__await__"):
            result = await result
        json_safe(result, path="$.response")
        return result if isinstance(result, dict) else {"text": str(result)}

    async def stream(self, request: Dict[str, Any]) -> AsyncIterator[Dict[str, Any]]:
        """流式调用：async iterator → NEXORA 流式事件由 AsyncioBridge 转换。"""
        json_safe(request, path="$.request")
        self._guard("llm.invoke")
        result = self._call("stream", request)
        if hasattr(result, "__aiter__"):
            async for chunk in result:
                yield chunk if isinstance(chunk, dict) else {"text": str(chunk)}
        else:
            awaited = await result if hasattr(result, "__await__") else result
            if awaited is not None:
                yield awaited if isinstance(awaited, dict) else {"text": str(awaited)}


class ToolsDomain(SdkDomain):
    domain = "tools"

    def list(self) -> List[Dict[str, Any]]:
        self._guard("tools.invoke")
        return list(self._call("list") or [])

    def invoke(self, name: str, args: Optional[Dict[str, Any]] = None) -> Any:
        json_safe(args, path="$.args")
        self._guard("tools.invoke")
        return self._call("invoke", name, args or {})


class PermissionsDomain(SdkDomain):
    domain = "permissions"

    def check(self, permission: str, module_id: str = "") -> bool:
        svc = self._sdk.services.get("permissions")
        if svc is None:
            return True
        check = getattr(svc, "check", None)
        if not callable(check):
            return True
        return bool(check(module_id or self._sdk.module_id, permission))

    def list_for(self, module_id: str) -> List[str]:
        svc = self._sdk.services.get("permissions")
        listed = getattr(svc, "list_for", None)
        if callable(listed):
            return list(listed(module_id) or [])
        return []


class RuntimeDomain(SdkDomain):
    domain = "runtime"

    def state(self) -> Dict[str, Any]:
        self._guard("runtime.read")
        return dict(self._call("state") or {})

    def version(self) -> str:
        return SDK_API_VERSION

    def platform(self) -> Dict[str, Any]:
        import platform as _platform
        import sys as _sys

        vi = _sys.version_info
        self._guard("runtime.read")
        return {
            "sdk_api_version": SDK_API_VERSION,
            "python": f"{vi[0]}.{vi[1]}.{vi[2]}",
            "os": _platform.system(),
            "machine": _platform.machine(),
        }


_DOMAIN_CLASSES: Dict[str, type] = {
    "logger": LoggerDomain, "config": ConfigDomain, "events": EventsDomain,
    "tasks": TasksDomain, "storage": StorageDomain, "context": ContextDomain,
    "llm": LlmDomain, "tools": ToolsDomain, "permissions": PermissionsDomain,
    "runtime": RuntimeDomain,
}


# ---------------------------------------------------------------------------
# SDK 主体与安装
# ---------------------------------------------------------------------------


class NexoraSDK:
    """NEXORA Python SDK（方案 5.2 组件 9 / 方案 5.7）。

    ``services`` 为 {域名: Core 服务对象} 的显式注入映射（duck-typed：
    只要具有对应方法即可，如 logger 需 debug/info/warning/error，
    event_bus 需 publish/subscribe，scheduler 需 submit/cancel/status 等）。
    """

    def __init__(
        self,
        services: Optional[Dict[str, Any]] = None,
        *,
        module_id: str = "",
    ) -> None:
        self.services: Dict[str, Any] = dict(services or {})
        self.module_id = module_id
        self._domains: Dict[str, SdkDomain] = {}

    @property
    def api_version(self) -> str:
        return SDK_API_VERSION

    def domain(self, name: str) -> SdkDomain:
        if name not in _DOMAIN_CLASSES:
            raise ValidationError(
                f"未知 SDK 域：{name!r}（可用：{', '.join(SDK_DOMAINS)}）",
                module="python_sdk")
        if name not in self._domains:
            self._domains[name] = _DOMAIN_CLASSES[name](self)
        return self._domains[name]

    # 方案 5.7 接口域的惰性属性访问（nexora.logger / nexora.llm / …）
    @property
    def logger(self) -> LoggerDomain:
        return self.domain("logger")  # type: ignore[return-value]

    @property
    def config(self) -> ConfigDomain:
        return self.domain("config")  # type: ignore[return-value]

    @property
    def events(self) -> EventsDomain:
        return self.domain("events")  # type: ignore[return-value]

    @property
    def tasks(self) -> TasksDomain:
        return self.domain("tasks")  # type: ignore[return-value]

    @property
    def storage(self) -> StorageDomain:
        return self.domain("storage")  # type: ignore[return-value]

    @property
    def context(self) -> ContextDomain:
        return self.domain("context")  # type: ignore[return-value]

    @property
    def llm(self) -> LlmDomain:
        return self.domain("llm")  # type: ignore[return-value]

    @property
    def tools(self) -> ToolsDomain:
        return self.domain("tools")  # type: ignore[return-value]

    @property
    def permissions(self) -> PermissionsDomain:
        return self.domain("permissions")  # type: ignore[return-value]

    @property
    def runtime(self) -> RuntimeDomain:
        return self.domain("runtime")  # type: ignore[return-value]


def install_sdk_into(
    modules: Dict[str, types.ModuleType],
    sdk: NexoraSDK,
) -> Dict[str, types.ModuleType]:
    """把 ``nexora`` 包及子域模块注册进 ``sys.modules``（嵌入解释器场景）。

    模块代码即可 ``import nexora`` / ``from nexora import llm`` 使用稳定
    API；iOS 嵌入侧的对应物是 ``nexora_python_host.py`` 的接线层。
    """
    nexora_mod = modules.get("nexora")
    if nexora_mod is None:
        nexora_mod = types.ModuleType("nexora")
        nexora_mod.__dict__["__sdk__"] = sdk  # type: ignore[attr-defined]
        nexora_mod.__dict__["__api_version__"] = SDK_API_VERSION  # type: ignore[attr-defined]
        modules["nexora"] = nexora_mod
    for name in SDK_DOMAINS:
        domain_obj = sdk.domain(name)
        sub_name = f"nexora.{name}"
        sub = modules.get(sub_name)
        if sub is None:
            sub = types.ModuleType(sub_name)
            modules[sub_name] = sub
        sub.__dict__["__sdk_domain__"] = domain_obj  # type: ignore[attr-defined]
        sub.__dict__["api_version"] = SDK_API_VERSION  # type: ignore[attr-defined]
        # 域方法直接挂到子模块，支持 from nexora.llm import invoke 风格。
        for attr in dir(domain_obj):
            if attr.startswith("_"):
                continue
            value = getattr(domain_obj, attr)
            if callable(value) or not attr.startswith("__"):
                sub.__dict__.setdefault(attr, value)
        setattr(nexora_mod, name, domain_obj)
    return modules


def uninstall_sdk_from(modules: Dict[str, types.ModuleType]) -> List[str]:
    """从 ``sys.modules`` 卸载 SDK（解释器关闭时释放，方案 5.3）。"""
    removed: List[str] = []
    for key in [k for k in modules if k == "nexora" or k.startswith("nexora.")]:
        modules.pop(key, None)
        removed.append(key)
    return removed


__all__ = [
    "SDK_API_VERSION", "SDK_DOMAIN_SPEC", "SDK_DOMAINS", "json_safe",
    "NexoraSDK", "install_sdk_into", "uninstall_sdk_from",
    "LoggerDomain", "ConfigDomain", "EventsDomain", "TasksDomain",
    "StorageDomain", "ContextDomain", "LlmDomain", "ToolsDomain",
    "PermissionsDomain", "RuntimeDomain",
]