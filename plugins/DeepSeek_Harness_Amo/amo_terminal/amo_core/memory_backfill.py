# -*- coding: utf-8 -*-
"""记忆回填：把历史聊天记录分块喂进记忆库，带来源标记、进度与幂等状态。

抄功能逻辑（非整插件），来源：astrbot_plugin_lmem_backfill/main.py——
- `_SEGMENT_TEXT`/`_segment_text`：消息段摊平成文本（图片/语音/回复段各有占位）；
- `_parse_since`：YYYY-MM-DD 等格式解析起始时间；
- `_merge`：本地库＋平台 API 双来源按 (时间, 发送人, 文本) 去重合并；
- 分块写入：CHUNK_SIZE=20 一块，每块独立 try/except，失败不中断整批；
- 来源标记：metadata 打 memory_origin=history_backfill + since/source/scope，
  事后能区分「回填的」和「当场聊的」；
- 幂等状态：state.json 记 done 集合，回填过的范围不重复跑（progress 可查）。

适配我们的架构：不碰 AstrBot/平台 API——消息从哪来由调用方取好传进来；
写入用注入的 async writer 回调；状态用注入的 kv_get/kv_set 回调（对接
AmoDB.kv_get/kv_set，即「插件 kv」）。纯标准库，可独立单测。
"""
from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional, Sequence

# 东八区：回填的「起始时间」按用户口径的本地时间算。
CST = timezone(timedelta(hours=8))

# 每块消息数（lmem_backfill 的 CHUNK_SIZE）。
DEFAULT_CHUNK_SIZE = 20

# 单次回填上限（lmem_backfill 命令的 count 上限）。
MAX_BACKFILL_COUNT = 5000

# kv 里存回填状态的键。
BACKFILL_STATE_KEY = "mem_backfill_state"

# 消息段 → 文本（lmem_backfill._SEGMENT_TEXT 原样移植）。
_SEGMENT_TEXT: Dict[str, Callable[[Dict[str, Any]], str]] = {
    "text": lambda d: str(d.get("text") or ""),
    "at": lambda d: "@%s" % (d.get("name") or d.get("qq") or ""),
    "image": lambda d: str(d.get("summary") or "[图片]"),
    "mface": lambda d: str(d.get("summary") or "[表情]"),
    "face": lambda d: "[表情]",
    "record": lambda d: "[语音]",
    "video": lambda d: "[视频]",
    "file": lambda d: "[文件]",
    "reply": lambda d: "",
}


def segment_text(message: Any) -> str:
    """消息段列表摊平成一行文本；纯字符串原样返回；认不出的段跳过。"""
    if isinstance(message, str):
        return message.strip()
    if not isinstance(message, (list, tuple)):
        return ""
    parts: List[str] = []
    for seg in message:
        if not isinstance(seg, dict):
            continue
        fn = _SEGMENT_TEXT.get(str(seg.get("type") or ""))
        if fn is None:
            continue
        data = seg.get("data") if isinstance(seg.get("data"), dict) else {}
        try:
            text = fn(data)
        except Exception:  # noqa: BLE001  单段坏数据不拖垮整条
            text = ""
        if text:
            parts.append(text)
    return " ".join(parts).strip()


def parse_since(raw: str) -> float:
    """起始时间解析（lmem_backfill._parse_since）：认不出抛 ValueError。"""
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(str(raw).strip(), fmt).replace(tzinfo=CST).timestamp()
        except ValueError:
            continue
    raise ValueError("时间格式无法识别：%s，请用 YYYY-MM-DD" % raw)


def merge_sources(*sources: Iterable[Dict[str, Any]], time_bucket: int = 60) -> List[Dict[str, Any]]:
    """多来源合并去重（lmem_backfill._merge 的移植，键逻辑在 memory_dedupe）。

    每个来源是消息 dict 列表（time/sender/text 或 message 段）；同键只留一条，
    按时间升序。调用方也可以直接用 memory_dedupe.dedupe_messages。
    """
    from .memory_dedupe import dedupe_messages  # 延迟导入，保持本模块可独立测

    normalized: List[Dict[str, Any]] = []
    for source in sources:
        for msg in source or []:
            if not isinstance(msg, dict):
                continue
            row = dict(msg)
            if "text" not in row and "content" not in row:
                row["text"] = segment_text(msg.get("message"))
            if not row.get("sender") and row.get("sender_id"):
                row["sender"] = str(row.get("sender_id"))
            normalized.append(row)
    return dedupe_messages(normalized, time_bucket=time_bucket)


def chunk_messages(messages: Sequence[Any], chunk_size: int = DEFAULT_CHUNK_SIZE) -> List[List[Any]]:
    """按 chunk_size 切块（lmem_backfill 的分块写入）。"""
    size = max(1, int(chunk_size or DEFAULT_CHUNK_SIZE))
    items = list(messages or [])
    return [items[i:i + size] for i in range(0, len(items), size)]


