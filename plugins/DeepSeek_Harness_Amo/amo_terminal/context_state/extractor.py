# -*- coding: utf-8 -*-
"""
context_state.extractor
~~~~~~~~~~~~~~~~~~~~~~~
增强型自然语言事件与意图提取器。
精确提取：
1. 活动与状态报备（上班、下班、开会、睡觉、起床）；
2. 饮食事件（已发生事实，隔离未来义务）；
3. 责任关系与四档承诺判定（明确约定、临时提议、玩笑、未知）；
4. 任务完成态识别（“已经搞定了/做完了”）；
5. 未来计划变更（“改成九点”）；
6. 话题切换特征与代词指代提取。
"""

import re
from datetime import datetime, timedelta
from typing import Optional, Dict, Any, List
from .state import get_now, BEIJING_TZ


CHINESE_NUM_MAP = {
    '零': 0, '一': 1, '二': 2, '两': 2, '三': 3, '四': 4,
    '五': 5, '六': 6, '七': 7, '八': 8, '九': 9, '十': 10,
    '十一': 11, '十二': 12
}


def parse_hour(s: str) -> Optional[int]:
    if not s:
        return None
    s = s.strip()
    if s.isdigit():
        return int(s)
    if s in CHINESE_NUM_MAP:
        return CHINESE_NUM_MAP[s]
    if s.startswith('十') and len(s) == 2 and s[1] in CHINESE_NUM_MAP:
        return 10 + CHINESE_NUM_MAP[s[1]]
    return None


