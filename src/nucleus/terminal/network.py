# -*- coding: utf-8 -*-
"""Network 网络层（方案 4.9）：统一网络能力，禁止业务模块散布重复客户端实现。

能力对照（方案 4.9）：
- HTTP/HTTPS、WebSocket、流式响应、代理配置        → NetworkClient / WebSocketClient / UrllibTransport
- DNS 和连接错误分类                             → classify_network_exception（dns/connection/timeout/tls/http/...）
- 超时、取消和重试                               → RequestSpec.timeout + CancellationToken + 指数退避重试
- 断线检测和重连                                 → WebSocketClient 心跳 + 重连退避 + 状态通知
- TLS 证书校验                                   → 默认开启（ssl.create_default_context），可显式关闭并记录
- 局域网服务发现（按平台能力和用户授权）             → DiscoveryAdapter 注入口 + 授权开关
- 网络状态变化通知                               → NetworkStateMonitor → 回调/事件总线
- 所有请求携带可关联 trace/request ID             → RequestSpec.trace_id + Tracer span

独立运行：默认传输用标准库 urllib/socket/ssl，无第三方依赖；传输可注入替换
（测试替身、平台适配、未来 Rust/Reqwest 桥接），业务代码不绑定具体实现。
"""
from __future__ import annotations

import asyncio
import base64
import json
import random
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, AsyncIterator, Callable, Dict, List, Optional, Tuple

from .errors import NetworkError, ValidationError
from .observability import StructuredLogger, Tracer, new_trace_id

# ---------------------------------------------------------------------------
# 错误分类（方案 4.9：DNS 和连接错误分类）
# ---------------------------------------------------------------------------


class NetworkErrorKind(str, Enum):
    DNS = "dns"
    CONNECTION_REFUSED = "connection_refused"
    CONNECTION_RESET = "connection_reset"
    TIMEOUT = "timeout"
    TLS = "tls"
    PROXY = "proxy"
    HTTP_4XX = "http_4xx"
    HTTP_5XX = "http_5xx"
    RATE_LIMITED = "rate_limited"
    CANCELLED = "cancelled"
    PROTOCOL = "protocol"
    UNKNOWN = "unknown"


RETRYABLE_KINDS = frozenset({
    NetworkErrorKind.DNS, NetworkErrorKind.CONNECTION_REFUSED, NetworkErrorKind.CONNECTION_RESET,
    NetworkErrorKind.TIMEOUT, NetworkErrorKind.HTTP_5XX, NetworkErrorKind.RATE_LIMITED,
})


def classify_network_exception(exc: BaseException) -> NetworkErrorKind:
    if isinstance(exc, asyncio.CancelledError):
        return NetworkErrorKind.CANCELLED
    if isinstance(exc, socket.gaierror):
        return NetworkErrorKind.DNS
    if isinstance(exc, ConnectionRefusedError):
        return NetworkErrorKind.CONNECTION_REFUSED
    if isinstance(exc, ConnectionResetError):
        return NetworkErrorKind.CONNECTION_RESET
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return NetworkErrorKind.TIMEOUT
    if isinstance(exc, ssl.SSLError):
        return NetworkErrorKind.TLS
    if isinstance(exc, urllib.error.HTTPError):
        code = exc.code
        if code == 429:
            return NetworkErrorKind.RATE_LIMITED
        if 500 <= code < 600:
            return NetworkErrorKind.HTTP_5XX
        if 400 <= code < 500:
            return NetworkErrorKind.HTTP_4XX
        return NetworkErrorKind.UNKNOWN
    if isinstance(exc, urllib.error.URLError):
        reason = exc.reason
        if isinstance(reason, socket.gaierror):
            return NetworkErrorKind.DNS
        if isinstance(reason, (ConnectionRefusedError,)):
            return NetworkErrorKind.CONNECTION_REFUSED
        if isinstance(reason, ssl.SSLError):
            return NetworkErrorKind.TLS
        if isinstance(reason, (socket.timeout, TimeoutError)):
            return NetworkErrorKind.TIMEOUT
        text = str(reason).lower()
        if "proxy" in text:
            return NetworkErrorKind.PROXY
        if "timed out" in text or "timeout" in text:
            return NetworkErrorKind.TIMEOUT
        if "refused" in text:
            return NetworkErrorKind.CONNECTION_REFUSED
        return NetworkErrorKind.CONNECTION_RESET
    if isinstance(exc, (OSError,)):
        text = str(exc).lower()
        if "timed out" in text:
            return NetworkErrorKind.TIMEOUT
        return NetworkErrorKind.CONNECTION_RESET
    return NetworkErrorKind.UNKNOWN


