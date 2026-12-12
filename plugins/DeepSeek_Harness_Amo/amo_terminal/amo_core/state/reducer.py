# -*- coding: utf-8 -*-
"""状态归约器（Reducer）2026-12-04。

    event → 改 AmoState → 派生新事件

所有领域计算器都在这里接线；判断（要不要说话）不在这里。
"""

from __future__ import annotations

import time

from . import event as E
from . import transition
from .domains import activity as activity_domain
from .domains import behavior as behavior_domain
from .domains import conversation as conversation_domain
from .domains import emotion as emotion_domain
from .domains import relation as relation_domain
from .domains import social as social_domain
from .domains import world as world_domain

_STATUS_EVENT = {
    transition.INCOMING: E.CONVERSATION_STARTED,
    transition.ACTIVE: E.CONVERSATION_ACTIVE,
    transition.FLOWING: E.CONVERSATION_FLOWING,
    transition.CLOSING: E.CONVERSATION_CLOSING,
    transition.ENDED: E.CONVERSATION_ENDED,
}


def _at(event) -> float:
    try:
        return float(event.at or time.time())
    except (TypeError, ValueError):
        return time.time()


def reduce(state, event, *, clock=None) -> list[E.Event]:
    """把一条事件写进状态树，返回它派生出来的事件。"""
    kind = str(getattr(event, "kind", "") or "")
    now = _at(event)
    out: list[E.Event] = []

    if kind == E.USER_MESSAGE:
        umo = str(event.get("umo") or "")
        conv = state.conversation
        result = conversation_domain.note_user(
            conv, umo, now=now,
            uid=str(event.get("uid") or ""),
            text=str(event.get("text") or ""),
            addressed=bool(event.get("addressed")),
            group=bool(event.get("group")),
        )
        social_domain.note_contact(state.social, now=now, umo=umo)
        if result.get("changed"):
            mapped = _STATUS_EVENT.get(result.get("status") or "")
            if mapped:
                out.append(E.Event(mapped, at=now, source="conversation",
                                   payload={"umo": umo, "status": result.get("status"),
                                            "prev": result.get("prev")}))
        if result.get("started"):
            out.append(E.Event(E.CONVERSATION_STARTED, at=now, source="conversation",
                               payload={"umo": umo}))
        snap = event.get("snap")
        if isinstance(snap, dict) and snap:
            world_domain.sync(state.world, snap, now)
            activity_domain.sync(state.activity, snap, now, result.get("status") or "")
            profile = event.get("profile")
            if isinstance(profile, dict) and profile:
                relation_domain.sync(state.relation, profile, now=now)

    elif kind == E.BOT_MESSAGE:
        umo = str(event.get("umo") or "")
        result = conversation_domain.note_bot(state.conversation, umo, now=now,
                                              text=str(event.get("text") or ""))
        social_domain.note_contact(state.social, now=now, umo=umo)
        if result.get("changed") and result.get("status") == transition.ACTIVE:
            out.append(E.Event(E.CONVERSATION_ACTIVE, at=now, source="conversation",
                               payload={"umo": umo, "status": transition.ACTIVE}))

    elif kind in (E.SCENE_CHANGED, E.SCHEDULE_CHANGED, E.ACTIVITY_CHANGED):
        snap = event.get("snap")
        if isinstance(snap, dict) and snap:
            world_domain.sync(state.world, snap, now)
            status = conversation_domain.busy(state.conversation, now, window=600).get("status") or ""
            activity_domain.sync(state.activity, snap, now, status, asleep=event.get("asleep"))

    elif kind == E.EMOTION_CHANGED:
        emotion_domain.sync(state.emotion, event.get("inner") or {},
                            mood=str(event.get("mood") or ""), now=now)

    elif kind == E.RELATION_CHANGED:
        relation_domain.sync(state.relation, event.get("profile") or {}, now=now)

    elif kind == E.SLEEP_CHANGED:
        state.behavior["asleep"] = bool(event.get("asleep"))
        state.behavior["asleep_at"] = now
        umo = str(event.get("umo") or "")
        if event.get("asleep") and umo:
            conversation_domain.note_bot(state.conversation, umo, now=now)

    elif kind == E.ACTION_STARTED:
        behavior_domain.enter(state.behavior, str(event.get("action") or ""),
                              now=now, payload=event.get("payload") or {})
        social_domain.note_contact(state.social, now=now, umo=str(event.get("umo") or ""))

    elif kind in (E.ACTION_COMPLETED, E.ACTION_FAILED, E.ACTION_CANCELLED):
        behavior_domain.finish(state.behavior, str(event.get("action") or ""),
                               now=now, ok=(kind == E.ACTION_COMPLETED))
        umo = str(event.get("umo") or "")
        if kind == E.ACTION_COMPLETED and event.get("spoke") and umo:
            conversation_domain.note_bot(state.conversation, umo, now=now)

    elif kind == E.PROACTIVE_REQUESTED:
        social_domain.note_pending(state.social, str(event.get("uid") or ""),
                                   kind=str(event.get("what") or ""), now=now)

    elif kind == E.OPPORTUNITY_DECIDED:
        behavior_domain.set_opportunities(state.behavior, event.get("items") or [], now=now)

    state.touch(now)
    return out


__all__ = ["reduce"]
