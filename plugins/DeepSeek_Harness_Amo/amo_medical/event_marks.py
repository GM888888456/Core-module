# -*- coding: utf-8 -*-
"""医疗事件「只发一次、发成功才算发过」（M001，2026-12-02）。

以前是 emitter 出错被 except 吞掉，然后照样把「今天已经发过」写进 state，
这一天里心流再也收不到这条事件。这里把判定收成一个纯函数，方便单测。
"""

from __future__ import annotations


def mark_once(marks: dict, slot: str, day: str, emit, log=None) -> bool:
    """今天没发过就发一次；发出去了才记账。

    return True 表示这次真的发出去了（调用方需要落盘）。
    """
    if not isinstance(marks, dict):
        return False
    if str(marks.get(slot) or "") == str(day or ""):
        return False
    try:
        emit()
    except Exception as exc:
        if log is not None:
            try:
                log.debug("[amo_med] 事件 %s 没发出去，下一次再试: %s" % (slot, exc))
            except Exception:
                pass
        return False
    marks[slot] = str(day or "")
    return True


__all__ = ["mark_once"]