# ---------------------------------------------------------------------------
# 请求/响应模型
# ---------------------------------------------------------------------------


@dataclass
class RequestSpec:
    method: str = "GET"
    url: str = ""
    headers: Dict[str, str] = field(default_factory=dict)
    body: Optional[bytes] = None
    timeout: float = 30.0
    retries: int = 2
    backoff_base: float = 0.5
    backoff_factor: float = 2.0
    trace_id: str = field(default_factory=new_trace_id)
    request_id: str = field(default_factory=lambda: uuid.uuid4().hex[:16])
    stream: bool = False

    def header_trace(self) -> Dict[str, str]:
        h = dict(self.headers)
        h["X-Nexora-Trace-Id"] = self.trace_id
        h["X-Nexora-Request-Id"] = self.request_id
        return h


@dataclass
class RawResponse:
    status: int = 0
    headers: Dict[str, str] = field(default_factory=dict)
    body: bytes = b""
    trace_id: str = ""
    request_id: str = ""
    elapsed: float = 0.0
    chunks: Optional[List[bytes]] = None  # 流式响应分片

    def text(self, encoding: str = "utf-8") -> str:
        return self.body.decode(encoding, errors="replace")

    def json(self) -> Any:
        return json.loads(self.text())


class Transport:
    """传输抽象：业务与 Provider 只认这个接口，实现可替换（urllib/平台桥接/测试替身）。"""

    async def request(self, spec: RequestSpec) -> RawResponse:  # pragma: no cover - interface
        raise NotImplementedError

    async def close(self) -> None:
        return None


class UrllibTransport(Transport):
    """默认传输：标准库 urllib，支持代理、TLS 校验、超时、流式（分块读）。"""

    def __init__(self, *, proxy: Optional[str] = None, verify_tls: bool = True,
                 user_agent: str = "nexora-framework/1.0") -> None:
        self.proxy = proxy
        self.verify_tls = verify_tls
        self.user_agent = user_agent
        self._opener: Optional[urllib.request.OpenerDirector] = None

    def _build_opener(self) -> urllib.request.OpenerDirector:
        handlers: List[urllib.request.BaseHandler] = []
        if self.proxy:
            proxy_handler = urllib.request.ProxyHandler({"http": self.proxy, "https": self.proxy})
            handlers.append(proxy_handler)
        if self.verify_tls:
            ctx = ssl.create_default_context()
            https_handler = urllib.request.HTTPSHandler(context=ctx)
            handlers.append(https_handler)
        opener = urllib.request.build_opener(*handlers)
        opener.addheaders = [("User-Agent", self.user_agent)]
        return opener

    async def request(self, spec: RequestSpec) -> RawResponse:
        started = time.time()
        if self._opener is None:
            self._opener = self._build_opener()
        headers = spec.header_trace()
        req = urllib.request.Request(spec.url, data=spec.body, headers=headers, method=spec.method.upper())
        loop = asyncio.get_running_loop()

        def _do() -> RawResponse:
            try:
                resp = self._opener.open(req, timeout=spec.timeout)  # type: ignore[union-attr]
                body = resp.read()
                return RawResponse(
                    status=resp.status,
                    headers={k.lower(): v for k, v in resp.headers.items()},
                    body=body,
                    trace_id=spec.trace_id,
                    request_id=spec.request_id,
                    elapsed=time.time() - started,
                )
            except urllib.error.HTTPError as e:
                body = b""
                try:
                    body = e.read()
                except Exception:
                    pass
                return RawResponse(status=e.code, headers={k.lower(): v for k, v in (e.headers or {}).items()},
                                   body=body, trace_id=spec.trace_id, request_id=spec.request_id,
                                   elapsed=time.time() - started)

        try:
            return await loop.run_in_executor(None, _do)
        except Exception as exc:
            raise _wrap_network_error(exc, spec) from exc

    async def close(self) -> None:
        self._opener = None


