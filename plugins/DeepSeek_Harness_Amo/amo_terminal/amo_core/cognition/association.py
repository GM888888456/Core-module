# -*- coding: utf-8 -*-
"""Mind Engine · 联想（2026-12-07，蓝图 B1「03 认知与智能」十二子能力）。

联想 = 共现图 + 相似度兜底，全部确定性、不调模型：

- ``observe(items)``  一组同时出现的元素（话题/人物/事件）两两连边，
  共现越多次边越强（Hebbian 口径：一起出现过的更容易被一起想起）；
- ``link(a, b)``      显式连边/ strengthening；
- ``associates(item)`` 给定一项，按边强召回联想对象（top_k 封顶）；
  图里没有的项退到字符二元组相似度（「形近」也算联想线索）；
- ``decay()``         边强随时间衰减（想不起来的联想会淡）。

硬规矩：联想只是**线索**，不是证据——召回结果永远带 strength，
上层（元认知）不得把联想当事实来源。
"""

from __future__ import annotations

import re
import time

MAX_NODES = 300
HALF_LIFE = 3600.0        # 边强半衰期（秒）：1 小时淡一半
FLOOR = 0.02


def _key(x) -> str:
    return re.sub(r"\s+", "", str(x or "")).lower()[:40]


def _bigrams(text: str):
    t = re.sub(r"\s+", "", str(text or ""))
    return {t[i:i + 2] for i in range(len(t) - 1)} if len(t) > 1 else ({t} if t else set())


class AssociationGraph:
    """共现联想图：observe/link/associates/decay。"""

    def __init__(self, *, clock=None, half_life=HALF_LIFE):
        self.clock = clock or time.time
        self.half_life = max(1.0, float(half_life))
        self._edges = {}    # a → {b: {"w": float, "at": float}}（无序对双向存）
        self._seen = set()

    def observe(self, items) -> list:
        """一组同时出现的元素 → 两两连边；返回新增/加强的边列表。"""
        keys = [k for k in (_key(x) for x in (items or ())) if k]
        touched = []
        for i in range(len(keys)):
            for j in range(i + 1, len(keys)):
                touched.append(self._strengthen(keys[i], keys[j]))
        self._trim()
        return touched

    def link(self, a, b, *, weight=1.0) -> dict:
        return self._strengthen(_key(a), _key(b), weight=weight)

    def _strengthen(self, a, b, *, weight=1.0) -> dict:
        now = float(self.clock())
        edge = {"a": a, "b": b, "added": False}
        for x, y in ((a, b), (b, a)):
            bucket = self._edges.setdefault(x, {})
            cur = bucket.get(y)
            if cur is None:
                bucket[y] = {"w": max(0.05, float(weight)), "at": now}
                edge["added"] = True
            else:
                cur["w"] = round(min(3.0, cur["w"] + float(weight)), 4)
                cur["at"] = now
        self._seen.add((a, b))
        return edge

    def associates(self, item, *, top_k=5) -> list:
        """联想召回：[(item, strength)]，strength∈(0,1]，只是线索。"""
        k = _key(item)
        self.decay()
        out = []
        for other, cell in (self._edges.get(k) or {}).items():
            w = float(cell.get("w") or 0.0)
            if w > FLOOR:
                out.append((other, round(min(1.0, w / 3.0), 3)))
        if not out:
            # 图里没有 → 二元组相似度兜底（形近联想）
            qb = _bigrams(k)
            for node in self._edges:
                if node == k:
                    continue
                ov = len(qb & _bigrams(node))
                if ov:
                    out.append((node, round(min(1.0, ov / max(1, len(qb))) * 0.3, 3)))
        out.sort(key=lambda t: (-t[1], t[0]))
        return out[:max(1, int(top_k))]

    def strength(self, a, b) -> float:
        ka, kb = _key(a), _key(b)
        cell = (self._edges.get(ka) or {}).get(kb)
        return float(cell.get("w") or 0.0) if cell else 0.0

    def decay(self, now=None) -> None:
        now = float(now) if now else float(self.clock())
        for bucket in self._edges.values():
            for cell in bucket.values():
                age = max(0.0, now - float(cell.get("at") or now))
                cell["w"] = round(float(cell["w"]) * (0.5 ** (age / self.half_life)), 4)

    def _trim(self) -> None:
        if len(self._edges) <= MAX_NODES:
            return
        # 超容量：删总边强最低的节点（确定性：平手按字母序）
        def total(node):
            return sum(float(c.get("w") or 0) for c in self._edges[node].values())
        for node in sorted(self._edges, key=lambda n: (total(n), n))[:len(self._edges) - MAX_NODES]:
            bucket = self._edges.pop(node, {})
            for other in bucket:
                (self._edges.get(other) or {}).pop(node, None)

    def stats(self) -> dict:
        return {"nodes": len(self._edges),
                "edges": sum(len(v) for v in self._edges.values())}


__all__ = ["AssociationGraph", "HALF_LIFE", "FLOOR", "MAX_NODES"]