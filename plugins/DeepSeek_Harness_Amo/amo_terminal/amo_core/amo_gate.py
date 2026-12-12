# -*- coding: utf-8 -*-
"""回复闸门：多路判定之后决定「这条回不回、什么时候回」。

用户口径（2026-11-23）：
- 同时对 A、B 两条消息判定，按判定结果先后回话；
- 异群：后到那个群的回复加延迟，别两个群同时刷；
- 同群：只回最新一条，旧的作废；
- 点名：判定通过就回，不管是不是最新，也不排长队。

2026-12-02 加固（P006 / P010 / P011）：
- decide() 决定要发时就**先把发送槽往后推**，A/B 同时醒也只会一个接一个发；
- 等完槽位必须 confirm() 再确认一次 token：等待期间来了新消息，旧消息作废，
  而且不会用 mark_sent 覆盖掉新的那条；
- _latest 有 TTL 清理，长跑不会无限涨；
- _last_sent 全仓无读取方，已删除。

注意：本模块名故意不叫 reply_gate —— amo_core/reply_gate.py 是既有的
ReplyGate 评分类，main.py/shared.py 都在 import *，别混用。
"""

from __future__ import annotations

import time
from typing import Dict, Tuple

CROSS_GROUP_DELAY = 3.0
SAME_GROUP_DELAY = 0.0
MENTION_MAX_WAIT = 1.0
#: 一条「最新消息」登记最多留这么久（秒）；过期就当没有
LATEST_TTL = 600.0

_latest: Dict[str, Tuple[str, float]] = {}
_last_any = 0.0
_last_umo = ""


def _stamp(now):
    return float(now if now is not None else time.time())


def note_message(umo: str, token: str, now=None) -> None:
    if not umo or not token:
        return
    stamp = _stamp(now)
    _latest[str(umo)] = (str(token), stamp)
    # 顺手清过期登记：群里几百个会话跑几天也不会把内存撑起来
    dead = [key for key, item in _latest.items()
            if stamp - float(item[1] or 0) > LATEST_TTL]
    for key in dead:
        _latest.pop(key, None)


def is_latest(umo: str, token: str, now=None) -> bool:
    cur = _latest.get(str(umo))
    if not cur:
        return False
    if _stamp(now) - float(cur[1] or 0) > LATEST_TTL:
        return False
    return bool(cur[0] == str(token))


def confirm(umo: str, token: str, mention: bool = False, now=None) -> bool:
    """等完槽位后的最终确认。

    点名不看新旧（点名的口径就是「不管是不是最新都回」）；
    没有 token 的老路径保持放行，不改变既有行为；普通消息必须是本会话最新一条。
    """
    if mention:
        return True
    if not token:
        return True
    return is_latest(umo, token, now=now)


def decide(umo: str, token: str, mention: bool = False, now=None) -> Tuple[str, float]:
    """返回 (动作, 待等秒数)。动作是 send 或 drop。

    决定要发时立即把全局发送槽推到「这次发送之后」，所以两个群同时醒来，
    第二个拿到的等待时间也是「第一个发完 + CROSS_GROUP_DELAY」，真正串行。
    """
    global _last_any, _last_umo
    umo = str(umo or "")
    stamp = _stamp(now)
    if not mention and token and not is_latest(umo, token, now=stamp):
        return "drop", 0.0
    slot = stamp
    if _last_any > 0:
        need = CROSS_GROUP_DELAY if (_last_umo and _last_umo != umo) else SAME_GROUP_DELAY
        slot = max(stamp, _last_any + need)
    if mention:
        slot = min(slot, stamp + MENTION_MAX_WAIT)
    slot = max(slot, stamp)
    _last_any = slot
    _last_umo = umo
    return "send", max(0.0, slot - stamp)


def mark_sent(umo: str, now=None) -> None:
    global _last_any, _last_umo
    stamp = _stamp(now)
    # 占槽时可能已经把 _last_any 推到未来；不能倒退回去
    _last_any = max(_last_any, stamp)
    _last_umo = str(umo or "")


def reset() -> None:
    global _last_any, _last_umo
    _latest.clear()
    _last_any = 0.0
    _last_umo = ""