def _wrap_network_error(exc: BaseException, spec: RequestSpec) -> NetworkError:
    kind = classify_network_exception(exc)
    return NetworkError(
        f"{spec.method} {spec.url} failed: {type(exc).__name__}: {exc}",
        module="network",
        kind=kind.value,
        details={"trace_id": spec.trace_id, "request_id": spec.request_id, "url": spec.url},
        suggestions=_suggestions_for(kind),
    )


def _suggestions_for(kind: NetworkErrorKind) -> List[str]:
    return {
        NetworkErrorKind.DNS: ["检查设备 DNS/网络连通性", "确认域名拼写"],
        NetworkErrorKind.CONNECTION_REFUSED: ["确认目标服务端口在监听", "检查防火墙"],
        NetworkErrorKind.TIMEOUT: ["增大 timeout 或稍后重试", "检查链路质量"],
        NetworkErrorKind.TLS: ["检查系统时间与证书链", "确认证书未被中间人替换"],
        NetworkErrorKind.PROXY: ["检查代理配置", "确认代理可用"],
        NetworkErrorKind.HTTP_5XX: ["服务端错误，退避后重试或切换备用 Provider"],
        NetworkErrorKind.RATE_LIMITED: ["按 Retry-After 退避", "降低请求频率或切换配额"],
    }.get(kind, ["查看诊断包中的 trace 记录"])


# ---------------------------------------------------------------------------
# 网络客户端（统一入口；方案 4.9：不得散布重复客户端实现）
# ---------------------------------------------------------------------------


class NetworkClient:
    def __init__(
        self,
        *,
        transport: Optional[Transport] = None,
        tracer: Optional[Tracer] = None,
        logger: Optional[StructuredLogger] = None,
        default_timeout: float = 30.0,
        default_retries: int = 2,
    ) -> None:
        self.transport = transport or UrllibTransport()
        self.tracer = tracer or Tracer()
        self.logger = logger
        self.default_timeout = default_timeout
        self.default_retries = default_retries

    async def request(
        self,
        method: str,
        url: str,
        *,
        headers: Optional[Dict[str, str]] = None,
        body: Optional[bytes] = None,
        json_body: Any = None,
        timeout: Optional[float] = None,
        retries: Optional[int] = None,
        trace_id: Optional[str] = None,
        cancellation: Optional[Any] = None,
    ) -> RawResponse:
        spec = RequestSpec(
            method=method,
            url=url,
            headers=dict(headers or {}),
            body=body if body is not None else (json.dumps(json_body).encode() if json_body is not None else None),
            timeout=timeout or self.default_timeout,
            retries=self.default_retries if retries is None else retries,
        )
        if json_body is not None and body is None:
            spec.headers.setdefault("Content-Type", "application/json")
        if trace_id:
            spec.trace_id = trace_id
        return await self.send(spec, cancellation=cancellation)

    async def send(self, spec: RequestSpec, *, cancellation: Optional[Any] = None) -> RawResponse:
        span = self.tracer.start_span("http", f"{spec.method} {urllib.parse.urlparse(spec.url).netloc}{urllib.parse.urlparse(spec.url).path}",
                                      trace_id=spec.trace_id, request_id=spec.request_id,
                                      method=spec.method, url=spec.url)
        attempt = 0
        last_exc: Optional[BaseException] = None
        while attempt <= spec.retries:
            attempt += 1
            if cancellation is not None and getattr(cancellation, "cancelled", False):
                self.tracer.finish(span, ok=False, error="cancelled before send")
                raise NetworkError("request cancelled", module="network", kind=NetworkErrorKind.CANCELLED.value)
            try:
                resp = await self.transport.request(spec)
                if resp.status >= 500 or resp.status == 429:
                    kind = NetworkErrorKind.RATE_LIMITED if resp.status == 429 else NetworkErrorKind.HTTP_5XX
                    if attempt <= spec.retries and kind in RETRYABLE_KINDS:
                        await self._backoff_sleep(spec, attempt)
                        continue
                    self.tracer.finish(span, ok=False, error=f"http {resp.status}")
                    raise NetworkError(f"HTTP {resp.status} from {spec.url}", module="network",
                                       kind=kind.value, details={"trace_id": spec.trace_id, "status": resp.status},
                                       suggestions=_suggestions_for(kind))
                if self.logger:
                    self.logger.info("network", "request ok", method=spec.method, url=spec.url,
                                     status=resp.status, trace_id=spec.trace_id, attempt=attempt,
                                     elapsed_ms=round(resp.elapsed * 1000, 1))
                self.tracer.finish(span, ok=True)
                return resp
            except asyncio.CancelledError:
                self.tracer.finish(span, ok=False, error="cancelled")
                raise
            except NetworkError:
                raise
            except Exception as exc:
                last_exc = exc
                kind = classify_network_exception(exc)
                if attempt <= spec.retries and kind in RETRYABLE_KINDS:
                    if self.logger:
                        self.logger.warning("network", "request failed, retrying", url=spec.url,
                                            kind=kind.value, attempt=attempt, trace_id=spec.trace_id)
                    await self._backoff_sleep(spec, attempt)
                    continue
                self.tracer.finish(span, ok=False, error=str(exc))
                raise _wrap_network_error(exc, spec) from exc
        # 重试耗尽
        self.tracer.finish(span, ok=False, error=str(last_exc))
        raise _wrap_network_error(last_exc or NetworkError("retry exhausted", module="network"), spec)

    async def stream(
        self,
        method: str,
        url: str,
        *,
        headers: Optional[Dict[str, str]] = None,
        body: Optional[bytes] = None,
        json_body: Any = None,
        timeout: Optional[float] = None,
        chunk_delimiter: bytes = b"\n",
    ) -> AsyncIterator[bytes]:
        """流式响应（SSE/chunked）：逐片yield，取消即停（方案 4.9：流式响应）。"""
        spec = RequestSpec(
            method=method, url=url, headers=dict(headers or {}),
            body=body if body is not None else (json.dumps(json_body).encode() if json_body is not None else None),
            timeout=timeout or self.default_timeout, retries=0, stream=True,
        )
        if json_body is not None:
            spec.headers.setdefault("Content-Type", "application/json")
        span = self.tracer.start_span("http", f"stream {url}", trace_id=spec.trace_id, stream=True)
        try:
            # 传输层需实现流式；默认 urllib 传输退化为一次性读取后分片
            if hasattr(self.transport, "stream"):
                async for chunk in self.transport.stream(spec, chunk_delimiter=chunk_delimiter):  # type: ignore[attr-defined]
                    yield chunk
            else:
                resp = await self.send(spec)
                data = resp.body
                for i in range(0, len(data), 4096):
                    yield data[i:i + 4096]
            self.tracer.finish(span, ok=True)
        except Exception as exc:
            self.tracer.finish(span, ok=False, error=str(exc))
            raise

    async def close(self) -> None:
        await self.transport.close()

    @staticmethod
    async def _backoff_sleep(spec: RequestSpec, attempt: int) -> None:
        delay = min(spec.backoff_base * (spec.backoff_factor ** (attempt - 1)), 30.0)
        delay *= 1.0 + random.uniform(-0.1, 0.1)
        await asyncio.sleep(max(0.0, delay))


