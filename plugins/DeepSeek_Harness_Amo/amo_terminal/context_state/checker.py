# -*- coding: utf-8 -*-
"""
context_state.checker
~~~~~~~~~~~~~~~~~~~~~
回复前语义一致性与认知矛盾轻量检测器。
严格遵守约束 5：
第一阶段语义校验只记录冲突日志，不自动修改人格回复，不破坏角色台词。
"""

import re
import logging
from typing import Optional, Tuple
from .state import CurrentState

logger = logging.getLogger("astrbot")


class SemanticConflictChecker:
    @classmethod
    def check_reply(cls, reply_text: str, state: CurrentState) -> Tuple[bool, str]:
        """检测回复是否存在严重的认知/事实冲突。
        
        返回: (has_conflict, conflict_reason)
        """
        if not reply_text:
            return False, ""

        t = reply_text.strip()

        # 1. 冲突检查：Bot 已经承诺请客/买单，输出却反向要求用户付款
        if state.has_bot_commitment("treat_meal"):
            if re.search(r'(你请我|你买单|你来付|给我转账|扫码付|你掏钱|请我吃大餐)', t):
                reason = "Bot已明确承诺请客，但回复中出现反向要求用户买单的冲突言论"
                logger.warning(f"[amo_semantic_conflict] {reason}: {t[:60]}")
                return True, reason

        # 2. 冲突检查：用户处于工作忙碌中，输出出现质问为什么不理人
        if state.user.activity == "working":
            if re.search(r'(为什么不理我|怎么不回我|人呢|干嘛不说话|冷落我|跑哪去了)', t):
                reason = "用户处于明确工作报备忙碌中，但回复中出现无理质问未回消息"
                logger.warning(f"[amo_semantic_conflict] {reason}: {t[:60]}")
                return True, reason

        return False, ""
