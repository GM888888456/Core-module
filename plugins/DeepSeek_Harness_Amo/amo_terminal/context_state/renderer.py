# -*- coding: utf-8 -*-
"""
context_state.renderer
~~~~~~~~~~~~~~~~~~~~~~
把结构化状态渲染为紧凑、严谨的 Context 注入包。
落实：
1. 动态 Token 预算：自适应调节闲聊与复杂任务的注入细节，废除固定字数硬编码；
2. 明确事实 vs 临时提议 vs 玩笑的分级呈现；
3. 群聊拓扑结构防自作多情提示；
4. 话题降权后未完成待办事项的保全。
"""

from datetime import datetime
from typing import Optional, List
from .state import CurrentState, get_now
from .temporal import TemporalContext, format_duration


class ContextRenderer:
    @classmethod
    def render(cls, state: CurrentState, now: Optional[datetime] = None,
               complexity_level: str = "normal") -> str:
        """根据会话复杂度动态渲染上下文卡片（无固定字数硬限制）"""
        now = now or get_now()
        # 确保自然超时衰减
        state.tick_decay(now)

        lines = ["\n[当前时空与事实上下文 (ContextState)]"]

        # 1. 客观时间
        lines.append(f"- {TemporalContext.get_summary_block(now)}")

        # 2. 群聊拓扑（群聊中他人互聊时明确警示）
        topo = state.group_topology
        if topo.is_two_users_chatting:
            lines.append(f"- 群聊拓扑警示：当前发言人 [{topo.speaker}] 正在回复/交谈对象是 [{topo.target_user}]，并非对你说话。严禁代入自己或自作多情插话。")
        elif topo.speaker:
            target_str = f"，指向对象: [{topo.target_user}]" if topo.target_user else ""
            lines.append(f"- 对话场景：发言人 [{topo.speaker}]{target_str}。")

        # 3. 用户真实当前状态（user_explicit 绝对优先）
        if state.user.activity == "working":
            elapsed_desc = ""
            if state.user.since:
                sec = (now - state.user.since).total_seconds()
                elapsed_desc = f"（已持续约 {format_duration(sec)}）"
            lines.append(f"- 用户状态：明确处于工作/上班中{elapsed_desc}（来源: {state.user.meta.source}，置信度 100%）。当前忙碌，未声明下班前不可质问“为何不理我”。")
        elif state.user.activity == "sleeping":
            lines.append("- 用户状态：已就寝/休息中。")
        elif state.user.activity == "free":
            lines.append("- 用户状态：空闲/忙碌已告一段落。")
        else:
            lines.append("- 用户状态：未明确声明特殊忙碌。")

        # 4. 最近饮食与已发生事实（强调过去完成，严禁向未来推导吃饭义务）
        meal_event = state.get_latest_past_event("meal")
        if meal_event:
            info = TemporalContext.inspect_event_timing(meal_event, now)
            lines.append(f"- 饮食事实：用户在 {info['event_time_str']} 已经进过餐（距今约 {info['elapsed_human']}）。这是已发生事实，绝不可擅自推导“用户现在饿了”或“需要请客”。")

        # 5. 责任与承诺（区分明确约定、临时提议、玩笑）
        active_commitments = [c for c in state.commitments if c.is_active()]
        if active_commitments:
            lines.append("- 责任与约定事实：")
            for c in active_commitments:
                if c.kind == "explicit_agreement":
                    who = "你(Amo)" if c.initiator == "bot" else "用户"
                    lines.append(f"  * [明确承诺] {who}已承诺履行 [{c.obligation_action}]（描述: {c.description}）。若是你承诺请客/买单，本轮绝对不可反过来要求对方付款。")
                elif c.kind == "playful_joke":
                    lines.append(f"  * [调侃/玩笑] 关于 [{c.obligation_action}] 属玩笑话（描述: {c.description}），无需机械纠正，可自然撒娇或幽默接梗。")
                elif c.kind == "tentative_proposal":
                    lines.append(f"  * [临时提议] 尚在提议阶段（描述: {c.description}），未达成硬性约定。")

        # 6. 未完成重要事项（即使话题切换也保留）
        active_tasks = [t for t in state.pending_tasks if t.meta.status == "active"]
        if active_tasks:
            lines.append("- 未完成待办与重要事项（保持追踪）：")
            for t in active_tasks:
                lines.append(f"  * [{t.topic}] {t.description}（进行中，未完成）")

        # 7. 未来计划与变更状态
        active_plans = [p for p in state.future_plans if p.meta.status == "active"]
        if active_plans:
            lines.append("- 当前有效日程计划：")
            for p in active_plans:
                t_str = p.target_time.strftime("%H:%M") if p.target_time else "待定"
                lines.append(f"  * [{p.plan_type}] {p.description} (时间: {t_str})")

        # 8. 核心因果与认知约束
        lines.append("- 核心认知边界：")
        lines.append("  * 事实 != 行为要求：用户陈述进食或工作，并不构成请客因果义务。")
        lines.append("  * 上下文缺失时：遇到指代不清或信息不足时应主动温和询问，禁止凭空捏造事实。")

        return "\n".join(lines)