# ---------------------------------------------------------------------------
# WebSocket（断线检测 + 重连 + 状态通知；方案 4.9）
# ---------------------------------------------------------------------------


class WSState(str, Enum):
    CONNECTING = "connecting"
    CONNECTED = "connected"
    RECONNECTING = "reconnecting"
    DISCONNECTED = "disconnected"
    CLOSED = "closed"


class WSTransport:
    """WebSocket 传输抽象：默认提供最小 RFC6455 实现，可注入平台适配/库实现。"""

    async def connect(self, url: str, *, headers: Optional[Dict[str, str]] = None,
                      timeout: float = 10.0) -> "WSTransport":  # pragma: no cover
        raise NotImplementedError

    async def send_text(self, text: str) -> None:  # pragma: no cover
        raise NotImplementedError

    async def recv(self) -> Optional[str]:
        """返回下一条文本消息；连接断开返回 None。"""
        raise NotImplementedError  # pragma: no cover

    async def ping(self) -> bool:  # pragma: no cover
        raise NotImplementedError

    async def close(self) -> None:  # pragma: no cover
        raise NotImplementedError


class MinimalWSTransport(WSTransport):
    """最小 RFC6455 客户端（标准库 socket+ssl）：文本帧、掩码、ping/pong、close。

    仅覆盖框架核心所需子集；生产级 WebSocket（分片扩展帧、大消息流控）
    可按方案 3.1 换成经审计的库实现并注入 WebSocketClient。
    """

    def __init__(self, sock: socket.socket, host: str, port: int, use_tls: bool) -> None:
        self.sock = sock
        self.host = host
        self.port = port
        self.use_tls = use_tls
        self._closed = False

    @classmethod
    async def connect(cls, url: str, *, headers: Optional[Dict[str, str]] = None,
                      timeout: float = 10.0) -> "MinimalWSTransport":
        parsed = urllib.parse.urlparse(url)
        use_tls = parsed.scheme in ("wss", "https")
        host = parsed.hostname or ""
        port = parsed.port or (443 if use_tls else 80)
        path = (parsed.path or "/") + (f"?{parsed.query}" if parsed.query else "")
        loop = asyncio.get_running_loop()

        def _connect() -> socket.socket:
            raw = socket.create_connection((host, port), timeout=timeout)
            raw.settimeout(timeout)
            if use_tls:
                ctx = ssl.create_default_context()
                return ctx.wrap_socket(raw, server_hostname=host)
            return raw

        sock = await loop.run_in_executor(None, _connect)
        key = base64.b64encode(uuid.uuid4().bytes).decode()
        req_lines = [
            f"GET {path} HTTP/1.1",
            f"Host: {host}:{port}",
            "Upgrade: websocket",
            "Connection: Upgrade",
            f"Sec-WebSocket-Key: {key}",
            "Sec-WebSocket-Version: 13",
        ]
        for k, v in (headers or {}).items():
            req_lines.append(f"{k}: {v}")
        handshake = ("\r\n".join(req_lines) + "\r\n\r\n").encode()
        await loop.run_in_executor(None, lambda: sock.sendall(handshake))
        # 读握手响应（到 \r\n\r\n）
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = await loop.run_in_executor(None, sock.recv, 4096)
            if not chunk:
                raise NetworkError("websocket handshake failed: connection closed", module="network",
                                   kind=NetworkErrorKind.PROTOCOL.value)
            buf += chunk
        status_line = buf.split(b"\r\n", 1)[0].decode(errors="replace")
        if " 101 " not in status_line:
            raise NetworkError(f"websocket handshake rejected: {status_line}", module="network",
                               kind=NetworkErrorKind.PROTOCOL.value)
        return cls(sock, host, port, use_tls)

    async def send_text(self, text: str) -> None:
        await self._send_frame(0x1, text.encode())

    async def _send_frame(self, opcode: int, payload: bytes) -> None:
        header = bytearray()
        header.append(0x80 | opcode)
        mask = uuid.uuid4().bytes
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header += length.to_bytes(2, "big")
        else:
            header.append(0x80 | 127)
            header += length.to_bytes(8, "big")
        header += mask
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        data = bytes(header) + masked
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, lambda: self.sock.sendall(data))

    async def recv(self) -> Optional[str]:
        loop = asyncio.get_running_loop()

        def _read_exact(n: int) -> bytes:
            buf = b""
            while len(buf) < n:
                chunk = self.sock.recv(n - len(buf))
                if not chunk:
                    raise ConnectionResetError("websocket connection closed")
                buf += chunk
            return buf

        try:
            b1 = (await loop.run_in_executor(None, _read_exact, 1))[0]
            b2 = (await loop.run_in_executor(None, _read_exact, 1))[0]
            opcode = b1 & 0x0F
            masked = bool(b2 & 0x80)
            length = b2 & 0x7F
            if length == 126:
                length = int.from_bytes(await loop.run_in_executor(None, _read_exact, 2), "big")
            elif length == 127:
                length = int.from_bytes(await loop.run_in_executor(None, _read_exact, 8), "big")
            mask = await loop.run_in_executor(None, _read_exact, 4) if masked else b""
            payload = await loop.run_in_executor(None, _read_exact, length) if length else b""
            if masked:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        except (ConnectionResetError, OSError, ssl.SSLError):
            return None
        if opcode == 0x8:  # close
            await self.close()
            return None
        if opcode == 0x9:  # ping → pong
            await self._send_frame(0xA, payload)
            return await self.recv()
        if opcode == 0xA:  # pong
            return await self.recv()
        if opcode in (0x1, 0x2, 0x0):
            return payload.decode(errors="replace")
        return await self.recv()

    async def ping(self) -> bool:
        try:
            await self._send_frame(0x9, b"")
            return True
        except OSError:
            return False

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            await self._send_frame(0x8, b"")
        except Exception:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


