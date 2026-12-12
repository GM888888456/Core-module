# -*- coding: utf-8 -*-
"""
context_state
~~~~~~~~~~~~~
提供统一的全局状态管理器单例，维护各 user_id 的短期工作记忆与时间线。
保持现有模块接口全面向下兼容。
"""

from typing import Dict, Optional, Any
from .state import CurrentState, get_now
from .extractor import StateExtractor
from .resolver import StateResolver
from .renderer import ContextRenderer
from .temporal import TemporalContext
from .checker import SemanticConflictChecker


class ContextStateManager:
    _instance: Optional['ContextStateManager'] = None

    def __init__(self):
        self._states: Dict[str, CurrentState] = {}

    @classmethod
    def get_instance(cls) -> 'ContextStateManager':
        if cls._instance is None:
            cls._instance = ContextStateManager()
        return cls._instance

    def get_or_create(self, user_id: str) -> CurrentState:
        if user_id not in self._states:
            self._states[user_id] = CurrentState(user_id=user_id)
        return self._states[user_id]

    def process_user_message(self, user_id: str, text: str,
                             group_event_info: Optional[Dict[str, Any]] = None) -> CurrentState:
        state = self.get_or_create(user_id)
        now = get_now()

        # 1. 如果是群聊，记录群聊拓扑结构
        if group_event_info:
            StateResolver.apply_group_topology(
                state=state,
                speaker=group_event_info.get("speaker", ""),
                speaker_id=group_event_info.get("speaker_id", ""),
                target_user=group_event_info.get("target_user", ""),
                target_user_id=group_event_info.get("target_user_id", ""),
                has_reply=bool(group_event_info.get("has_reply")),
                reply_snippet=group_event_info.get("reply_snippet", ""),
                is_to_amo=bool(group_event_info.get("is_to_amo"))
            )

        # 2. 意图与事件提取
        events = StateExtractor.extract_from_message(text, now, sender_role="user")
        if events:
            StateResolver.apply_events(state, events, now)
        else:
            state.tick_decay(now)
            state.conversation.last_user_message_at = now
        return state

    def render_context(self, user_id: str, complexity_level: str = "normal") -> str:
        state = self.get_or_create(user_id)
        return ContextRenderer.render(state, complexity_level=complexity_level)

    def check_semantic_conflict(self, user_id: str, reply_text: str):
        state = self.get_or_create(user_id)
        return SemanticConflictChecker.check_reply(reply_text, state)


# 快捷工具函数（保持 main.py 现有调用兼容）
def on_user_input(user_id: str, text: str, group_event_info: Optional[Dict[str, Any]] = None) -> str:
    """收到用户消息时调用，返回渲染好的上下文块注入给 Prompt"""
    mgr = ContextStateManager.get_instance()
    mgr.process_user_message(user_id, text, group_event_info=group_event_info)
    return mgr.render_context(user_id)
