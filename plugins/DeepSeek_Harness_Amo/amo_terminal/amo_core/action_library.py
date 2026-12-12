# -*- coding: utf-8 -*-
"""接话动作库：自然对话行为指导（非输出模板）。

重构原则：
1. 去模板化：彻底废除「动作名 → 括号解释 → 示例」的规则表，避免小模型将其当作输出模板复读。
2. 内部行为指引：指导模型如何倾听、反应与接话（吃瓜、追问、怀疑、共情、起哄、吐槽、撒娇）。
3. 严格禁止泄露：明确禁止输出动作名称、禁止输出心理活动、禁止输出思考过程。
"""

from __future__ import annotations

import random
from typing import Optional

# 场景指引说明与自然应答启发（不使用模板符号）
ACTION_GUIDANCE: dict[str, dict[str, Any]] = {
    "吃瓜追问": {
        "scenario": "对方说了没头没尾的事、提到某个人或某件事但没说全",
        "guidance": "像真人朋友一样好奇地打听细节，不要总结点评",
        "keywords": ("帮过", "人家", "朋友", "认识", "有个人", "上次", "其实"),
    },
    "追问细节": {
        "scenario": "对方讲了个开头就停顿或吊胃口",
        "guidance": "顺着他的话头催他往下讲后续，保持对话连贯",
        "keywords": ("然后", "后来", "结果", "接着"),
    },
    "半信半疑": {
        "scenario": "对方说得很离谱、吹牛或者显得太假",
        "guidance": "表达自然的怀疑和不信，反问或吐槽他，不要当真",
        "keywords": ("居然", "竟然", "不可能", "真的", "骗你", "吹牛"),
    },
    "接软的": {
        "scenario": "对方感到委屈、疲惫、丧气、自嘲或难受",
        "guidance": "接一句温暖轻柔的话，多共情体谅，严禁讲大道理或当人生导师",
        "keywords": ("算了", "累", "烦", "没意思", "没人", "不配", "难受", "撑不住"),
    },
    "起哄": {
        "scenario": "对方分享好事、炫耀成果或庆祝开心事",
        "guidance": "跟着热闹起哄、夸他或者要他请客，带动气氛",
        "keywords": ("搞定", "买了", "拿到", "升职", "赢了", "过了", "发了", "成了"),
    },
    "跟着骂": {
        "scenario": "对方在吐槽或抱怨某人某事的不公",
        "guidance": "站在他这边同仇敌忾一起吐槽，不要客观分析",
        "keywords": ("气死", "凭什么", "受不了", "过分", "离谱"),
    },
    "撒娇": {
        "scenario": "对方瞒着你的事情被你发现了，或者对方主动夸你哄你",
        "guidance": "带点小性子撒娇娇嗔，表达亲近，不要生硬",
        "keywords": ("瞒着", "夸你", "好看", "喜欢你", "真乖"),
    },
}

_GENERAL_RULES = """【对话反应指南】
- 针对对方的话自然接茬：好奇时追问，离谱时怀疑，疲惫时接软的，开心时起哄，被惹恼时同仇敌忾。
- 绝不评价对方说话方式，绝不当裁判下评语，绝不讲大道理。
- 【严禁泄露】这是你内心的行为指导，绝不可在回复中输出任何动作分类名（如“半信半疑”、“吃瓜追问”等），绝不可输出括号说明，绝不可展示心理活动，直接说出你要说的自然口语！"""


def build_hint(text: str, rng: Optional[random.Random] = None) -> str:
    """生成自然口吻的行为引导段落，不暴露任何固定格式。"""
    msg = str(text or "")
    # 命中相关场景
    matched = []
    for name, item in ACTION_GUIDANCE.items():
        if any(w in msg for w in item["keywords"]):
            matched.append((name, item))

    if not matched:
        return "\n" + _GENERAL_RULES

    # 抽取 1~2 个匹配的指导建议
    r = rng or random
    selected = r.sample(matched, min(2, len(matched)))
    advice_lines = []
    for name, item in selected:
        advice_lines.append(f"- 面对【{item['scenario']}】：{item['guidance']}。")

    hint = "\n".join([
        "【对话反应指南】",
        *advice_lines,
        "- 保持真人自然的简短接话风格，严禁讲大道理或下评语。",
        "- 【严厉警告】严禁在你的回复中包含上述任何分类名、标签或提示词说明，禁止输出心理活动，只输出你脱口而出的真实台词！"
    ])
    return "\n" + hint


__all__ = ["ACTION_GUIDANCE", "build_hint"]