class WebSocketClient:
    """带断线检测与指数退避重连的 WebSocket 客户端（方案 4.9）。"""

    def __init__(
        self,
        url: str,
        *,
        transport_factory: Optional[Callable[..., Any]] = None,
        heartbeat_interval: float = 25.0,
        reconnect_base: float = 1.0,
        reconnect_max: float = 60.0,
        max_reconnect_attempts: int = 0,  # 0 = 无限
        tracer: Optional[Tracer] = None,
        logger: Optional[StructuredLogger] = None,
        on_state: Optional[Callable[[WSState, str], None]] = None,
    ) -> None:
        self.url = url
        self._factory = transport_factory or MinimalWSTransport.connect
        self.heartbeat_interval = heartbeat_interval
        self.reconnect_base = reconnect_base
        self.reconnect_max = reconnect_max
        self.max_reconnect_attempts = max_reconnect_attempts
        self.tracer = tracer or Tracer()
        self.logger = logger
        self._on_state = on_state
        self.state = WSState.DISCONNECTED
        self._ws: Optional[WSTransport] = None
        self._reader_task: Optional[asyncio.Task] = None
        self._heartbeat_task: Optional[asyncio.Task] = None
        self._intentional_close = False
        self._message_handler: Optional[Callable[[str], Any]] = None
        self.reconnect_count = 0
        self.state_history: List[WSState] = []

    def _set_state(self, state: WSState, detail: str = "") -> None:
        self.state = state
        self.state_history.append(state)
        if len(self.state_history) > 200:
            del self.state_history[:100]
        if self.logger:
            self.logger.info("network", "ws state", url=self.url, state=state.value, detail=detail)
        if self._on_state:
            try:
                self._on_state(state, detail)
            except Exception:
                pass

    async def connect(self, message_handler: Optional[Callable[[str], Any]] = None) -> None:
        self._intentional_close = False
        self._message_handler = message_handler
        await self._connect_once()
        self._reader_task = asyncio.ensure_future(self._read_loop())
        if self.heartbeat_interval > 0:
            self._heartbeat_task = asyncio.ensure_future(self._heartbeat_loop())

    async def _connect_once(self) -> None:
        self._set_state(WSState.CONNECTING)
        span = self.tracer.start_span("ws", f"connect {self.url}")
        try:
            self._ws = await self._factory(self.url)
            self._set_state(WSState.CONNECTED)
            self.tracer.finish(span, ok=True)
        except Exception as exc:
            self.tracer.finish(span, ok=False, error=str(exc))
            self._set_state(WSState.DISCONNECTED, str(exc))
            raise NetworkError(f"ws connect failed: {exc}", module="network",
                               kind=classify_network_exception(exc).value,
                               suggestions=_suggestions_for(classify_network_exception(exc))) from exc

    async def _read_loop(self) -> None:
        while not self._intentional_close:
            if self._ws is None:
                break
            try:
                msg = await self._ws.recv()
            except Exception as exc:
                msg = None
                if self.logger:
                    self.logger.warning("network", "ws recv error", url=self.url, error=str(exc))
            if msg is None:
                # 断线检测：非主动关闭 → 重连
                if self._intentional_close:
                    break
                await self._reconnect()
                continue
            if self._message_handler:
                try:
                    result = self._message_handler(msg)
                    if asyncio.iscoroutine(result):
                        await result
                except Exception as exc:
                    if self.logger:
                        self.logger.error("network", "ws handler error", url=self.url, error=str(exc))

    async def _reconnect(self) -> None:
        self._set_state(WSState.RECONNECTING)
        attempt = 0
        while not self._intentional_close:
            attempt += 1
            self.reconnect_count = attempt
            if self.max_reconnect_attempts and attempt > self.max_reconnect_attempts:
                self._set_state(WSState.DISCONNECTED, "max reconnect attempts reached")
                return
            delay = min(self.reconnect_base * (2 ** (attempt - 1)), self.reconnect_max)
            delay *= 1.0 + random.uniform(-0.1, 0.1)
            await asyncio.sleep(max(0.05, delay))
            try:
                await self._connect_once()
                # 复用当前读循环（continue 后读新连接），不另起 reader
                return
            except NetworkError:
                continue

    async def _heartbeat_loop(self) -> None:
        while not self._intentional_close:
            await asyncio.sleep(self.heartbeat_interval)
            if self._ws is not None and self.state == WSState.CONNECTED:
                ok = await self._ws.ping()
                if not ok and self.logger:
                    self.logger.warning("network", "ws heartbeat failed", url=self.url)

    async def send(self, text: str) -> None:
        if self._ws is None or self.state != WSState.CONNECTED:
            raise NetworkError("websocket not connected", module="network", kind="ws_state",
                               suggestions=["先 await connect() 或等待重连完成"])
        await self._ws.send_text(text)

    async def close(self) -> None:
        self._intentional_close = True
        for task in (self._reader_task, self._heartbeat_task):
            if task and not task.done():
                task.cancel()
        if self._ws is not None:
            await self._ws.close()
        self._set_state(WSState.CLOSED)


