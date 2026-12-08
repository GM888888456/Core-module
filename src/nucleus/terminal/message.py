# -*- coding: utf-8 -*-
"""Message 统一消息模型（方案 4.3）：跨平台统一消息，保留完整来源语义。

规矩（方案 4.3）：
- 必须区分"消息是谁发出的""消息发给谁""消息来自哪个平台""模型是否已经处理"；
- 禁止把所有来源压成 user/assistant 两种角色后丢失语义；
- 消息不只是纯文本：content_parts 支持文本/图片/文件/音频/视频分段；
- sequence_number 由会话存储（4.2）分配，保证排序稳定（时间 + 序列号双重校验）。
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional

# ---------------------------------------------------------------------------
# 枚举
# ---------------------------------------------------------------------------


class MessageRole(str, Enum):
    SYSTEM = "system"
    DEVELOPER = "developer"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"
    #: 平台自定义角色（QQ 群事件、iOS 系统通知等），保留原值不压扁
    PLATFORM = "platform"
    CUSTOM = "custom"


class MessageSource(str, Enum):
    USER_INPUT = "user_input"
    MODEL_OUTPUT = "model_output"
    PLUGIN = "plugin"
    PLATFORM_EVENT = "platform_event"
    IMPORTED = "imported"
    SYSTEM = "system"


class MessageType(str, Enum):
    TEXT = "text"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    EVENT = "event"
    ATTACHMENT = "attachment"
    SYSTEM = "system"


class MessageStatus(str, Enum):
    PENDING = "pending"
    STREAMING = "streaming"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ContentPartKind(str, Enum):
    TEXT = "text"
    IMAGE = "image"
    FILE = "file"
    AUDIO = "audio"
    VIDEO = "video"
    STRUCTURED = "structured"  # 工具调用/结构化 JSON 段


# ---------------------------------------------------------------------------
# 模型
# ---------------------------------------------------------------------------


@dataclass
class ContentPart:
    """消息分段：文本、图片、文件、音频、视频、结构化内容。"""

    kind: str = ContentPartKind.TEXT.value
    text: str = ""
    #: 资源引用：本地路径 / attachment_id / URL（按 kind 与平台约定）
    ref: str = ""
    mime_type: str = ""
    file_name: str = ""
    size_bytes: int = 0
    #: 结构化数据（tool_call 参数、tool_result、平台原始段等）
    data: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {"kind": self.kind}
        if self.text:
            d["text"] = self.text
        if self.ref:
            d["ref"] = self.ref
        if self.mime_type:
            d["mime_type"] = self.mime_type
        if self.file_name:
            d["file_name"] = self.file_name
        if self.size_bytes:
            d["size_bytes"] = self.size_bytes
        if self.data:
            d["data"] = self.data
        return d

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "ContentPart":
        return cls(
            kind=d.get("kind", ContentPartKind.TEXT.value),
            text=d.get("text", ""),
            ref=d.get("ref", ""),
            mime_type=d.get("mime_type", ""),
            file_name=d.get("file_name", ""),
            size_bytes=int(d.get("size_bytes", 0) or 0),
            data=dict(d.get("data") or {}),
        )


@dataclass
class TokenUsage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cached_tokens: int = 0
    model: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "cached_tokens": self.cached_tokens,
            "model": self.model,
        }

    @classmethod
    def from_dict(cls, d: Optional[Dict[str, Any]]) -> "TokenUsage":
        d = d or {}
        return cls(
            prompt_tokens=int(d.get("prompt_tokens", 0) or 0),
            completion_tokens=int(d.get("completion_tokens", 0) or 0),
            total_tokens=int(d.get("total_tokens", 0) or 0),
            cached_tokens=int(d.get("cached_tokens", 0) or 0),
            model=str(d.get("model", "") or ""),
        )


@dataclass
class Message:
    """统一消息（方案 4.3 建议字段全集）。

    来源语义四问（方案 4.3 红线）：
    - 谁发出的：``sender_id`` / ``sender_name`` / ``role``；
    - 发给谁：``recipient_id``；
    - 来自哪个平台：``platform``；
    - 模型是否已处理：``model_processed`` + ``status``。
    """

    message_id: str = field(default_factory=lambda: "msg-" + uuid.uuid4().hex[:20])
    session_id: str = ""
    conversation_id: str = ""
    role: str = MessageRole.USER.value
    sender_id: str = ""
    sender_name: str = ""
    recipient_id: str = ""
    platform: str = ""
    content: str = ""
    content_parts: List[ContentPart] = field(default_factory=list)
    source: str = MessageSource.USER_INPUT.value
    message_type: str = MessageType.TEXT.value
    reply_to: str = ""
    thread_id: str = ""
    status: str = MessageStatus.COMPLETED.value
    model_processed: bool = False
    token_usage: TokenUsage = field(default_factory=TokenUsage)
    metadata: Dict[str, Any] = field(default_factory=dict)
    sequence_number: int = 0
    created_at: float = field(default_factory=time.time)
    received_at: float = field(default_factory=time.time)

    # -- 校验与序列化 -----------------------------------------------------------

    def validate(self) -> None:
        from .errors import ValidationError

        if not self.message_id:
            raise ValidationError("message_id required", module="message")
        if not self.session_id:
            raise ValidationError("session_id required", module="message")
        if self.role not in {r.value for r in MessageRole}:
            # 平台自定义角色允许，但必须显式标 PLATFORM/CUSTOM 并携带原值
            if self.role not in {MessageRole.PLATFORM.value, MessageRole.CUSTOM.value}:
                self.metadata.setdefault("original_role", self.role)
                self.role = MessageRole.CUSTOM.value
        if self.status not in {s.value for s in MessageStatus}:
            raise ValidationError(f"invalid message status: {self.status}", module="message")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "message_id": self.message_id,
            "session_id": self.session_id,
            "conversation_id": self.conversation_id,
            "role": self.role,
            "sender_id": self.sender_id,
            "sender_name": self.sender_name,
            "recipient_id": self.recipient_id,
            "platform": self.platform,
            "content": self.content,
            "content_parts": [p.to_dict() for p in self.content_parts],
            "source": self.source,
            "message_type": self.message_type,
            "reply_to": self.reply_to,
            "thread_id": self.thread_id,
            "status": self.status,
            "model_processed": self.model_processed,
            "token_usage": self.token_usage.to_dict(),
            "metadata": self.metadata,
            "sequence_number": self.sequence_number,
            "created_at": self.created_at,
            "received_at": self.received_at,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Message":
        return cls(
            message_id=d.get("message_id") or ("msg-" + uuid.uuid4().hex[:20]),
            session_id=d.get("session_id", ""),
            conversation_id=d.get("conversation_id", ""),
            role=d.get("role", MessageRole.USER.value),
            sender_id=d.get("sender_id", ""),
            sender_name=d.get("sender_name", ""),
            recipient_id=d.get("recipient_id", ""),
            platform=d.get("platform", ""),
            content=d.get("content", ""),
            content_parts=[ContentPart.from_dict(p) for p in (d.get("content_parts") or [])],
            source=d.get("source", MessageSource.USER_INPUT.value),
            message_type=d.get("message_type", MessageType.TEXT.value),
            reply_to=d.get("reply_to", ""),
            thread_id=d.get("thread_id", ""),
            status=d.get("status", MessageStatus.COMPLETED.value),
            model_processed=bool(d.get("model_processed", False)),
            token_usage=TokenUsage.from_dict(d.get("token_usage")),
            metadata=dict(d.get("metadata") or {}),
            sequence_number=int(d.get("sequence_number", 0) or 0),
            created_at=float(d.get("created_at", time.time()) or time.time()),
            received_at=float(d.get("received_at", time.time()) or time.time()),
        )

    # -- 便捷构造 -----------------------------------------------------------------

    @classmethod
    def user_text(cls, session_id: str, text: str, **kw: Any) -> "Message":
        return cls(session_id=session_id, role=MessageRole.USER.value, content=text,
                   source=MessageSource.USER_INPUT.value, **kw)

    @classmethod
    def assistant_text(cls, session_id: str, text: str, **kw: Any) -> "Message":
        return cls(session_id=session_id, role=MessageRole.ASSISTANT.value, content=text,
                   source=MessageSource.MODEL_OUTPUT.value, model_processed=True, **kw)

    @classmethod
    def platform_event(cls, session_id: str, platform: str, payload: Dict[str, Any], **kw: Any) -> "Message":
        """平台事件消息：保留平台名、原始事件与发送者，不压成 user/assistant。"""
        return cls(
            session_id=session_id,
            role=MessageRole.PLATFORM.value,
            platform=platform,
            message_type=MessageType.EVENT.value,
            source=MessageSource.PLATFORM_EVENT.value,
            metadata={"event": payload},
            **kw,
        )


__all__ = [
    "Message",
    "ContentPart",
    "ContentPartKind",
    "MessageRole",
    "MessageSource",
    "MessageType",
    "MessageStatus",
    "TokenUsage",
]