# -*- coding: utf-8 -*-
"""撤回登记簿：记住哪些消息被撤回了，供记忆写入/回复链路取用。

抄功能逻辑（非整插件），来源：astrbot_plugin_recall_cancel/main.py——
- `RecallStateManager`：pending 请求 + 已撤回消息两张表，键为 `umo::message_id`，
  monotonic 时间戳 + 过期清理（默认 5 分钟过期、60 秒一轮）；
- 响应序号：同一会话的 LLM 响应记序号，「safe 策略」只清理仍是最新的那条回复
  （`is_latest_response_sequence`），防止误删后来的回复；
- 撤回事件识别口径：notice_type ∈ {group_recall, friend_recall}，
  message_id 为 32 位十六进制（UUID 样）的才算可信平台消息 id；
- 统计计数：检测/拦截/清理各计一次，供命令展示。

适配我们的架构：本模块只做「登记 + 查询 + 过期清理」的纯状态层，不监听事件
（事件解析由 wiring 方做，拿到 message_id/umo 后喂进来）；记忆写入侧用
`is_recalled()` 做闸——撤回过的消息不写记忆、不记情景。另加 `undo_recall`
（误判撤回可撤销）。线程安全用 threading.RLock（我们的链路是线程池＋asyncio
混跑，不用 asyncio.Lock）。无 astrbot 依赖，可独立单测。
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Dict, Optional, Tuple

# 撤回事件的 notice_type（与 recall_cancel 一致，wiring 方解析事件时用）。
NOTICE_GROUP_RECALL = "group_recall"
NOTICE_FRIEND_RECALL = "friend_recall"

# 记录过期时间（秒）：消息 id 在此时间后从登记簿清掉。
DEFAULT_RECORD_EXPIRE_SECONDS = 300.0
# 清理间隔（秒）。
DEFAULT_CLEANUP_INTERVAL = 60.0

# Bot 回复清理策略（recall_cancel 的三档，wiring 方决定怎么处理已撤回的回复）。
BOT_RESPONSE_POLICY_OFF = "off"
BOT_RESPONSE_POLICY_SAFE = "safe"
BOT_RESPONSE_POLICY_LEGACY_LAST = "legacy_last"
BOT_RESPONSE_POLICIES = frozenset({
    BOT_RESPONSE_POLICY_OFF,
    BOT_RESPONSE_POLICY_SAFE,
    BOT_RESPONSE_POLICY_LEGACY_LAST,
})


def normalize_policy(value: object, default: str = BOT_RESPONSE_POLICY_SAFE) -> str:
    policy = str(value or "").strip()
    return policy if policy in BOT_RESPONSE_POLICIES else default


def is_uuid_like(value: object) -> bool:
    """32 位十六进制（可带连字符）才算平台可信消息 id（recall_cancel 的收紧）。"""
    text = str(value or "").strip()
    if not text:
        return False
    compact = text.replace("-", "")
    return len(compact) == 32 and all(ch in "0123456789abcdefABCDEF" for ch in compact)


@dataclass
class PendingRequest:
    """正在处理的 LLM 请求（wiring 方在发请求前登记）。"""
    message_id: str
    unified_msg_origin: str
    sender_id: str = ""
    timestamp: float = field(default_factory=time.monotonic)
    llm_response_preview: Optional[str] = None
    llm_response_started_at: Optional[float] = None
    llm_response_sequence: int = 0
    context_bot_msg_id: Optional[str] = None


@dataclass
class RecalledMessage:
    """已撤回的消息记录。"""
    message_id: str
    unified_msg_origin: str
    operator_id: str = ""
    timestamp: float = field(default_factory=time.monotonic)
    wall_time: float = field(default_factory=time.time)
    context_user_removed: bool = False
    context_bot_removed: bool = False


class RecallRegistry:
    """撤回状态登记簿（线程安全）。"""

    def __init__(self) -> None:
        self._pending: Dict[str, PendingRequest] = {}
        self._recalled: Dict[str, RecalledMessage] = {}
        self._response_sequences: Dict[str, int] = {}
        self._lock = threading.RLock()
        # 统计（recall_cancel 的 PluginStats 口径）。
        self.recalls_detected = 0
        self.llm_requests_blocked = 0
        self.llm_responses_blocked = 0
        self.send_blocked = 0
        self.context_user_cleaned = 0
        self.context_bot_cleaned = 0

    # ---- 键 ----

    @staticmethod
    def compose_key(unified_msg_origin: str, message_id: str) -> str:
        return "%s::%s" % (unified_msg_origin or "", message_id or "")

    # ---- pending 请求 ----

    def note_pending(self, message_id: str, unified_msg_origin: str,
                     sender_id: str = "") -> None:
        key = self.compose_key(unified_msg_origin, message_id)
        with self._lock:
            self._pending[key] = PendingRequest(
                message_id=str(message_id),
                unified_msg_origin=str(unified_msg_origin or ""),
                sender_id=str(sender_id or ""),
            )

    def peek_pending(self, message_id: str, unified_msg_origin: str) -> Optional[PendingRequest]:
        key = self.compose_key(unified_msg_origin, message_id)
        with self._lock:
            return self._pending.get(key)

    def take_pending(self, message_id: str, unified_msg_origin: str) -> Optional[PendingRequest]:
        key = self.compose_key(unified_msg_origin, message_id)
        with self._lock:
            return self._pending.pop(key, None)

    # ---- 撤回记录 ----

    def note_recall(self, message_id: str, unified_msg_origin: str,
                    operator_id: str = "") -> RecalledMessage:
        key = self.compose_key(unified_msg_origin, message_id)
        with self._lock:
            self.recalls_detected += 1
            record = RecalledMessage(
                message_id=str(message_id),
                unified_msg_origin=str(unified_msg_origin or ""),
                operator_id=str(operator_id or ""),
            )
            self._recalled[key] = record
            return record

    def is_recalled(self, message_id: str, unified_msg_origin: str = "") -> bool:
        if not message_id:
            return False
        key = self.compose_key(unified_msg_origin, message_id)
        with self._lock:
            if key in self._recalled:
                return True
            # 没带 umo 时按 message_id 全表找（撤回事件与写入侧的 umo 口径
            # 可能不一致，宁可多拦一条撤回消息，不可漏放）。
            if not unified_msg_origin:
                return any(
                    rec.message_id == str(message_id) for rec in self._recalled.values()
                )
            return False

    def get_recalled(self, message_id: str, unified_msg_origin: str) -> Optional[RecalledMessage]:
        key = self.compose_key(unified_msg_origin, message_id)
        with self._lock:
            return self._recalled.get(key)

    def undo_recall(self, message_id: str, unified_msg_origin: str = "") -> bool:
        """误判撤销：把撤回记录删掉，返回是否真的撤销了一条。"""
        with self._lock:
            if unified_msg_origin:
                key = self.compose_key(unified_msg_origin, message_id)
                return self._recalled.pop(key, None) is not None
            hit = [k for k, rec in self._recalled.items() if rec.message_id == str(message_id)]
            for key in hit:
                del self._recalled[key]
            return bool(hit)

    def mark_context_removed(self, message_id: str, unified_msg_origin: str,
                             bot_side: bool = False) -> bool:
        record = self.get_recalled(message_id, unified_msg_origin)
        if record is None:
            return False
        with self._lock:
            if bot_side:
                record.context_bot_removed = True
                self.context_bot_cleaned += 1
            else:
                record.context_user_removed = True
                self.context_user_cleaned += 1
        return True

    # ---- 响应序号（safe 策略：只清理仍是最新的回复）----

    def mark_response_seen(self, message_id: str, unified_msg_origin: str,
                           response_preview: str, response_started_at: Optional[float] = None,
                           context_bot_msg_id: Optional[str] = None) -> int:
        key = self.compose_key(unified_msg_origin, message_id)
        with self._lock:
            pending = self._pending.get(key)
            if pending is None:
                return 0
            pending.llm_response_preview = response_preview
            if response_started_at is not None:
                pending.llm_response_started_at = response_started_at
                if pending.llm_response_sequence <= 0:
                    sequence = self._response_sequences.get(unified_msg_origin, 0) + 1
                    self._response_sequences[unified_msg_origin] = sequence
                    pending.llm_response_sequence = sequence
            if context_bot_msg_id is not None:
                pending.context_bot_msg_id = context_bot_msg_id
            return pending.llm_response_sequence

    def is_latest_response(self, unified_msg_origin: str, sequence: int) -> bool:
        with self._lock:
            return self._response_sequences.get(unified_msg_origin, 0) == sequence

    # ---- 过期清理 ----

    def cleanup_expired(self, expire_seconds: float = DEFAULT_RECORD_EXPIRE_SECONDS) -> int:
        """清掉过期的 pending/撤回记录，返回清理条数。"""
        now = time.monotonic()
        cleaned = 0
        with self._lock:
            expired_pending = [
                key for key, item in self._pending.items()
                if now - item.timestamp > expire_seconds
            ]
            for key in expired_pending:
                del self._pending[key]
                cleaned += 1
            expired_recalled = [
                key for key, item in self._recalled.items()
                if now - item.timestamp > expire_seconds
            ]
            for key in expired_recalled:
                del self._recalled[key]
                cleaned += 1
        return cleaned

    def counts(self) -> Tuple[int, int]:
        with self._lock:
            return len(self._pending), len(self._recalled)

    def stats(self) -> Dict[str, int]:
        pending, recalled = self.counts()
        return {
            "recalls_detected": self.recalls_detected,
            "llm_requests_blocked": self.llm_requests_blocked,
            "llm_responses_blocked": self.llm_responses_blocked,
            "send_blocked": self.send_blocked,
            "context_user_cleaned": self.context_user_cleaned,
            "context_bot_cleaned": self.context_bot_cleaned,
            "pending": pending,
            "recalled": recalled,
        }

    def clear(self) -> None:
        with self._lock:
            self._pending.clear()
            self._recalled.clear()
            self._response_sequences.clear()


# ---------------------------------------------------------------------------
# 模块级单例：wiring 方（memory_ops 等）直接 get_registry()，不用传实例。
# ---------------------------------------------------------------------------

_REGISTRY = RecallRegistry()
_REGISTRY_LOCK = threading.Lock()


def get_registry() -> RecallRegistry:
    return _REGISTRY


def reset_registry() -> RecallRegistry:
    """单测用：换一张干净的登记簿。"""
    global _REGISTRY
    with _REGISTRY_LOCK:
        _REGISTRY = RecallRegistry()
    return _REGISTRY


__all__ = [
    "NOTICE_GROUP_RECALL",
    "NOTICE_FRIEND_RECALL",
    "DEFAULT_RECORD_EXPIRE_SECONDS",
    "DEFAULT_CLEANUP_INTERVAL",
    "BOT_RESPONSE_POLICY_OFF",
    "BOT_RESPONSE_POLICY_SAFE",
    "BOT_RESPONSE_POLICY_LEGACY_LAST",
    "BOT_RESPONSE_POLICIES",
    "PendingRequest",
    "RecalledMessage",
    "RecallRegistry",
    "normalize_policy",
    "is_uuid_like",
    "get_registry",
    "reset_registry",
]