# ---------------------------------------------------------------------------
# 网络状态监控 + 局域网发现（方案 4.9：状态变化通知、按平台能力和授权）
# ---------------------------------------------------------------------------


class NetworkStateMonitor:
    """周期探测可达性，状态变化时回调 + 可选发事件（network.state_changed）。"""

    def __init__(
        self,
        *,
        probe: Optional[Callable[[], bool]] = None,
        interval: float = 15.0,
        event_bus: Optional[Any] = None,
        logger: Optional[StructuredLogger] = None,
    ) -> None:
        self.probe = probe or _default_reachability_probe
        self.interval = interval
        self.events = event_bus
        self.logger = logger
        self.reachable: Optional[bool] = None
        self._task: Optional[asyncio.Task] = None

    async def start(self) -> None:
        if self._task is None:
            self._task = asyncio.ensure_future(self._loop())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None

    async def _loop(self) -> None:
        while True:
            try:
                reachable = bool(self.probe())
            except Exception:
                reachable = False
            if reachable != self.reachable:
                previous = self.reachable
                self.reachable = reachable
                if self.logger:
                    self.logger.info("network", "state changed", reachable=reachable, previous=previous)
                if self.events is not None:
                    self.events.publish("network.state_changed",
                                        {"reachable": reachable, "previous": previous}, source="network")
            await asyncio.sleep(self.interval)


