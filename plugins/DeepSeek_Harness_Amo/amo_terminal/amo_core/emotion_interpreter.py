# -*- coding: utf-8 -*-
"""情绪解释器 (EmotionInterpreter)。

职责与设计约束：
- 严格按照方案原则：不新建第二套 EmotionState 数值仓库；
- 基于现有七情六欲 + 最近事件 + 关系上下文 + 生理调制，派生细粒度情绪标签；
  （如：委屈、吃醋、心虚、期待、被冷落、安心、想被哄、暗喜等）
- 输出结构化的派生情绪对象，并提供面向 Prompt 的自然语言情绪摘要（控制在 1~3 句，100~180 字内）。
"""
from __future__ import annotations

from typing import Any


class EmotionInterpreter:
    @staticmethod
    def interpret(
        feel: dict[str, Any] | None,
        recent_event: str = "",
        recent_note: str = "",
        relation: str = "",
        physiology: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        feel = feel or {}
        physiology = physiology or {}
        base = float(feel.get("base", 30.0))

        def dev(key: str) -> float:
            return float(feel.get(key, base)) - base

        anger = dev("anger")
        sadness = dev("sadness")
        joy = dev("joy")
        fear = dev("fear")
        love = dev("love")
        surprise = dev("surprise")
        fatigue = float(physiology.get("fatigue", 25.0))
        stress = float(physiology.get("stress", 25.0))

        primary = "平常"
        secondary = []
        cause = recent_note or "日常相处"

        # 1. 关系与事件复合派生
        is_intimate = relation in ("相恋", "恋人", "情侣", "夫妻", "爱人")

        if sadness >= 8.0 and anger >= 5.0:
            if is_intimate:
                primary = "委屈"
                secondary = ["想被哄", "舍不得冷下来"]
            else:
                primary = "不满"
                secondary = ["防备", "想拉开距离"]
        elif sadness >= 12.0:
            if is_intimate:
                primary = "失落"
                secondary = ["缺乏安全感", "渴望关注"]
            else:
                primary = "低落"
                secondary = ["提不起精神"]
        elif anger >= 12.0:
            primary = "烦躁"
            if fatigue >= 40.0:
                secondary.append("身心俱疲")
            if is_intimate:
                secondary.append("想听软话")
        elif joy >= 12.0 and love >= 10.0:
            if is_intimate:
                primary = "甜意与依赖"
                secondary = ["黏人", "暗喜"]
            else:
                primary = "欣喜"
                secondary = ["信任"]
        elif joy >= 12.0:
            primary = "开心"
            secondary = ["轻快", "话多"]
        elif fear >= 10.0:
            primary = "心虚慌张" if anger < 0 else "担忧发愁"
            secondary = ["小心翼翼"]
        elif love >= 12.0:
            primary = "依恋想念"
            secondary = ["心软", "想贴近"]

        # 2. 结合生理状态的次生情绪修正
        if fatigue >= 50.0 and primary in ("平常", "低落"):
            secondary.append("身体乏力想歇息")
        if stress >= 55.0 and "容易紧绷敏感" not in secondary:
            secondary.append("容易紧绷敏感")

        return {
            "primary": primary,
            "secondary": secondary,
            "intensity": round(min(1.0, max(0.2, (max(abs(anger), abs(sadness), abs(joy), abs(love)) / 25.0))), 2),
            "cause": cause,
            "relation": relation or "普通",
        }

    @staticmethod
    def prompt_summary(interpreted: dict[str, Any]) -> str:
        """生成紧凑的模型提示词情绪行。"""
        primary = interpreted.get("primary", "平常")
        secondary = interpreted.get("secondary", [])
        cause = interpreted.get("cause", "")

        lines = [f"现在内心感受：{primary}。"]
        if secondary:
            lines.append("细节倾向：" + "、".join(secondary) + "。")
        if cause and cause != "日常相处":
            lines.append(f"主要起因：{cause}。")
        lines.append("情绪会随后续互动自然平复或变化，不要刻意生硬复读状态。")
        return "".join(lines)
