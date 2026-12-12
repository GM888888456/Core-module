# -*- coding: utf-8 -*-
"""AmoState 的持久化 2026-12-04。

只落一个 kv（``amo_state_v1``），节流写：状态每秒都在变，但没必要每条消息
都落盘。重启后恢复「上次的现在」，对话房间靠时间戳自己过期。
"""

from __future__ import annotations

import copy
import hashlib
import json
import time

from .model import AmoState

KEY = "amo_state_v1"


def _digest(data) -> str:
    """状态内容指纹（不含 updated_at）。

    心跳每 30 秒 sync 一次世界状态，但大部分时候内容一个字都没变；
    没变就不该重写同一个 kv —— 不然一天白写几千次。
    """
    try:
        payload = dict(data or {})
        payload.pop("updated_at", None)
        raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()
    except Exception:
        return ""


class StateStore:
    def __init__(self, kv_get, kv_set, *, clock=None, key: str = KEY,
                 interval: float = 20.0, logger=None):
        self._get = kv_get
        self._set = kv_set
        self._clock = clock or time.time
        self.key = key
        self.interval = max(0.0, float(interval or 0.0))
        self.logger = logger
        self._last_save = 0.0
        self._last_digest = ""
        self._dirty = False

    def load(self) -> AmoState:
        raw = None
        try:
            raw = self._get(self.key, None)
        except Exception as exc:
            if self.logger:
                self.logger.debug("[state] 读取失败，按空状态启动: %s" % exc)
        if isinstance(raw, dict):
            return AmoState(raw)
        return AmoState(now=self._clock())

    def mark_dirty(self) -> None:
        self._dirty = True

    def save(self, state: AmoState, *, force: bool = False) -> bool:
        now = float(self._clock())
        if not force and not self._dirty and now - self._last_save < self.interval:
            return False
        if not force and self._last_save and now - self._last_save < self.interval:
            return False
        try:
            state.touch(now)
            digest = _digest(state.data)
            if not force and digest and digest == self._last_digest:
                self._last_save = now
                self._dirty = False
                return False
            self._set(self.key, copy.deepcopy(state.data))
        except Exception as exc:
            if self.logger:
                self.logger.debug("[state] 落盘失败: %s" % exc)
            return False
        self._last_save = now
        self._last_digest = digest
        self._dirty = False
        return True


__all__ = ["StateStore", "KEY"]
