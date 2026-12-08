# -*- coding: utf-8 -*-
"""Observability 诊断与可观测性（方案 4.11）。

提供：结构化日志（JSON lines + 脱敏）、错误 ID、模块级健康状态、
任务运行状态视图、网络请求追踪（trace/span）、Provider 请求统计、
数据库状态与迁移记录视图、可导出诊断包。

规矩（方案 4.11）：日志脱敏，不得记录 API Key、访问令牌、密码或完整敏感请求体。
所有模块共用本模块的 StructuredLogger / HealthRegistry / MetricsRegistry / Tracer，
由 Runtime（4.1）统一装配；诊断包导出走 DiagnosticBundleExporter。
"""
from __future__ import annotations

import json
import re
import threading
import time
import uuid
import zipfile
from collections import defaultdict, deque
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Deque, Dict, Iterable, List, Optional

# ---------------------------------------------------------------------------
# ID 生成
# ---------------------------------------------------------------------------


def new_error_id() -> str:
    return "ERR-" + uuid.uuid4().hex[:12].upper()


def new_trace_id() -> str:
    return uuid.uuid4().hex


def new_span_id() -> str:
    return uuid.uuid4().hex[:16]


# ---------------------------------------------------------------------------
# 日志脱敏（方案 4.11 / 12：凭据不落日志、不进导出文件）
# ---------------------------------------------------------------------------

_REDACTIONS: List[tuple] = [
    # OpenAI 风格 key：sk-xxxx / sk-proj-xxxx
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}\b"), "sk-***REDACTED***"),
    # Bearer / Basic 令牌
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9_\-\.=/+]{8,}"), r"\1 ***REDACTED***"),
    # key=value / "key": "value" 形式的敏感字段
    (re.compile(r"(?i)\b(api[_-]?key|access[_-]?token|refresh[_-]?token|auth[_-]?token|password|passwd|secret|authorization|cookie|session[_-]?key)\b(\s*[:=]\s*)(\"[^\"]{4,}\"|'[^']{4,}'|[^\s,;}\]]{4,})"),
     r"\1\2***REDACTED***"),
    # JWT
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{5,}\b"), "***JWT-REDACTED***"),
]

_REDACTED = "***REDACTED***"


def redact_text(text: str) -> str:
    out = text
    for pattern, repl in _REDACTIONS:
        out = pattern.sub(repl, out)
    return out


