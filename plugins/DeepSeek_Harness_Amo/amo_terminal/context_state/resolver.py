# -*- coding: utf-8 -*-
"""
context_state.resolver
~~~~~~~~~~~~~~~~~~~~~~
将 extractor 提取出的事件更新并融合到 CurrentState。
落实：
1. 冲突裁决：user_explicit 与 bot_commitment 拥有绝对权威，冲突时覆盖 inferred；
2. 计划变更：旧计划置为 superseded，新计划生效；
3. 完成态：从 pending_tasks 移出并转入已发生事件；
4. 话题平滑降权与连续补充消息合并处理。
"""

from typing import List, Dict, Any, Optional
from datetime import datetime
from .state import CurrentState, get_now


class StateResolver:
    @classmethod
    def apply_events(cls, state: CurrentState, events: List[Dict[str, Any]], now: Optional[datetime] = None) -> None:
        now = now or get_now()
        # 先执行状态自然衰减检查
        state.tick_decay(now)

        for ev in events:
            intent = ev.get("intent")
            ev_time = ev.get("time", now)
            source = ev.get("source", "user_explicit")
            confidence = ev.get("confidence", 1.0)

            # 1. 活动与状态开始
            if intent == "activity_started":
                state.user.activity = ev.get("activity", "busy")
                state.user.availability = ev.get("availability", "busy")
                state.user.activity_desc = ev.get("desc", "")
                state.user.since = ev_time
                state.user.meta.update_confidence(source, confidence)
                state.user.meta.status = "active"
                if "ttl_seconds" in ev:
                    state.user.ttl_seconds = ev["ttl_seconds"]

                state.add_past_event(
                    event_type=ev.get("activity", "activity"),
                    desc=ev.get("desc", "开始活动"),
                    event_time=ev_time,
                    source=source,
                    confidence=confidence
                )

            # 2. 活动结束/下班/空闲
            elif intent == "activity_ended":
                state.user.activity = ev.get("activity", "free")
                state.user.availability = ev.get("availability", "available")
                state.user.activity_desc = ev.get("desc", "")
                state.user.since = ev_time
                state.user.meta.update_confidence(source, confidence)
                state.user.meta.status = "active"

                state.add_past_event(
                    event_type="activity_end",
                    desc=ev.get("desc", "结束活动"),
                    event_time=ev_time,
                    source=source,
                    confidence=confidence
                )

            # 3. 已发生事件记录（如进食）
            elif intent == "event_occurred":
                ev_type = ev.get("type", "general")
                state.add_past_event(
                    event_type=ev_type,
                    desc=ev.get("desc", ""),
                    event_time=ev_time,
                    source=source,
                    confidence=confidence,
                    details=ev.get("details", {})
                )

            # 4. 责任与承诺登记
            elif intent == "commitment_declared":
                state.add_commitment(
                    kind=ev.get("kind", "unknown"),
                    initiator=ev.get("initiator", "user"),
                    obligation_action=ev.get("obligation_action", "general"),
                    desc=ev.get("desc", ""),
                    source=source,
                    confidence=confidence
                )

            # 5. 待办完成标记（从待办移出）
            elif intent == "task_completed":
                state.complete_task(ev.get("desc", ""))

            # 6. 计划变更（旧计划失效）
            elif intent == "plan_modified":
                state.add_or_update_plan(
                    plan_type=ev.get("plan_type", "schedule"),
                    desc=ev.get("desc", ""),
                    target_time=ev.get("target_time"),
                    source=source,
                    confidence=confidence,
                    supersedes_old=ev.get("supersedes_old", True)
                )

        state.conversation.last_user_message_at = now

    @classmethod
    def apply_group_topology(cls, state: CurrentState, speaker: str, speaker_id: str,
                             target_user: str = "", target_user_id: str = "",
                             has_reply: bool = False, reply_snippet: str = "",
                             is_to_amo: bool = False) -> None:
        """记录群聊拓扑结构"""
        topo = state.group_topology
        topo.speaker = speaker
        topo.speaker_id = speaker_id
        topo.target_user = target_user
        topo.target_user_id = target_user_id
        topo.has_reply = has_reply
        topo.reply_snippet = reply_snippet
        topo.is_to_amo = is_to_amo
        # 判定是否属于两个人互聊（且均不是 Amo）
        topo.is_two_users_chatting = bool(target_user and not is_to_amo and speaker != target_user)
