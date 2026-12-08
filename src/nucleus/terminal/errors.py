# -*- coding: utf-8 -*-
"""NEXORA 统一错误模型（方案 4.1/4.11）。

启动失败必须报告：模块、错误类型、诊断 ID、可执行恢复建议（方案 4.1）。
所有框架内异常都带 ``diagnostic_id``，可被 Observability 诊断包收走。
"""
from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional


def new_diagnostic_id() -> str:
    return "DIAG-" + uuid.uuid4().hex[:12].upper()


class NexoraError(Exception):
    """框架错误基类：模块 + 类型 + 诊断 ID + 恢复建议。"""

    kind: str = "unknown"

    def __init__(
        self,
        message: str,
        *,
        module: str = "core",
        kind: Optional[str] = None,
        diagnostic_id: Optional[str] = None,
        suggestions: Optional[List[str]] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.module = module
        self.kind = kind or self.kind
        self.diagnostic_id = diagnostic_id or new_diagnostic_id()
        self.suggestions: List[str] = list(suggestions or [])
        self.details: Dict[str, Any] = dict(details or {})

    def to_dict(self) -> Dict[str, Any]:
        return {
            "error": type(self).__name__,
            "kind": self.kind,
            "module": self.module,
            "message": self.message,
            "diagnostic_id": self.diagnostic_id,
            "suggestions": self.suggestions,
            "details": self.details,
        }


class ConfigError(NexoraError):
    kind = "config"


class StartupError(NexoraError):
    """Runtime 启动失败（方案 4.1：不得吞掉异常后继续呈现"运行正常"）。"""

    kind = "startup"


class MigrationError(NexoraError):
    kind = "migration"


class StorageError(NexoraError):
    kind = "storage"


class NotFoundError(NexoraError):
    kind = "not_found"


class ConflictError(NexoraError):
    """乐观并发冲突（session.version 不匹配，方案 4.2）。"""

    kind = "conflict"


class ValidationError(NexoraError):
    kind = "validation"


class EventError(NexoraError):
    kind = "event"


class SchedulerError(NexoraError):
    kind = "scheduler"


class TaskCancelledError(SchedulerError):
    kind = "task_cancelled"


class PluginError(NexoraError):
    kind = "plugin"


class NetworkError(NexoraError):
    kind = "network"


class ProviderError(NexoraError):
    kind = "provider"

    def __init__(self, message: str, *, provider_id: str = "", **kw: Any) -> None:
        super().__init__(message, **kw)
        self.provider_id = provider_id
        self.details.setdefault("provider_id", provider_id)