def redact_value(value: Any) -> Any:
    """递归脱敏任意结构（日志字段、诊断包内容都用它过一遍）。"""
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {k: (_REDACTED if _is_secret_key(k) else redact_value(v)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_value(v) for v in value]
    return value


_SECRET_KEY_RE = re.compile(r"(?i)(api[_-]?key|token|password|secret|authorization|credential)")


def _is_secret_key(key: Any) -> bool:
    return bool(_SECRET_KEY_RE.search(str(key)))


# ---------------------------------------------------------------------------
# 结构化日志
# ---------------------------------------------------------------------------

LEVELS = {"debug": 10, "info": 20, "warning": 30, "error": 40}


@dataclass
class LogRecord:
    ts: float
    level: str
    module: str
    message: str
    error_id: Optional[str] = None
    fields: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        d = {
            "ts": self.ts,
            "level": self.level,
            "module": self.module,
            "message": self.message,
        }
        if self.error_id:
            d["error_id"] = self.error_id
        if self.fields:
            d["fields"] = redact_value(self.fields)
        return d


class StructuredLogger:
    """JSON lines 结构化日志：内存环形缓冲（诊断用）+ 可选文件落盘（默认脱敏）。"""

    def __init__(
        self,
        *,
        name: str = "nexora",
        level: str = "info",
        file_path: Optional[Path] = None,
        ring_size: int = 2000,
        echo: bool = False,
    ) -> None:
        self.name = name
        self.level = LEVELS.get(level, 20)
        self._ring: Deque[LogRecord] = deque(maxlen=ring_size)
        self._lock = threading.Lock()
        self._file = open(file_path, "a", encoding="utf-8") if file_path else None
        self._echo = echo
        self._error_records: List[Dict[str, Any]] = []

    def _log(self, level: str, module: str, message: str, error_id: Optional[str], fields: Dict[str, Any]) -> None:
        if LEVELS.get(level, 20) < self.level:
            return
        rec = LogRecord(
            ts=time.time(),
            level=level,
            module=module,
            message=redact_text(str(message)),
            error_id=error_id,
            fields=redact_value(fields),
        )
        with self._lock:
            self._ring.append(rec)
            if level == "error" and error_id:
                self._error_records.append({"error_id": error_id, "module": module, "message": rec.message, "ts": rec.ts})
        line = json.dumps(rec.to_dict(), ensure_ascii=False)
        if self._file:
            try:
                self._file.write(line + "\n")
                self._file.flush()
            except OSError:
                pass
        if self._echo:
            print(line)

    def debug(self, module: str, message: str, **fields: Any) -> None:
        self._log("debug", module, message, None, fields)

    def info(self, module: str, message: str, **fields: Any) -> None:
        self._log("info", module, message, None, fields)

    def warning(self, module: str, message: str, **fields: Any) -> None:
        self._log("warning", module, message, None, fields)

    def error(self, module: str, message: str, *, error_id: Optional[str] = None, **fields: Any) -> str:
        eid = error_id or new_error_id()
        self._log("error", module, message, eid, fields)
        return eid

    def recent(self, limit: int = 100, *, level: Optional[str] = None, module: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._lock:
            recs = list(self._ring)
        out = [r.to_dict() for r in recs]
        if level:
            out = [d for d in out if d["level"] == level]
        if module:
            out = [d for d in out if d["module"] == module]
        return out[-limit:]

    def error_records(self) -> List[Dict[str, Any]]:
        with self._lock:
            return list(self._error_records)

    def close(self) -> None:
        if self._file:
            try:
                self._file.close()
            finally:
                self._file = None


class SilentLogger(StructuredLogger):
    def __init__(self) -> None:  # noqa: D401 - 测试/嵌入用静默日志
        super().__init__(level="error", ring_size=0)

    def _log(self, level: str, module: str, message: str, error_id: Optional[str], fields: Dict[str, Any]) -> None:
        return


# ---------------------------------------------------------------------------
# 模块级健康状态（方案 4.11：模块级健康状态）
# ---------------------------------------------------------------------------


class HealthStatus(str, Enum):
    UNKNOWN = "unknown"
    OK = "ok"
    DEGRADED = "degraded"
    FAILED = "failed"


@dataclass
class HealthEntry:
    module: str
    status: HealthStatus
    detail: str = ""
    updated_at: float = field(default_factory=time.time)
    extra: Dict[str, Any] = field(default_factory=dict)


class HealthRegistry:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: Dict[str, HealthEntry] = {}

    def set(self, module: str, status: HealthStatus, *, detail: str = "", **extra: Any) -> None:
        with self._lock:
            self._entries[module] = HealthEntry(module, status, detail, time.time(), redact_value(extra))

    def get(self, module: str) -> Optional[HealthEntry]:
        with self._lock:
            return self._entries.get(module)

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return {
                m: {"status": e.status.value, "detail": e.detail, "updated_at": e.updated_at, **e.extra}
                for m, e in sorted(self._entries.items())
            }

    def overall(self) -> HealthStatus:
        snap = self.snapshot()
        statuses = {v["status"] for v in snap.values()}
        if "failed" in statuses:
            return HealthStatus.FAILED
        if "degraded" in statuses or "unknown" in statuses:
            return HealthStatus.DEGRADED
        return HealthStatus.OK if snap else HealthStatus.UNKNOWN


# ---------------------------------------------------------------------------
# 指标（计数器/仪表）
# ---------------------------------------------------------------------------


class MetricsRegistry:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: Dict[str, int] = defaultdict(int)
        self._gauges: Dict[str, float] = {}
        self._timings: Dict[str, List[float]] = defaultdict(list)

    def inc(self, name: str, n: int = 1, **labels: Any) -> None:
        key = name if not labels else name + ":" + ",".join(f"{k}={v}" for k, v in sorted(labels.items()))
        with self._lock:
            self._counters[key] += n

    def gauge(self, name: str, value: float) -> None:
        with self._lock:
            self._gauges[name] = value

    def timing(self, name: str, seconds: float) -> None:
        with self._lock:
            lst = self._timings[name]
            lst.append(seconds)
            if len(lst) > 1000:
                del lst[: len(lst) - 1000]

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "counters": dict(self._counters),
                "gauges": dict(self._gauges),
                "timings_ms": {k: {"count": len(v), "avg": (sum(v) / len(v) * 1000) if v else 0} for k, v in self._timings.items()},
            }


# ---------------------------------------------------------------------------
# 请求追踪（trace/span；方案 4.9：所有请求携带可关联 trace/request ID）
# ---------------------------------------------------------------------------


@dataclass
class SpanRecord:
    trace_id: str
    span_id: str
    parent_span_id: Optional[str]
    kind: str  # http / ws / provider / task / plugin / context
    name: str
    start_ts: float
    end_ts: Optional[float] = None
    ok: Optional[bool] = None
    error: Optional[str] = None
    attributes: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "trace_id": self.trace_id,
            "span_id": self.span_id,
            "parent_span_id": self.parent_span_id,
            "kind": self.kind,
            "name": self.name,
            "start_ts": self.start_ts,
            "end_ts": self.end_ts,
            "duration_ms": ((self.end_ts - self.start_ts) * 1000) if self.end_ts else None,
            "ok": self.ok,
            "error": redact_text(self.error) if self.error else None,
            "attributes": redact_value(self.attributes),
        }