class BackfillState:
    """回填状态（lmem_backfill 的 state.json 换成插件 kv）。

    kv_get/kv_set 是注入的回调（对接 AmoDB.kv_get/kv_set）；没有 kv 时退化为
    内存态（单测/降级可用）。done 集合记「回填过的范围」，幂等跳过。
    """

    def __init__(self, kv_get: Optional[Callable[[str, Any], Any]] = None,
                 kv_set: Optional[Callable[[str, Any], None]] = None,
                 key: str = BACKFILL_STATE_KEY):
        self._kv_get = kv_get
        self._kv_set = kv_set
        self._key = key
        self._memory_state: Dict[str, Any] = {}

    def _read(self) -> Dict[str, Any]:
        if self._kv_get is not None:
            try:
                got = self._kv_get(self._key, {})
            except Exception:  # noqa: BLE001  kv 坏了当没有，不阻断回填
                got = {}
            if isinstance(got, dict):
                return got
            return {}
        return self._memory_state

    def _write(self, state: Dict[str, Any]) -> None:
        if self._kv_set is not None:
            try:
                self._kv_set(self._key, state)
            except Exception:  # noqa: BLE001  状态存不上不算回填失败
                pass
            return
        self._memory_state = state

    def is_done(self, scope_id: str) -> bool:
        done = self._read().get("done")
        return isinstance(done, dict) and str(scope_id) in done

    def mark_done(self, scope_id: str, report: Dict[str, Any]) -> None:
        state = self._read()
        done = state.get("done")
        if not isinstance(done, dict):
            done = {}
        done[str(scope_id)] = {
            "at": time.time(),
            "messages": int(report.get("total") or 0),
            "ok": int(report.get("ok") or 0),
            "failed": int(report.get("failed") or 0),
            "since": str(report.get("since_text") or ""),
        }
        state["done"] = done
        self._write(state)

    def set_progress(self, scope_id: str, text: str) -> None:
        state = self._read()
        progress = state.get("progress")
        if not isinstance(progress, dict):
            progress = {}
        progress[str(scope_id)] = str(text or "")
        state["progress"] = progress
        self._write(state)

    def get_progress(self, scope_id: str = "") -> str:
        progress = self._read().get("progress")
        if not isinstance(progress, dict):
            return ""
        if scope_id:
            return str(progress.get(str(scope_id)) or "")
        # 不指定范围时返回最近一条非空进度。
        for value in reversed(list(progress.values())):
            if value:
                return str(value)
        return ""

    def snapshot(self) -> Dict[str, Any]:
        return dict(self._read())


async def run_backfill(
    messages: Sequence[Dict[str, Any]],
    writer: Callable[[List[Dict[str, Any]], Dict[str, Any]], Awaitable[Any]],
    *,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    origin: str = "history_backfill",
    since_text: str = "",
    source: str = "command",
    scope_id: str = "",
    state: Optional[BackfillState] = None,
    progress: Optional[Callable[[str], Any]] = None,
    pause_seconds: float = 0.0,
) -> Dict[str, Any]:
    """分块回填主流程（lmem_backfill._run_job 的存储无关版）。

    - messages：已摊平的消息 dict 列表（time/sender/text）；
    - writer：async 回调 `await writer(chunk, metadata)`，返回真值算成功；
      metadata 带 memory_origin/backfill_since/backfill_scope/backfill_source，
      回填记忆与当场聊的记忆事后可区分；
    - 每块独立 try/except：一块失败不中断整批（lmem_backfill 的容错口径）；
    - state 给了就记进度、完成后标 done（幂等：调用方先查 is_done 跳过）；
    - 返回报告 {total, chunks, ok, failed, first_ts, last_ts, since_text}。
    """
    items = [m for m in (messages or []) if isinstance(m, dict)]
    total = len(items)
    report: Dict[str, Any] = {
        "total": total, "chunks": 0, "ok": 0, "failed": 0,
        "first_ts": None, "last_ts": None, "since_text": str(since_text or ""),
    }
    if total == 0:
        if state is not None and scope_id:
            state.mark_done(scope_id, report)
        return report

    timestamps = []
    for msg in items:
        try:
            ts = float(msg.get("time") or 0)
            if ts > 0:
                timestamps.append(ts)
        except (TypeError, ValueError):
            continue
    if timestamps:
        report["first_ts"] = min(timestamps)
        report["last_ts"] = max(timestamps)

    chunks = chunk_messages(items, chunk_size=chunk_size)
    report["chunks"] = len(chunks)
    if progress is not None:
        try:
            progress("开始回填：共 %d 条，分 %d 块。" % (total, len(chunks)))
        except Exception:  # noqa: BLE001  进度通知失败不阻断
            pass

    for idx, chunk in enumerate(chunks, start=1):
        metadata = {
            "memory_origin": origin,
            "backfill_since": str(since_text or ""),
            "backfill_source": str(source or ""),
        }
        if scope_id:
            metadata["backfill_scope"] = str(scope_id)
        try:
            result = await writer(chunk, metadata)
            ok = bool(result) or (isinstance(result, dict) and bool(result.get("ok")))
        except Exception as exc:  # noqa: BLE001  单块失败只计数
            ok = False
            report.setdefault("errors", []).append("chunk%d: %s" % (idx, exc))
        if ok:
            report["ok"] += 1
        else:
            report["failed"] += 1
        if state is not None and scope_id:
            state.set_progress(scope_id, "写入 %d/%d 块（失败 %d）" % (idx, len(chunks), report["failed"]))
        if pause_seconds > 0 and idx < len(chunks):
            await asyncio.sleep(pause_seconds)

    if state is not None and scope_id:
        state.mark_done(scope_id, report)
        state.set_progress(scope_id, "完成：成功 %d 块，失败 %d 块" % (report["ok"], report["failed"]))
    return report


__all__ = [
    "CST",
    "DEFAULT_CHUNK_SIZE",
    "MAX_BACKFILL_COUNT",
    "BACKFILL_STATE_KEY",
    "segment_text",
    "parse_since",
    "merge_sources",
    "chunk_messages",
    "BackfillState",
    "run_backfill",
]