def _default_reachability_probe() -> bool:
    """默认探针：不依赖任何外部服务，只探测本机网络栈可用性。

    平台适配层可注入真实探针（iOS NWPathMonitor、桌面系统 API 等）。
    """
    try:
        socket.gethostname()
        return True
    except OSError:
        return False


class DiscoveryAdapter:
    """局域网服务发现注入口（按平台能力和用户授权，方案 4.9）。

    默认 no-op：发现是可选能力，不是启动前提。iOS 注入 Bonjour/NWBrowser，
    桌面注入 mDNS/SSDP 实现；未授权时 register 的 enabled=False 不工作。
    """

    name = "noop"

    def start(self, service_type: str, on_found: Callable[[Dict[str, Any]], None]) -> None:
        pass

    def stop(self) -> None:
        pass


class DiscoveryManager:
    def __init__(self, *, logger: Optional[StructuredLogger] = None) -> None:
        self.logger = logger
        self._adapters: Dict[str, Tuple[DiscoveryAdapter, bool]] = {}

    def register(self, adapter: DiscoveryAdapter, *, enabled: bool = False) -> None:
        """enabled=False 表示用户未授权，适配器不工作（方案 4.9：按用户授权）。"""
        self._adapters[adapter.name] = (adapter, enabled)
        if self.logger:
            self.logger.info("network", "discovery adapter registered", name=adapter.name, enabled=enabled)

    def start(self, service_type: str, on_found: Callable[[Dict[str, Any]], None]) -> int:
        started = 0
        for adapter, enabled in self._adapters.values():
            if enabled:
                adapter.start(service_type, on_found)
                started += 1
        return started

    def stop(self) -> None:
        for adapter, _ in self._adapters.values():
            try:
                adapter.stop()
            except Exception:
                pass


__all__ = [
    "NetworkClient", "RequestSpec", "RawResponse", "Transport", "UrllibTransport",
    "NetworkErrorKind", "classify_network_exception", "RETRYABLE_KINDS",
    "WebSocketClient", "WSTransport", "MinimalWSTransport", "WSState",
    "NetworkStateMonitor", "DiscoveryAdapter", "DiscoveryManager",
]