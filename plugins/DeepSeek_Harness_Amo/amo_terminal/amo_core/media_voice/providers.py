# -*- coding: utf-8 -*-
"""语音后端：把「文字 → 音频字节」这件事收敛成一个统一接口。

实现（全部从配置读 api_base/api_key/model/音色，不写死，用户自己挑网站）：

* ``breeze``      —— Breeze Blue（Breeze TTS 2）。表演感最好，支持 ``instructions``
  语气指令；需要使用者自己的 API Key。
* ``openai``      —— 任何 OpenAI 兼容的 ``POST /audio/speech``（OpenAI TTS、
  one-api/new-api 网关、本地 GPT-SoVITS / CosyVoice 的兼容接口都走这条）。
* ``elevenlabs``  —— ElevenLabs 官方 ``POST /v1/text-to-speech/{voice_id}``。
* ``azure``       —— Azure Speech（微软语音）``POST /text-to-speech/{voice}``，
  endpoint 带区域，用户自己填。
* ``custom``      —— 自定义端点：完整 URL + 请求体模板 + 响应路径，接本地
  GPT-SoVITS 原生接口、自建 TTS 服务之类。
* ``edge``        —— 微软 Edge 朗读接口。免费、零配置，只用来兜底：主后端挂了、
  额度烧完、超时，换它把话念出来，而不是让用户看到一串报错。

各家缺省 base 只是「用户什么都没填时的合理默认」，配置里填了 api_base
一律以配置为准。

设计上刻意不依赖 AstrBot 的 TTS provider 体系：框架升级、provider 改名都不会
把这里带崩，插件只把框架当发送通道。
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, urljoin, urlsplit

try:
    import aiohttp
except Exception:  # pragma: no cover - 没装 aiohttp 时上层会给出可读错误
    aiohttp = None  # type: ignore

#: 各家的缺省地址——只在用户配置里没填 api_base 时才用；填了一律以配置为准。
BREEZE_DEFAULT_BASE = "https://api.breeze.blue"
OPENAI_DEFAULT_BASE = "https://api.openai.com/v1"
ELEVENLABS_DEFAULT_BASE = "https://api.elevenlabs.io"

_MAX_REDIRECTS = 3
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})

#: 各后端原生的音频输出格式。默认全给 wav：QQ/NapCat 那条链路对 wav 最稳，
#: 让 NapCat 自己去转 SILK，比自己生成 SILK 再发要可靠。
BREEZE_FORMAT = "wav"
OPENAI_FORMAT = "wav"
EDGE_FORMAT = "audio-24khz-48kbitrate-mono-mp3"


class SpeechError(Exception):
    """后端返回的错误，或调用后端时出的错。"""

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        code: str | None = None,
        retry_after: float | None = None,
        retryable: bool = True,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.retry_after = retry_after
        self.retryable = retryable


@dataclass(slots=True)
class SpeechRequest:
    """一次合成请求。字段取各家的并集，后端负责挑自己用得上的。"""

    text: str
    voice: str = ""
    instructions: str | None = None
    language: str | None = None
    model: str | None = None
    speed: float = 1.0
    volume: float = 1.0
    output_format: str = ""

    def format_for(self, default: str) -> str:
        return (self.output_format or default or "").strip()


@dataclass(slots=True)
class SpeechResult:
    """合成结果：音频字节 + 实际用的格式 + 是哪个后端出的。"""

    audio: bytes
    fmt: str
    provider: str
    voice: str
    elapsed: float = 0.0
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def extension(self) -> str:
        fmt = (self.fmt or "").lower()
        if "wav" in fmt or "riff" in fmt or "pcm" in fmt:
            return ".wav"
        if "mpeg" in fmt or "mp3" in fmt:
            return ".mp3"
        if "opus" in fmt:
            return ".opus"
        if "ogg" in fmt:
            return ".ogg"
        return ".wav"


def _origin(url: str) -> tuple[str, str, int]:
    parsed = urlsplit(url)
    scheme = parsed.scheme.lower()
    try:
        port = parsed.port
    except ValueError:
        port = None
    if port is None:
        port = {"http": 80, "https": 443}.get(scheme, 0)
    return scheme, (parsed.hostname or "").lower(), port


def _short(value: str, limit: int = 300) -> str:
    value = (value or "").strip()
    return value if len(value) <= limit else value[: limit - 1] + "…"


def _parse_error(status: int, headers: Any, body: bytes) -> SpeechError:
    """把后端错误响应翻成一句人能看懂的话。"""
    code: str | None = None
    detail = ""
    try:
        data = json.loads(body.decode("utf-8")) if body else None
    except (UnicodeDecodeError, json.JSONDecodeError):
        data = None

    if isinstance(data, dict):
        raw_code = data.get("code")
        if raw_code:
            code = str(raw_code)
        fragments: list[str] = []
        for key in ("error", "detail", "message"):
            value = data.get(key)
            if not value:
                continue
            fragments.append(
                value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
            )
        detail = " - ".join(dict.fromkeys(fragments))
    elif body:
        detail = body.decode("utf-8", "ignore")

    message = f"HTTP {status}"
    if code:
        message += f" ({code})"
    if detail:
        message += "：" + _short(detail.strip())

    retry_after: float | None = None
    raw_retry = headers.get("Retry-After") if headers else None
    if raw_retry:
        try:
            retry_after = float(raw_retry)
        except (TypeError, ValueError):
            retry_after = None

    # 4xx 里除了 408/429 都是「配置错了」，重试没意义，也不该拿兜底盖过去
    retryable = status >= 500 or status in (408, 429)
    return SpeechError(
        message, status=status, code=code, retry_after=retry_after, retryable=retryable
    )


class _HTTPProvider:
    """带 key 的 HTTP 后端共用的请求骨架。"""

    name = "http"
    default_format = "wav"

    def __init__(self, settings: dict[str, Any]) -> None:
        self.api_base = str(settings.get("api_base") or "").strip().rstrip("/")
        self.api_key = str(settings.get("api_key") or "").strip()
        self.timeout = float(settings.get("timeout") or 30)

    def _headers(self) -> dict[str, str]:
        raise NotImplementedError

    async def _request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        params: dict[str, Any] | None = None,
        payload: dict[str, Any] | None = None,
        data: bytes | None = None,
    ) -> tuple[int, Any, bytes]:
        """手动跟重定向，且只在同源内跟。

        aiohttp 自动跟重定向会把所有 header 一起带过去，跨站一跳就等于把
        API Key 送给了别人。这里改成自己跟，越界直接拒绝。
        """
        if aiohttp is None:
            raise SpeechError("缺少 aiohttp，无法请求语音后端。", retryable=False)

        allowed = _origin(self.api_base or url)
        current_method = method
        current_url = url
        current_params = params
        current_payload = payload
        current_data = data

        for _ in range(_MAX_REDIRECTS + 1):
            async with aiohttp.ClientSession() as session:
                async with session.request(
                    current_method,
                    current_url,
                    params=current_params,
                    json=current_payload,
                    data=current_data,
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(total=self.timeout),
                    allow_redirects=False,
                ) as response:
                    body = await response.read()
                    location = response.headers.get("Location")
                    if response.status not in _REDIRECT_STATUSES or not location:
                        return response.status, response.headers, body

                    next_url = urljoin(str(response.url), location)
                    if _origin(next_url) != allowed:
                        raise SpeechError(
                            "后端返回了跨站重定向，为保护 API Key 已拒绝跟随。",
                            retryable=False,
                        )
                    current_params = None
                    if response.status == 303 or (
                        response.status in (301, 302) and current_method != "GET"
                    ):
                        current_method = "GET"
                        current_payload = None
                        current_data = None
                    current_url = next_url

        raise SpeechError("后端重定向次数过多。")

    def _wrap_transport(self, exc: BaseException) -> SpeechError:
        if isinstance(exc, SpeechError):
            return exc
        if isinstance(exc, asyncio.TimeoutError):
            return SpeechError("语音后端超时。")
        return SpeechError(f"连不上语音后端：{_short(str(exc), 120)}")

    async def synthesize(self, request: SpeechRequest) -> SpeechResult:
        raise NotImplementedError

    async def list_voices(self) -> list[dict[str, Any]]:
        return []


class BreezeProvider(_HTTPProvider):
    """Breeze Blue：``POST {base}/v1/text-to-speech/{voice_id}``。"""

    name = "breeze"
    default_format = BREEZE_FORMAT

    def __init__(self, settings: dict[str, Any]) -> None:
        super().__init__(settings)
        base = (self.api_base or BREEZE_DEFAULT_BASE).strip().rstrip("/")
        if base.endswith("/v1"):
            base = base[: -len("/v1")]
        self.api_base = base
        self.default_voice = str(settings.get("default_voice") or "").strip()

    def _headers(self) -> dict[str, str]:
        return {
            "xi-api-key": self.api_key,
            "user-agent": "astrbot-plugin-amo-speechsound/1.0.0",
        }

    def _payload(self, request: SpeechRequest) -> dict[str, Any]:
        payload: dict[str, Any] = {"text": request.text}
        if request.model:
            payload["model_id"] = request.model
        if request.language:
            payload["language_code"] = request.language
        if request.instructions:
            payload["instructions"] = request.instructions

        voice_settings: dict[str, Any] = {}
        if abs(request.speed - 1.0) > 1e-6:
            voice_settings["speed"] = request.speed
        if abs(request.volume - 1.0) > 1e-6:
            voice_settings["volume"] = request.volume
        if voice_settings:
            payload["voice_settings"] = voice_settings
        return payload

    async def synthesize(self, request: SpeechRequest) -> SpeechResult:
        if not self.api_base:
            raise SpeechError(
                "没填 Breeze Blue 的 API 地址（api_base），先去配置面板填写。",
                retryable=False,
            )
        if not self.api_key:
            raise SpeechError("没填 Breeze Blue 的 API Key。", retryable=False)
        voice = request.voice or self.default_voice
        if not voice:
            raise SpeechError("没选音色，先去面板拉取音色再试。", retryable=False)

        fmt = request.format_for(self.default_format)
        url = f"{self.api_base}/v1/text-to-speech/{quote(voice, safe='')}"
        headers = {**self._headers(), "accept": "audio/*"}
        started = time.time()
        try:
            status, resp_headers, body = await self._request(
                "POST",
                url,
                params={"output_format": fmt, "delivery": "sync"},
                payload=self._payload(request),
                headers=headers,
            )
        except SpeechError:
            raise
        except BaseException as exc:  # noqa: BLE001 - 统一翻译成 SpeechError
            raise self._wrap_transport(exc) from exc

        if status != 200:
            raise _parse_error(status, resp_headers, body)
        if not body:
            raise SpeechError("风格后端返回了空音频。", status=200)
        return SpeechResult(
            audio=body,
            fmt=fmt,
            provider=self.name,
            voice=voice,
            elapsed=time.time() - started,
            extra={"history_item_id": resp_headers.get("history-item-id")},
        )

    async def list_voices(
        self, *, search: str = "", language: str = "", limit: int = 50
    ) -> list[dict[str, Any]]:
        """拉账号可用的音色。面板只让选、不让手填 voice_id。"""
        if not self.api_key:
            raise SpeechError("没填 Breeze Blue 的 API Key。", retryable=False)
        params: dict[str, Any] = {"page_size": max(1, min(int(limit or 50), 100))}
        if search:
            params["search"] = search
        if language:
            params["language_code"] = language
        headers = {**self._headers(), "accept": "application/json"}
        try:
            status, resp_headers, body = await self._request(
                "GET", f"{self.api_base}/v1/voices", params=params, headers=headers
            )
        except SpeechError:
            raise
        except BaseException as exc:  # noqa: BLE001
            raise self._wrap_transport(exc) from exc

        if status != 200:
            raise _parse_error(status, resp_headers, body)
        try:
            data = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise SpeechError("音色列表不是合法 JSON。") from exc
        return _normalize_voices(data)


def _normalize_voices(data: Any) -> list[dict[str, Any]]:
    """把各家五花八门的音色列表压成 {id, name, language, gender, age, desc}。"""
    items: list[Any] = []
    if isinstance(data, dict):
        for key in ("voices", "data", "items", "result"):
            value = data.get(key)
            if isinstance(value, list):
                items = value
                break
        if not items and isinstance(data.get("voices"), dict):
            items = list(data["voices"].values())
    elif isinstance(data, list):
        items = data

    voices: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        vid = str(
            item.get("voice_id") or item.get("id") or item.get("voiceId") or ""
        ).strip()
        if not vid or vid in seen:
            continue
        seen.add(vid)
        voices.append(
            {
                "id": vid,
                "name": str(
                    item.get("name") or item.get("display_name") or vid
                ).strip(),
                "language": str(
                    item.get("language_code") or item.get("language") or ""
                ).strip(),
                "gender": str(item.get("gender") or "").strip(),
                "age": str(item.get("age") or "").strip(),
                "desc": _short(
                    str(
                        item.get("description")
                        or item.get("preview_text")
                        or item.get("labels", {}).get("description", "")
                        if isinstance(item.get("labels"), dict)
                        else item.get("description") or ""
                    ),
                    120,
                ),
                "preview": str(item.get("preview_url") or "").strip(),
            }
        )
    return voices


class OpenAIProvider(_HTTPProvider):
    """OpenAI 兼容：``POST {base}/audio/speech``。"""

    name = "openai"
    default_format = OPENAI_FORMAT

    def __init__(self, settings: dict[str, Any]) -> None:
        super().__init__(settings)
        # 空壳默认：地址/模型都不预填（用户面板填写；未填在 synthesize 里提示）。
        self.api_base = (self.api_base or OPENAI_DEFAULT_BASE).strip().rstrip("/")
        self.default_voice = str(settings.get("default_voice") or "").strip()
        self.default_model = str(settings.get("model_id") or "").strip()

    def _headers(self) -> dict[str, str]:
        return {
            "authorization": f"Bearer {self.api_key}",
            "user-agent": "astrbot-plugin-amo-speechsound/1.0.0",
        }

    async def synthesize(self, request: SpeechRequest) -> SpeechResult:
        if not self.api_base:
            raise SpeechError(
                "没填 API 地址（api_base），先去配置面板填写。", retryable=False
            )
        if not self.api_key:
            raise SpeechError("没填 API Key。", retryable=False)
        model = (request.model or self.default_model).strip()
        if not model:
            raise SpeechError("没填语音模型（model_id），先去配置面板填写。", retryable=False)
        voice = request.voice or self.default_voice
        if not voice:
            raise SpeechError("没选音色，先去面板拉取音色再试。", retryable=False)

        fmt = request.format_for(self.default_format)
        payload: dict[str, Any] = {
            "model": model,
            "input": request.text,
            "voice": voice,
            "response_format": fmt,
        }
        if abs(request.speed - 1.0) > 1e-6:
            payload["speed"] = request.speed

        started = time.time()
        try:
            status, resp_headers, body = await self._request(
                "POST",
                f"{self.api_base}/audio/speech",
                payload=payload,
                headers={**self._headers(), "accept": "audio/*"},
            )
        except SpeechError:
            raise
        except BaseException as exc:  # noqa: BLE001
            raise self._wrap_transport(exc) from exc

        if status != 200:
            raise _parse_error(status, resp_headers, body)
        if not body:
            raise SpeechError("后端返回了空音频。", status=200)
        return SpeechResult(
            audio=body,
            fmt=fmt,
            provider=self.name,
            voice=voice,
            elapsed=time.time() - started,
        )

    async def list_voices(self) -> list[dict[str, Any]]:
        """OpenAI 兼容网关大多没有音色列表接口，回一份常用内置音色。"""
        return [
            {"id": "alloy", "name": "alloy", "language": "multi", "gender": "", "age": "", "desc": "中性", "preview": ""},
            {"id": "echo", "name": "echo", "language": "multi", "gender": "男", "age": "", "desc": "温和男声", "preview": ""},
            {"id": "fable", "name": "fable", "language": "zh" if False else "multi", "gender": "", "age": "", "desc": "叙事感", "preview": ""},
            {"id": "onyx", "name": "onyx", "language": "multi", "gender": "男", "age": "", "desc": "低沉男声", "preview": ""},
            {"id": "nova", "name": "nova", "language": "multi", "gender": "女", "age": "", "desc": "清亮女声", "preview": ""},
            {"id": "shimmer", "name": "shimmer", "language": "multi", "gender": "女", "age": "", "desc": "柔和女声", "preview": ""},
        ]


class ElevenLabsProvider(_HTTPProvider):
    """ElevenLabs：``POST {base}/v1/text-to-speech/{voice_id}``。

    地址、Key、模型（model_id）、音色（voice_id）全部来自配置；base 缺省
    ``https://api.elevenlabs.io``，用户填了 api_base 就以配置为准。
    """

    name = "elevenlabs"
    default_format = "mp3"

    def __init__(self, settings: dict[str, Any]) -> None:
        super().__init__(settings)
        self.api_base = (self.api_base or ELEVENLABS_DEFAULT_BASE).rstrip("/")
        self.default_voice = str(settings.get("default_voice") or "").strip()
        self.default_model = str(settings.get("model_id") or "").strip()

    def _headers(self) -> dict[str, str]:
        return {
            "xi-api-key": self.api_key,
            "user-agent": "astrbot-plugin-amo-speechsound/1.0.0",
        }

    async def synthesize(self, request: SpeechRequest) -> SpeechResult:
        if not self.api_key:
            raise SpeechError("没填 ElevenLabs 的 API Key。", retryable=False)
        voice = request.voice or self.default_voice
        if not voice:
            raise SpeechError("没填音色（voice_id），在语音配置里填 default_voice 再试。", retryable=False)

        fmt = request.format_for(self.default_format)
        params: dict[str, Any] = {"output_format": fmt}
        model = request.model or self.default_model
        if model:
            params["model_id"] = model
        url = f"{self.api_base}/v1/text-to-speech/{quote(voice, safe='')}"
        payload: dict[str, Any] = {"text": request.text}
        started = time.time()
        try:
            status, resp_headers, body = await self._request(
                "POST",
                url,
                params=params,
                payload=payload,
                headers={**self._headers(), "accept": "audio/*"},
            )
        except SpeechError:
            raise
        except BaseException as exc:  # noqa: BLE001
            raise self._wrap_transport(exc) from exc

        if status != 200:
            raise _parse_error(status, resp_headers, body)
        if not body:
            raise SpeechError("ElevenLabs 返回了空音频。", status=200)
        return SpeechResult(
            audio=body,
            fmt=fmt,
            provider=self.name,
            voice=voice,
            elapsed=time.time() - started,
        )

    async def list_voices(self) -> list[dict[str, Any]]:
        """拉账号里的音色列表，面板只让选、不让手填 voice_id。"""
        if not self.api_key:
            raise SpeechError("没填 ElevenLabs 的 API Key。", retryable=False)
        headers = {**self._headers(), "accept": "application/json"}
        try:
            status, resp_headers, body = await self._request(
                "GET", f"{self.api_base}/v1/voices", headers=headers
            )
        except SpeechError:
            raise
        except BaseException as exc:  # noqa: BLE001
            raise self._wrap_transport(exc) from exc
        if status != 200:
            raise _parse_error(status, resp_headers, body)
        try:
            data = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise SpeechError("音色列表不是合法 JSON。") from exc
        return _normalize_voices(data)


class AzureProvider(_HTTPProvider):
    """Azure Speech（微软语音）：``POST {base}/text-to-speech/{voice}?api-version=…``。

    endpoint 带区域（如 ``https://eastasia.tts.speech.microsoft.com``），
    没有放之四海的缺省，必须用户自己填 api_base；Key、音色、api-version
    全部来自配置。SSML 请求体，语速映射到 ``<prosody rate>``。
    """

    name = "azure"
    default_format = "audio-24khz-48kbitrate-mono-mp3"
    DEFAULT_API_VERSION = "2024-10-01"

    def __init__(self, settings: dict[str, Any]) -> None:
        super().__init__(settings)
        self.default_voice = str(settings.get("default_voice") or "").strip()
        self.api_version = (
            str(settings.get("api_version") or "").strip() or self.DEFAULT_API_VERSION
        )

    def _headers(self) -> dict[str, str]:
        return {
            "Ocp-Apim-Subscription-Key": self.api_key,
            "Content-Type": "application/ssml+xml",
            "User-Agent": "astrbot-plugin-amo-speechsound/1.0.0",
        }

    @staticmethod
    def _ssml(text: str, voice: str, speed: float, language: str) -> str:
        delta = int(round((speed - 1.0) * 100))
        escaped = (
            str(text)
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
        )
        return (
            "<speak version='1.0' xmlns='http://www.w3.org/2001/10/synthesis'"
            f" xml:lang='{language}'>"
            f"<voice name='{voice}'><prosody rate='{delta:+d}%'>{escaped}</prosody>"
            "</voice></speak>"
        )

    async def synthesize(self, request: SpeechRequest) -> SpeechResult:
        if not self.api_base:
            raise SpeechError(
                "Azure 要填完整 endpoint（含区域），如 https://eastasia.tts.speech.microsoft.com。",
                retryable=False,
            )
        if not self.api_key:
            raise SpeechError("没填 Azure 的 API Key。", retryable=False)
        voice = request.voice or self.default_voice
        if not voice:
            raise SpeechError("没填音色，在语音配置里填 default_voice（如 zh-CN-XiaoxiaoNeural）再试。", retryable=False)

        fmt = request.format_for(self.default_format)
        language = request.language or "zh-CN"
        ssml = self._ssml(request.text, voice, request.speed, language)
        url = f"{self.api_base}/text-to-speech/{quote(voice, safe='')}"
        headers = {**self._headers(), "X-Microsoft-OutputFormat": fmt}
        started = time.time()
        try:
            status, resp_headers, body = await self._request(
                "POST",
                url,
                params={"api-version": self.api_version},
                data=ssml.encode("utf-8"),
                headers=headers,
            )
        except SpeechError:
            raise
        except BaseException as exc:  # noqa: BLE001
            raise self._wrap_transport(exc) from exc

        if status != 200:
            raise _parse_error(status, resp_headers, body)
        if not body:
            raise SpeechError("Azure 返回了空音频。", status=200)
        return SpeechResult(
            audio=body,
            fmt=fmt,
            provider=self.name,
            voice=voice,
            elapsed=time.time() - started,
        )


def _sniff_audio_format(body: bytes) -> str:
    """按文件头猜音频格式；猜不出来当 mp3（多数聊天链路都吃）。"""
    head = body[:4]
    if head == b"RIFF":
        return "wav"
    if head == b"OggS":
        return "ogg"
    if body[:3] == b"ID3" or (len(body) > 1 and body[0] == 0xFF and (body[1] & 0xE0) == 0xE0):
        return "mp3"
    return "mp3"


def _dig_json(payload: Any, path: str) -> Any:
    """按 ``data.audio`` 这种路径从 JSON 里取值；取不到返回 None。"""
    current = payload
    for part in str(path or "").split("."):
        part = part.strip()
        if not part:
            continue
        if isinstance(current, dict):
            current = current.get(part)
        elif isinstance(current, list) and part.isdigit():
            index = int(part)
            current = current[index] if index < len(current) else None
        else:
            return None
    return current


class CustomVoiceProvider(_HTTPProvider):
    """自定义端点：完整 URL + 请求体模板 + 响应路径。

    接本地 GPT-SoVITS 原生接口、自建 TTS 服务、任意网关。请求体是模板
    （``{text}``/``{voice}``/``{model}``/``{speed}`` 占位，JSON 转义后替换）；
    响应默认整包当音频字节（GPT-SoVITS 等直接回 wav 的服务），后端回 JSON
    时配 ``custom_response_path`` 按路径取 url/base64。
    """

    name = "custom"
    default_format = ""

    DEFAULT_BODY = '{"text": "{text}", "voice": "{voice}", "model": "{model}"}'

    def __init__(self, settings: dict[str, Any]) -> None:
        super().__init__(settings)
        self.custom_url = str(settings.get("custom_url") or "").strip()
        self.body_template = str(settings.get("custom_body") or "").strip() or self.DEFAULT_BODY
        self.response_path = str(settings.get("custom_response_path") or "").strip()
        self.default_voice = str(settings.get("default_voice") or "").strip()
        self.default_model = str(settings.get("model_id") or "").strip()

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json", "accept": "*/*"}
        if self.api_key:
            headers["authorization"] = f"Bearer {self.api_key}"
        return headers

    def _payload(self, request: SpeechRequest, voice: str) -> dict[str, Any]:
        text = self.body_template
        text = text.replace("{text}", json.dumps(str(request.text), ensure_ascii=False)[1:-1])
        text = text.replace("{voice}", json.dumps(voice, ensure_ascii=False)[1:-1])
        text = text.replace("{model}", json.dumps(self.default_model, ensure_ascii=False)[1:-1])
        text = text.replace("{speed}", json.dumps(request.speed)[1:-1])
        try:
            payload = json.loads(text)
        except Exception as exc:
            raise SpeechError("custom_body 不是合法 JSON：%s" % exc, retryable=False) from exc
        if not isinstance(payload, dict):
            raise SpeechError("custom_body 要是一个 JSON 对象。", retryable=False)
        return payload

    async def _download_audio(self, url: str) -> bytes:
        if aiohttp is None:
            raise SpeechError("自定义后端回的是音频 URL，但缺 aiohttp 下载不了。", retryable=False)
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(
                    url, timeout=aiohttp.ClientTimeout(total=self.timeout)
                ) as resp:
                    body = await resp.read()
        except BaseException as exc:  # noqa: BLE001
            raise self._wrap_transport(exc) from exc
        if not body:
            raise SpeechError("自定义后端返回的音频 URL 是空的。")
        return body

    async def synthesize(self, request: SpeechRequest) -> SpeechResult:
        if not self.custom_url.startswith(("http://", "https://")):
            raise SpeechError("自定义语音后端要填完整的 custom_url（http(s)://…）。", retryable=False)
        voice = request.voice or self.default_voice
        payload = self._payload(request, voice)
        started = time.time()
        try:
            status, resp_headers, body = await self._request(
                "POST",
                self.custom_url,
                payload=payload,
                headers=self._headers(),
            )
        except SpeechError:
            raise
        except BaseException as exc:  # noqa: BLE001
            raise self._wrap_transport(exc) from exc

        if status != 200:
            raise _parse_error(status, resp_headers, body)
        if not body:
            raise SpeechError("自定义语音后端返回了空响应。", status=200)

        if self.response_path:
            try:
                data = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise SpeechError(
                    "配了 custom_response_path 但响应不是 JSON；直接回音频字节的服务请把该项留空。"
                ) from exc
            value = _dig_json(data, self.response_path)
            if isinstance(value, str):
                text = value.strip()
                audio = b""
                if text.startswith(("http://", "https://")):
                    audio = await self._download_audio(text)
                else:
                    if text.startswith("data:"):
                        text = text.split(",", 1)[-1]
                    import base64 as _b64

                    try:
                        audio = _b64.b64decode(text, validate=True)
                    except Exception:
                        raise SpeechError("custom_response_path 取到的不是 base64 音频。")
                if not audio:
                    raise SpeechError("custom_response_path 取到的音频是空的。")
                return SpeechResult(
                    audio=audio,
                    fmt=_sniff_audio_format(audio),
                    provider=self.name,
                    voice=voice,
                    elapsed=time.time() - started,
                )
            if isinstance(value, (list, tuple)) and value:
                value = value[0]
            raise SpeechError("custom_response_path 没取到音频：%s" % self.response_path)

        fmt = _sniff_audio_format(body)
        return SpeechResult(
            audio=body,
            fmt=fmt,
            provider=self.name,
            voice=voice,
            elapsed=time.time() - started,
        )


class EdgeProvider(_HTTPProvider):
    """微软 Edge 朗读：免费、零配置，只做兜底。

    这里**不自己实现协议**：微软那边用 ``Sec-MS-GEC`` 做了 DRM 签名，签名算法
    来自 GPL 的 ``edge-tts`` 项目，抄进来会把本插件的 MIT 协议污染掉。所以只在
    运行时可选地调用 ``edge_tts`` 包——装了就用，没装就给一句能看懂的提示。

    它没有 ``instructions``、没有情绪、音色固定，定位很明确：主后端不行时，
    别让用户看到报错。
    """

    name = "edge"
    default_format = "audio-24khz-48kbitrate-mono-mp3"

    #: 常用中文音色。面板里列出来给人选，不额外请求微软的列表接口。
    VOICES = [
        {"id": "zh-CN-XiaoxiaoNeural", "name": "晓晓", "language": "zh-CN", "gender": "女", "age": "青年", "desc": "温暖、自然，通用首选", "preview": ""},
        {"id": "zh-CN-XiaoyiNeural", "name": "晓伊", "language": "zh-CN", "gender": "女", "age": "青年", "desc": "明亮、活泼", "preview": ""},
        {"id": "zh-CN-YunxiNeural", "name": "云希", "language": "zh-CN", "gender": "男", "age": "青年", "desc": "清爽男声", "preview": ""},
        {"id": "zh-CN-YunxiaNeural", "name": "云夏", "language": "zh-CN", "gender": "男", "age": "少年", "desc": "少年感", "preview": ""},
        {"id": "zh-CN-YunjianNeural", "name": "云健", "language": "zh-CN", "gender": "男", "age": "青年", "desc": "沉稳", "preview": ""},
        {"id": "zh-CN-liaoning-XiaobeiNeural", "name": "晓北", "language": "zh-CN", "gender": "女", "age": "青年", "desc": "东北口音", "preview": ""},
        {"id": "zh-CN-shaanxi-XiaoniNeural", "name": "晓妮", "language": "zh-CN", "gender": "女", "age": "青年", "desc": "陕西口音", "preview": ""},
        {"id": "zh-TW-HsiaoChenNeural", "name": "曉臻", "language": "zh-TW", "gender": "女", "age": "青年", "desc": "台湾腔", "preview": ""},
    ]

    def __init__(self, settings: dict[str, Any]) -> None:
        super().__init__(settings)
        self.default_voice = (
            str(settings.get("edge_voice") or "").strip() or "zh-CN-XiaoxiaoNeural"
        )

    async def list_voices(self) -> list[dict[str, Any]]:
        return [dict(item) for item in self.VOICES]

    @staticmethod
    def _rate(speed: float) -> str:
        delta = int(round((speed - 1.0) * 100))
        return f"{delta:+d}%"

    async def synthesize(self, request: SpeechRequest) -> SpeechResult:
        try:
            import edge_tts
        except ImportError as exc:
            raise SpeechError(
                "Edge 兜底要装 edge_tts 才能用：在容器里执行 pip install edge-tts。"
                "（也可以按 README 配置任意一个 AstrBot 自带 TTS 作为兜底。）",
                retryable=False,
            ) from exc

        voice = request.voice or self.default_voice
        started = time.time()
        kwargs: dict[str, Any] = {"text": request.text, "voice": voice}
        if abs(request.speed - 1.0) > 1e-6:
            kwargs["rate"] = self._rate(request.speed)

        buffer = bytearray()
        try:
            communicate = edge_tts.Communicate(**kwargs)
            async for chunk in communicate.stream():
                if chunk.get("type") == "audio" and chunk.get("data"):
                    buffer.extend(chunk["data"])
        except SpeechError:
            raise
        except BaseException as exc:  # noqa: BLE001
            raise self._wrap_transport(exc) from exc

        if not buffer:
            raise SpeechError("Edge 朗读返回了空音频。")
        return SpeechResult(
            audio=bytes(buffer),
            fmt=self.default_format,
            provider=self.name,
            voice=voice,
            elapsed=time.time() - started,
        )


PROVIDERS = {
    "breeze": BreezeProvider,
    "openai": OpenAIProvider,
    "elevenlabs": ElevenLabsProvider,
    "azure": AzureProvider,
    "custom": CustomVoiceProvider,
    "edge": EdgeProvider,
}

#: 常见叫法 → 注册名（面板/配置文件里怎么写都认）
PROVIDER_ALIASES = {
    "eleven": "elevenlabs",
    "eleven_labs": "elevenlabs",
    "openai_tts": "openai",
    "azure_speech": "azure",
    "azure-tts": "azure",
    "microsoft": "azure",
    "ms": "azure",
    "edge_tts": "edge",
    "microsoft_edge": "edge",
    "local": "custom",
    "sovits": "custom",
    "gpt_sovits": "custom",
    "gpt-sovits": "custom",
    "cosyvoice": "custom",
}


def build_provider(name: str, settings: dict[str, Any]):
    """按名字建后端；不认识的配置一律退回 edge（免费、能出声）。"""
    key = (name or "").strip().lower()
    key = PROVIDER_ALIASES.get(key, key)
    factory = PROVIDERS.get(key) or EdgeProvider
    return factory(settings)


def provider_names() -> list[str]:
    return list(PROVIDERS)