class StateExtractor:
    """基于先验语用学与规则的高保真提取器"""

    @classmethod
    def extract_from_message(cls, text: str, now: Optional[datetime] = None,
                             sender_role: str = "user") -> List[Dict[str, Any]]:
        now = now or get_now()
        events = []
        cleaned = text.strip()
        if not cleaned:
            return events

        # 1. 用户工作与忙碌报备 (user_explicit, confidence=1.0)
        if re.search(r'(在|去|要|忙着)(上班|开会|工作|加班|搬砖|写代码|改需求|出差)', cleaned) or re.search(r'^(上班|开会|加班|搬砖)中?', cleaned):
            events.append({
                "intent": "activity_started",
                "activity": "working",
                "availability": "busy",
                "desc": "正在工作/上班",
                "source": "user_explicit",
                "confidence": 1.0,
                "ttl_seconds": 8 * 3600,
                "time": now
            })

        # 2. 下班/忙完了 (user_explicit, confidence=1.0)
        if re.search(r'(下班了?|忙完了?|开完会了?|下工|收工)', cleaned):
            events.append({
                "intent": "activity_ended",
                "activity": "free",
                "availability": "available",
                "desc": "下班/忙碌结束",
                "source": "user_explicit",
                "confidence": 1.0,
                "time": now
            })

        # 3. 睡眠
        if re.search(r'(睡了|睡觉了|准备睡了|晚安|躺平睡觉)', cleaned):
            events.append({
                "intent": "activity_started",
                "activity": "sleeping",
                "availability": "dnd",
                "desc": "准备睡觉/已就寝",
                "source": "user_explicit",
                "confidence": 1.0,
                "ttl_seconds": 9 * 3600,
                "time": now
            })

        # 4. 起床
        if re.search(r'(醒了|刚起|起床了|早安)', cleaned):
            events.append({
                "intent": "activity_ended",
                "activity": "free",
                "availability": "available",
                "desc": "已起床",
                "source": "user_explicit",
                "confidence": 1.0,
                "time": now
            })

        # 5. 饮食事件：已发生事实（强调过去完成，禁止推导饥饿）
        is_meal_related = any(kw in cleaned for kw in ['吃', '饭', '饿', '餐', '饱'])
        if is_meal_related:
            time_match = re.search(r'([0-9一二两三四五六七八九十]+)点(?:([0-9一二三四五六七八九十]+)分|半)?', cleaned)
            meal_time = now
            if time_match:
                h = parse_hour(time_match.group(1))
                if h is not None:
                    if '晚上' in cleaned or '夜宵' in cleaned:
                        if h < 12:
                            h += 12
                    elif '下午' in cleaned:
                        if h < 12:
                            h += 12
                    
                    m = 30 if '半' in time_match.group(0) else 0
                    if time_match.group(2):
                        parsed_m = parse_hour(time_match.group(2))
                        if parsed_m is not None:
                            m = parsed_m
                    try:
                        meal_time = now.replace(hour=h, minute=m, second=0, microsecond=0)
                        if meal_time > now:
                            meal_time -= timedelta(hours=12)
                    except Exception:
                        meal_time = now

            # 区分：是陈述已发生，还是提议
            if re.search(r'(吃过|吃了|刚吃|已经吃|饱了)', cleaned) or time_match:
                events.append({
                    "intent": "event_occurred",
                    "type": "meal",
                    "desc": f"{meal_time.strftime('%H:%M')} 进食/吃饭",
                    "source": "user_explicit",
                    "confidence": 1.0,
                    "time": meal_time,
                    "details": {"raw_mention": cleaned, "category": "past_fact"}
                })

        # 6. 责任与承诺意图分析 (Commitment 四档判定，结合语气与上下文)
        # 约束 1: 必须结合语气与说话主体，无法确定时归类 unknown
        if any(kw in cleaned for kw in ['请客', '请你吃', '请我吃', '买单', '我买单', '你买单', '包你吃', '我请']):
            # 语气判断：是否为开玩笑
            is_joke = bool(re.search(r'(哈哈|嘻嘻|哼|坏笑|逗你|才不|呐|略略略|[~～]{2,})', cleaned)) or '波士顿龙虾' in cleaned
            # 说话人判定
            initiator = "user" if sender_role == "user" else "bot"

            if is_joke:
                kind = "playful_joke"
            elif re.search(r'(一定|肯定|说好了|我承诺|包在我身上|这顿我出|我来付)', cleaned):
                kind = "explicit_agreement"
            elif re.search(r'(要不|可以吗|行不行|如何|考虑|如果)', cleaned):
                kind = "tentative_proposal"
            elif '请' in cleaned:
                kind = "tentative_proposal"
            else:
                kind = "unknown"

            # 动作与受益人
            if '请我吃' in cleaned or '你买单' in cleaned:
                obligation = "treat_meal"
                target_initiator = "bot" if sender_role == "user" else "user"
            else:
                obligation = "treat_meal"
                target_initiator = initiator

            events.append({
                "intent": "commitment_declared",
                "kind": kind,
                "initiator": target_initiator,
                "obligation_action": obligation,
                "desc": cleaned[:60],
                "source": "user_explicit" if sender_role == "user" else "bot_commitment",
                "confidence": 1.0 if kind == "explicit_agreement" else 0.8
            })

        # 7. 任务完成态识别 (待办移出)
        if re.search(r'(搞定了|做完了|办好了|完成了|弄好了|处理完了|已经搞定|写完了)', cleaned):
            events.append({
                "intent": "task_completed",
                "desc": cleaned[:40],
                "source": "user_explicit",
                "confidence": 1.0,
                "time": now
            })

        # 8. 计划变更识别 (旧计划失效取代)
        if re.search(r'(改到|改在|改成|推迟到|提前到|变更|取消原来的)', cleaned):
            time_match2 = re.search(r'([0-9一二两三四五六七八九十]+)点(?:([0-9一二三四五六七八九十]+)分|半)?', cleaned)
            target_t = None
            if time_match2:
                h = parse_hour(time_match2.group(1))
                if h is not None:
                    try:
                        target_t = now.replace(hour=h, minute=0, second=0, microsecond=0)
                    except Exception:
                        pass
            events.append({
                "intent": "plan_modified",
                "plan_type": "schedule",
                "desc": cleaned[:60],
                "target_time": target_t,
                "source": "user_explicit",
                "confidence": 1.0,
                "supersedes_old": True,
                "time": now
            })

        return events