class Tracer:
    def __init__(self, *, ring_size: int = 500) -> None:
        self._lock = threading.Lock()
        self._spans: Deque[SpanRecord] = deque(maxlen=ring_size)

    def start_span(self, kind: str, name: str, *, trace_id: Optional[str] = None,
                   parent_span_id: Optional[str] = None, **attributes: Any) -> SpanRecord:
        span = SpanRecord(
            trace_id=trace_id or new_trace_id(),
            span_id=new_span_id(),
            parent_span_id=parent_span_id,
            kind=kind,
            name=name,
            start_ts=time.time(),
            attributes=redact_value(attributes),
        )
        with self._lock:
            self._spans.append(span)
        return span

    def finish(self, span: SpanRecord, *, ok: bool = True, error: Optional[str] = None) -> None:
        span.end_ts = time.time()
        span.ok = ok
        span.error = redact_text(error) if error else None

    def spans(self, *, trace_id: Optional[str] = None, kind: Optional[str] = None, limit: int = 200) -> List[Dict[str, Any]]:
        with self._lock:
            items = list(self._spans)
        if trace_id:
            items = [s for s in items if s.trace_id == trace_id]
        if kind:
            items = [s for s in items if s.kind == kind]
        return [s.to_dict() for s in items[-limit:]]


# ---------------------------------------------------------------------------
# 诊断包导出（方案 4.11：可导出的诊断包；方案 12：导出由用户明确触发）
# ---------------------------------------------------------------------------


class DiagnosticBundleExporter:
    """把日志（已脱敏）、健康、指标、追踪、DB 状态、迁移记录、运行时状态打成一个 zip。"""

    def __init__(self, *, logger: StructuredLogger, health: HealthRegistry,
                 metrics: MetricsRegistry, tracer: Tracer) -> None:
        self.logger = logger
        self.health = health
        self.metrics = metrics
        self.tracer = tracer

    def export(
        self,
        dest_dir: Path,
        *,
        storage: Optional[Any] = None,
        runtime_state: Optional[Dict[str, Any]] = None,
        extra: Optional[Dict[str, Any]] = None,
        tag: str = "",
    ) -> Path:
        dest_dir = Path(dest_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        path = dest_dir / f"diagnostic-bundle-{stamp}{('-' + tag) if tag else ''}.zip"
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
            manifest: Dict[str, Any] = {
                "generated_at": time.time(),
                "generator": "nexora.observability.DiagnosticBundleExporter",
                "redaction": "enabled",
                "contents": [],
            }
            payloads: Dict[str, Any] = {
                "logs.json": self.logger.recent(limit=5000),
                "errors.json": self.logger.error_records(),
                "health.json": self.health.snapshot(),
                "metrics.json": self.metrics.snapshot(),
                "traces.json": self.tracer.spans(limit=500),
            }
            if runtime_state is not None:
                payloads["runtime_state.json"] = runtime_state
            if storage is not None and hasattr(storage, "diagnostic_status"):
                payloads["storage_status.json"] = storage.diagnostic_status()
            if extra:
                payloads["extra.json"] = extra
            for name, payload in payloads.items():
                data = json.dumps(redact_value(payload), ensure_ascii=False, indent=2, default=str)
                zf.writestr(name, data)
                manifest["contents"].append(name)
            zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        return path