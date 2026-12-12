# -*- coding: utf-8 -*-
"""media_type.py —— 媒体类型判断（Media 层，2026-12-01）

目标：把「这是文字 / 图片 / 表情包 / GIF / 语音」从 Context 里拿出来，
统一由消息组件/OneBot Segment 判断，不再让 context.py 用正则猜。

原则：
- 优先用平台已经给出的类型：face / mface / marketface / sticker / image.sub_type；
- 已知是表情就绝不再交给视觉模型；
- 普通图片、截图、照片仍然走 Vision；
- 这里只做「是什么」，不判断「该不该回」「是不是在叫 Amo」。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum


class MediaType(str, Enum):
    TEXT = "text"
    IMAGE = "image"
    STICKER = "sticker"
    GIF = "gif"
    VOICE = "voice"
    MIXED = "mixed"
    UNKNOWN = "unknown"


#: 常见 QQ 表情 id -> 粗粒度情绪（只用于给模型一个轻量信号，不做画面理解）。
_FACE_SIGNALS = {
    1: "无语", 2: "害羞", 4: "调侃", 5: "难过", 8: "疲惫", 9: "难过",
    10: "无语", 12: "调侃", 13: "开心", 14: "开心", 16: "中性", 21: "害羞",
    23: "嫌弃", 27: "无语", 28: "开心", 32: "疑惑", 36: "委屈", 49: "认可",
    59: "嫌弃",
}

#: Unicode Emoji -> 粗粒度情绪。未列出的 Emoji 统一记「表情」。
_EMOJI_SIGNALS = {
    "😂": "开心", "🤣": "开心", "😄": "开心", "😀": "开心", "😊": "开心",
    "😆": "开心", "😁": "开心", "😭": "难过", "😢": "难过", "😞": "难过",
    "💔": "难过", "🥺": "委屈", "😣": "委屈", "😡": "生气", "🤬": "生气",
    "😤": "生气", "😠": "生气", "😮": "惊讶", "😲": "惊讶", "😱": "惊讶",
    "🤯": "惊讶", "🤔": "疑惑", "😕": "疑惑", "❓": "疑惑", "❔": "疑惑",
    "😳": "害羞", "☺️": "害羞", "😑": "无语", "😒": "无语", "🙄": "无语",
    "😐": "中性", "😶": "中性", "😏": "调侃", "😜": "调侃", "😝": "调侃",
    "😛": "调侃", "👍": "认可", "👌": "认可", "✅": "认可", "👎": "拒绝",
    "❌": "拒绝", "😴": "疲惫", "🥱": "疲惫", "😪": "疲惫",
}

_EMOJI_STRIP_RE = re.compile(
    "[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200D\u20E3\U0001F1E6-\U0001F1FF]"
)
_BRACKET_RE = re.compile(r"\[[^\]]{1,20}\]")

#: 用户明确想看图片/表情时才允许进 Vision（这是「检索条件」，不是回复决策）。
_IMAGE_INTENT_RES = (
    re.compile(r"(?:这个|这张|那个|那张|这个表情|这张图|这张图片|表情包).{0,8}(?:什么|啥|怎么|意思|梗|写|是)"),
    re.compile(r"(?:看看|看一下|识别|翻译|读|念|分析).{0,6}(?:这个|这张|图|表情)"),
    re.compile(r"(?:图里|图片里|表情包里).{0,8}(?:写|是|什么|啥)"),
)


@dataclass
class MediaInfo:
    types: list[str] = field(default_factory=list)
    image_kinds: list[str] = field(default_factory=list)  # 与 Image 组件同序
    has_text: bool = False
    has_emoji: bool = False
    has_image: bool = False
    has_sticker: bool = False
    has_gif: bool = False
    has_voice: bool = False
    sticker_signal: str = ""
    explicit_image_intent: bool = False

    @property
    def kind(self):
        if self.has_image and (self.has_sticker or self.has_gif):
            return MediaType.MIXED
        if self.has_sticker:
            return MediaType.STICKER
        if self.has_gif:
            return MediaType.GIF
        if self.has_image:
            return MediaType.IMAGE
        if self.has_voice:
            return MediaType.VOICE
        if self.has_text:
            return MediaType.TEXT
        return MediaType.UNKNOWN

    @property
    def reaction_only(self):
        """只有表情/GIF、没有普通图片和文字：默认不触发一次回复，也不进 Vision。"""
        # 2026-12-02（P001）：语音 + 表情不能被当成「纯表情」，否则那条语音会被整段丢掉。
        return bool(
            (self.has_sticker or self.has_gif)
            and not self.has_image
            and not self.has_text
            and not self.has_voice
        )


def _raw_segments(event):
    raw = getattr(getattr(event, "message_obj", None), "raw_message", None)
    if raw is None:
        return []
    if isinstance(raw, dict):
        segs = raw.get("message")
    else:
        segs = getattr(raw, "message", None)
        if segs is None and hasattr(raw, "get"):
            try:
                segs = raw.get("message")
            except Exception:
                segs = None
    return [s for s in (segs or []) if isinstance(s, dict)]


def _segment_kind(seg):
    if not isinstance(seg, dict):
        return ""
    kind = str(seg.get("type") or "").lower()
    data = seg.get("data") if isinstance(seg.get("data"), dict) else {}
    if kind in ("face", "mface", "marketface", "bface", "sface", "sticker"):
        return "sticker"
    if kind in ("record", "voice"):
        return "voice"
    if kind == "video":
        return "image"
    if kind != "image":
        return ""
    sub_type = str(data.get("sub_type", "") or "")
    summary = str(data.get("summary", "") or "")
    file_type = str(data.get("type", "") or "").lower()
    file_ref = str(data.get("file") or data.get("url") or "").lower()
    file_ref = file_ref.split("?", 1)[0]
    if sub_type == "1" or file_type in ("sticker", "mface"):
        return "sticker"
    if any(word in summary for word in ("表情", "动画表情", "GIF", "贴图")):
        return "sticker"
    if file_ref.endswith(".gif"):
        return "gif"
    return "image"


def _face_id_from_component(comp):
    for attr in ("id", "face_id", "raw"):
        try:
            value = getattr(comp, attr, None)
        except Exception:
            value = None
        if isinstance(value, int):
            return value
        if isinstance(value, dict):
            for key in ("id", "face_id"):
                try:
                    return int(value.get(key))
                except Exception:
                    continue
    return 0


def _has_text(text):
    body = _BRACKET_RE.sub("", str(text or ""))
    body = _EMOJI_STRIP_RE.sub("", body)
    return bool(re.search(r"[\u4e00-\u9fffA-Za-z0-9]", body))


def _text_signal(text):
    body = str(text or "")
    for char, signal in _EMOJI_SIGNALS.items():
        if char in body:
            return signal
    # 有 Emoji 但不在表里：只记「表情」，不猜内容
    if _EMOJI_STRIP_RE.search(body):
        return "表情"
    return ""


def detect_media(event, text="", urls=None):
    """返回 MediaInfo。只读 event 的组件/原始 Segment，不做网络、不做视觉。"""
    info = MediaInfo()
    info.has_text = _has_text(text)
    info.has_emoji = bool(_EMOJI_STRIP_RE.search(str(text or "")))

    comps = []
    try:
        comps = list(getattr(getattr(event, "message_obj", None), "message", None) or [])
    except Exception:
        comps = []

    raw = _raw_segments(event)
    # 只按 image Segment 对齐 Image 组件；face/mface 不占图片位，避免把照片错判成表情
    raw_image_segs = [s for s in raw if str(s.get("type") or "").lower() == "image"]
    raw_idx = 0
    face_ids = []

    for comp in comps:
        name = type(comp).__name__.lower()
        if "image" in name:
            kind = ""
            if raw_idx < len(raw_image_segs):
                kind = _segment_kind(raw_image_segs[raw_idx])
            raw_idx += 1
            kind = kind or "image"
            info.image_kinds.append(kind)
            info.types.append(kind)
            if kind == "sticker":
                info.has_sticker = True
            elif kind == "gif":
                info.has_gif = True
            else:
                info.has_image = True
        elif "face" in name:
            info.has_sticker = True
            info.types.append("sticker")
            face_ids.append(_face_id_from_component(comp))
        elif "record" in name or "voice" in name:
            info.has_voice = True
            info.types.append("voice")

    # 没有组件（或组件类型认不出）时，用原始 Segment 兜底
    if not info.types and raw:
        for seg in raw:
            kind = _segment_kind(seg)
            if not kind:
                continue
            info.types.append(kind)
            if kind == "sticker":
                info.has_sticker = True
            elif kind == "gif":
                info.has_gif = True
            elif kind == "voice":
                info.has_voice = True
            else:
                info.has_image = True
            if kind in ("image", "sticker", "gif"):
                info.image_kinds.append(kind)

    # 纯 Unicode Emoji / 颜文字：也算反应信号，但不触发视觉
    if (not info.has_text and not info.has_image and not info.has_sticker
            and str(text or "").strip() and len(str(text)) <= 24
            and (info.has_emoji or re.search(r"[^\s\u4e00-\u9fffA-Za-z0-9?？!！。.，,]", str(text)))):
        info.has_sticker = True
        info.types.append("sticker")

    if info.has_sticker:
        info.sticker_signal = _text_signal(text) or next(
            (str(_FACE_SIGNALS[i]) for i in face_ids if i in _FACE_SIGNALS), ""
        ) or "表情"
    elif info.has_gif:
        info.sticker_signal = _text_signal(text) or "动图"

    info.explicit_image_intent = any(rx.search(str(text or "")) for rx in _IMAGE_INTENT_RES)
    return info


def sticker_hint(info):
    """给模型的极简信号；不要图片内容、不要描述。"""
    if not (info.has_sticker or info.has_gif):
        return ""
    signal = str(info.sticker_signal or "表情").strip()
    return "[表情：%s]" % signal if signal else "[表情]"


__all__ = [
    "MediaType", "MediaInfo", "detect_media", "sticker_hint",
]
