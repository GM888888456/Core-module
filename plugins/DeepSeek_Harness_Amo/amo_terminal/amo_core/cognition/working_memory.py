# -*- coding: utf-8 -*-
"""Mind Engine · 工作记忆（2026-12-07，蓝图 B1「03 认知与智能」十二子能力）。

认知引擎不能只有「输入→输出」：中间得有一块**有限的、会衰减的、
可聚焦的**工作区，否则每条感知都是孤儿。工作记忆层管这块区：

- 容量有限（默认 7 项，对齐短时记忆口径）：装不下的按 salience 淘汰；
- focus 槽保护：被显式聚焦的项不参与淘汰（她在想的事不会被挤掉）；
- 时间衰减：salience 随时间线性衰减，衰减到 0 的旧项先淘汰；
- 检索按「新近度 + 查询重合度」排序，确定性（无随机分量）。

纯标准库、可注入时钟；不联网不调模型。
"""

from __future__ import annotations

import re
import time

CAPACITY = 7
HALF_LIFE = 600.0          # salience 半衰期（秒）：10 分钟衰减一半
SALIENCE_FLOOR = 0.01      # 衰减到此以下的项直接淘汰

_SPLIT_RE = re.compile(r"[，。！？、；：\n｜,!?;:]")


def _bigrams(text: str):
    t = re.sub(r"\s+", "", str(text or ""))
    return {t[i:i + 2] for i in range(len(t) - 1)} if len(t) > 1 else ({t} if t else set())


class WorkingMemory:
    """有限容量工作记忆：remember/recall/focus/decay，全部确定性。"""

    def __init__(self, *, capacity: int = CAPACITY, clock=None, half_life=HALF_LIFE):
        self.capacity = max(1, int(capacity))
        self.clock = clock or time.time
        self.half_life = max(1.0, float(half_life))
        self._items = {}       # id → item dict
        self._order = []       # id 顺序（先进先出基线）
        self._counter = 0

    # --- 写入 ----------------------------------------------------------------

    def remember(self, text, *, kind="episode", salience=0.5, focus=False) -> dict:
        """记一笔进工作记忆；返回 item（id/text/kind/at/salience/focus）。"""
        self._counter += 1
        item = {
            "id": "wm%d" % self._counter,
            "text": str(text or ""),
            "kind": str(kind or "episode"),
            "at": float(self.clock()),
            "salience": max(0.0, min(1.0, float(salience))),
            "focus": bool(focus),
        }
        self._items[item["id"]] = item
        self._order.append(item["id"])
        self._enforce(now=item["at"])
        return item

    def focus(self, item_id) -> bool:
        """把某项设为聚焦（保护项，不参与淘汰）。"""
        item = self._items.get(str(item_id))
        if item is None:
            return False
        item["focus"] = True
        return True

    def clear(self) -> None:
        self._items.clear()
        self._order.clear()

    # --- 读取 ----------------------------------------------------------------

    def active(self) -> list:
        """当前在忆项（新→旧）。"""
        self.decay()
        return [self._items[i] for i in reversed(self._order) if i in self._items]

    def recall(self, query="", *, kind=None, top_k=None) -> list:
        """按查询重合度+新近度检索；query 为空则按新近度。"""
        items = self.active()
        if kind:
            items = [it for it in items if it.get("kind") == str(kind)]
        q = _bigrams(query)
        if q:
            def score(it):
                ov = len(q & _bigrams(it.get("text", ""))) / max(1, len(q))
                return (round(ov, 3), it.get("at", 0.0))
            items.sort(key=score, reverse=True)
        if top_k:
            items = items[:int(top_k)]
        return items

    def get(self, item_id):
        return self._items.get(str(item_id))

    def __len__(self):
        return len(self._items)

    # --- 内部 ----------------------------------------------------------------

    def decay(self, now=None) -> None:
        """按时间衰减 salience；低于 floor 的非聚焦项淘汰。"""
        now = float(now) if now else float(self.clock())
        for item in self._items.values():
            age = max(0.0, now - float(item.get("at") or now))
            item["salience"] = round(item.get("salience", 0.0) * (0.5 ** (age / self.half_life)), 4)
        self._enforce(now=now)

    def _enforce(self, *, now) -> None:
        # 先淘汰衰减到 floor 的非聚焦项
        for iid in list(self._order):
            item = self._items.get(iid)
            if item is None:
                continue
            if not item.get("focus") and item.get("salience", 0.0) <= SALIENCE_FLOOR:
                self._drop(iid)
        # 仍超容量 → 淘汰 salience 最低的非聚焦项（平手淘汰最旧）
        while len(self._items) > self.capacity:
            candidates = [i for i in self._order
                          if i in self._items and not self._items[i].get("focus")]
            if not candidates:
                break  # 全是聚焦项：宁超限也不挤掉她在想的事
            victim = min(candidates, key=lambda i: (self._items[i].get("salience", 0.0),
                                                    self._order.index(i)))
            self._drop(victim)

    def _drop(self, item_id) -> None:
        self._items.pop(item_id, None)
        try:
            self._order.remove(item_id)
        except ValueError:
            pass

    def stats(self) -> dict:
        return {"size": len(self._items), "capacity": self.capacity,
                "focused": sum(1 for i in self._items.values() if i.get("focus"))}


__all__ = ["WorkingMemory", "CAPACITY", "HALF_LIFE", "SALIENCE_FLOOR"]