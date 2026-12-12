# -*- coding: utf-8 -*-
"""状态的一句话摘要（日志 / 裁决理由用），不直接进提示词。"""

from __future__ import annotations

from . import snapshot as snapshot_mod
from . import transition


def brief(state, umo="", *, now=None) -> str:
    snap = snapshot_mod.snapshot(state, umo=umo, now=now)
    conv = snap.get("conversation") or {}
    world = snap.get("world") or {}
    bits = []
    status = conv.get("status") or transition.IDLE
    if status not in (transition.IDLE, transition.ENDED):
        bits.append(transition.label(status))
        if conv.get("age", -1) >= 0:
            bits.append("%ds 前" % int(conv.get("age")))
    place = str(world.get("place") or "").strip()
    if place:
        bits.append("在" + place)
    scene = str(world.get("scene") or "").strip()
    if scene:
        bits.append(scene)
    return " · ".join(bits) if bits else "没在聊"


__all__ = ["brief"]
