# -*- coding: utf-8 -*-
"""消息情绪分档分类（抄自 humanoid_core_pro/services/mood.py，适配我们的事件表）。

humanoid 的 mood.py 在关键词判定上有几套我们 affect_event 没有的防误判机制，
全部收进来做成纯函数 ``classify_message()``：

1. **负面分档 severe → moderate → mild，顺序固定**：「滚蛋」必须先命中
   severe，不能被轻档的「滚」抢走。我们的 AFFECT_KEYWORDS 是平表，「被凶」
   一档吃所有脏话；分档之后可以直接换算 MentalState.apply 的 weight。
2. **否定语境先行**：正向词前一个窗口内有否定词（不/没/别/无/莫）时把这段
   划走——「不好意思」「不好说」不是夸奖。humanoid 实测「不好意思」曾 +2.17。
3. **客套/应答归零**：「你好」「好的」「在吗」「收到」整句匹配才算客套，
   不是感情信号；句里另有内容时不走这条。
4. **冷淡/敷衍独立成档**：「嗯」「哦」「随便你」「不想说」不是脏话，但
   「能让她掉分的是骂她的人，不是冷她的人」——单句轻扣、靠累积显形。
   我们 affect_event 完全没有这一档（被冷落/被忽视事件表里有，但没人触发）。
5. **自述状态排除**：「我今天好烦」「好累」是对方自己的状态，不是对我们
   冷淡/骂人；无主语强状态词（「烦死了」「emo 了」）也收，但排除指向
   对方的句子（「你好烦」是骂人不是自述）。
6. **单字脏话只留组合形**：「操」「妈」会误命中「操心」「妈妈」，只留
   「操你」「妈的/你妈」这类组合。

与我们的对接（以我们为基准）
---------------------------
* ``SentimentHit.event`` 直接映射 inner_state_events.APPRAISALS 里已有的
  事件名（被凶/被夸/被冷落/道歉/撒娇），``weight`` 落在 MentalState.apply
  的 weight 夹取区间 0~2.5 内，可直接 ``ms.apply(hit.event, weight=hit.weight)``。
* 「冷淡」映射到既有的「被冷落」（relationship=-0.45 那档），不新造事件。
*  human_state.affect_event 将来升级时：先过 classify_message，客套/自述
  返回空事件即「不动心相」，与现在「没命中就 600 秒冷却」的行为兼容。

纯标准库，不 import astrbot，方便单测。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# ---------------------------------------------------------------------------
# 词表（照抄 humanoid mood.py 验证过的正则，量级/顺序都带着实测注释）
# ---------------------------------------------------------------------------

#: 辱骂重档：命中即大扣。刻意不收单字「操」「妈」（会误命中操心/妈妈），
#: 只留组合形。判断顺序固定 severe → moderate → mild。
_NEG_SEVERE = re.compile(
    r"(去死|死吧|死开|滚蛋|滚吧|贱|逼|脑残|弱智|煞笔|傻逼|妈的|你妈|操你|sb)",
    re.IGNORECASE,
)
_NEG_MODERATE = re.compile(
    r"(傻|蠢|笨|白痴|废物|垃圾|讨厌|烦|恶心|滚|骂)", re.IGNORECASE)
_NEG_MILD = re.compile(r"(恨|吵)", re.IGNORECASE)

_POSITIVE = re.compile(
    # 顺序讲究：长组合词在前，否则「好」抢在「真好」前命中。单字「好」已移除
    # （「早上好」「挺好的」一天命中十几次，把暖额吃光，真话反而没额度）。
    r"(真好|最好了|太好了|好棒|真棒|很棒|好厉害|好可爱|辛苦|爱|喜欢|厉害|赞|开心|"
    r"谢谢|感谢|乖|可爱|聪明|棒)",
    re.IGNORECASE,
)

#: 否定语境：正向词前一个窗口内有否定词，就把这段划走，不当夸奖。
_NEGATED_POSITIVE = re.compile(
    r"(不|没|别|无|莫|休想|不要|不用)[^。！？\n]{0,3}"
    r"(好|爱|喜欢|棒|厉害|赞|开心|谢谢|感谢|乖|可爱|聪明)"
)

#: 客套/应答/问候：整句（或几乎整句）才是它，句里另有内容不走这条。
#: 「不好意思」在这里归零——它不是道歉信号，也不该进情绪账。
_SMALL_TALK = re.compile(
    r"^(你?好(呀|啊|哇|哈|的|啦|嘛|嘞|滴|呢|吗|了|吧)?|您好|哈喽|hi|hello|hey|"
    r"不好意思|抱歉|对不起|没事(的|儿)?|没关系|别在意|"
    r"好(的|呀|吧|啊|啦|嘛|嘞|滴|哇)?|"
    r"在吗|在么|在不在|在的|收到|知道了|明白|行吧?|可以|ok|好的呢)[。！？.!?~～…\s]*$",
    re.IGNORECASE,
)

#: 道歉信号：只有明确道歉才算（「不好意思」「不好说」是推拒/否定，不算）。
_APOLOGY = re.compile(
    r"(对不起|抱歉|我错了|是我不对|我不该|原谅我|别生气|别气|别不理我|我道歉)",
    re.IGNORECASE,
)

#: 亲密信号：这类原来常被漏判（不在正向词表里，走中性随机）。
#: 「在干嘛」也收——想确认你在不在，是亲近不是查岗。
_INTIMATE = re.compile(
    r"(抱抱|抱抱你|想抱|亲亲|亲一下|么么|贴贴|蹭蹭|拉手|牵手|想你|想你了|"
    r"喜欢你|爱你|好想你|在干嘛|想见你|陪我)",
    re.IGNORECASE,
)

#: 冷淡/敷衍：和脏话是两类东西。权重刻意轻（辱骂 -2~-4，这里 -0.4~-1.2），
#: 日常冷淡是一滴滴的，靠账本累积显形，不是一记重拳。
_COLD = re.compile(
    r"(嗯+|哦+|唔+|随便|随你|都行|无所谓|不用了|没必要|不想说|没什么好说的|"
    r"再说吧|下次吧|算了吧|随便你|你爱怎样|关我什么事|懒得理|不想理|别烦我|"
    r"没什么|不重要|无所谓了|就那样吧|反正你也不|算了)",
    re.IGNORECASE,
)

#: 对方在说自己今天的状态，不是在冷我们/骂我们。「我今天有点烦」里有「烦」，
#: 但那是 TA 自己难受。宁可漏判（少扣一点），不可错判（冤枉人）。
#: 无主语强状态词也收（「今天好累」「烦死了」「emo 了」都没有主语），
#: 但排除指向对方的句子（「你好烦」是骂人不是自述）。
_SELF_STATE_WORDS = (
    r"累死|累坏|累瘫|好累|心累|想哭|emo|失眠|头疼|头晕|发烧|感冒|胃疼|"
    r"不舒服|难受死|不开心|丧死|烦死|好烦|不想说话|不想动|没力气"
)
_SELF_STATE = re.compile(
    r"(我|自己|今天|最近|这边)[^。！？\n]{0,6}"
    r"(烦|累|累死|难过|想哭|没劲|心情不好|不开心|难受|不想说话|状态不好|"
    r"失眠|头疼|不舒服|倒霉|心累|丧)"
    r"|"
    r"(?:^|[^你您他她TA])(?:" + _SELF_STATE_WORDS + r")",
    re.IGNORECASE,
)

# ---------------------------------------------------------------------------
# 事件映射：命中 → 我们 inner_state_events 里已有的事件名 + weight
# ---------------------------------------------------------------------------
# weight 落在 MentalState.apply 的夹取区间（0~2.5）内；量级对齐源插件的
# 扣分档（severe -2~-4 / moderate -1~-2 / mild -0.5~-1 / 冷淡 -0.4~-1.2），
# 但换算成「关系权重」语义：越重的事件越值得状态机动得多。

EVENT_MAP = {
    "辱骂-重": ("被凶", 2.0),    # spike 级：一句狠话够翻脸
    "辱骂-中": ("被凶", 1.3),
    "辱骂-轻": ("被凶", 0.7),
    "夸奖": ("被夸", 1.0),
    "冷淡": ("被冷落", 0.5),     # 轻扣、靠累积；事件表里「被冷落」现成
    "亲密": ("撒娇", 1.0),
    "道歉": ("道歉", 1.0),
    "客套": ("", 0.0),           # 归零：不是感情信号
    "自述状态": ("", 0.0),        # 对方自己的状态，不进她的情绪账
    "中性": ("", 0.0),
}

#: 命中种类 → 提示词里可以用的半句人话（可选，给渲染层用）。
KIND_NOTE = {
    "辱骂-重": "那句话很重，她心里被扎了一下",
    "辱骂-中": "那句话有点冲，她心里紧了",
    "辱骂-轻": "那句话不太中听，她心里有点刺",
    "夸奖": "被夸了一句，她心里是暖的",
    "冷淡": "被敷衍了一下，她心里有点沉",
    "亲密": "被亲近了一下，她有点软",
    "道歉": "他道了歉，她的气消了一点",
}


@dataclass(frozen=True)
class SentimentHit:
    """一次消息情绪判定的结果。kind 见 EVENT_MAP；event/weight 直接喂状态机。"""
    kind: str
    event: str
    weight: float
    matched: str = ""

    @property
    def negative(self) -> bool:
        return self.kind.startswith("辱骂") or self.kind == "冷淡"

    @property
    def severe(self) -> bool:
        return self.kind == "辱骂-重"


def _search(pattern, text):
    m = pattern.search(text)
    return m.group(0) if m else ""


def classify_message(text):
    """一句话 → SentimentHit。判定顺序即优先级，顺序就是正确性：

    客套整句 → 自述状态 → 辱骂重/中/轻（固定顺序）→ 否定语境夸奖 →
    夸奖 → 道歉 → 亲密 → 冷淡 → 中性。

    纯函数：不读时钟、不读配置、不写任何状态。
    """
    value = str(text or "").strip()
    if not value:
        return SentimentHit("中性", "", 0.0)

    # 1) 整句客套/应答/问候：不是感情信号，直接归零。
    if _SMALL_TALK.match(value):
        return SentimentHit("客套", "", 0.0, _search(_SMALL_TALK, value))

    # 2) 对方在自述状态：不是骂我们也不是冷我们，不进她的情绪账。
    #    放在辱骂前面——「我今天烦死了」里的「烦」不该算成对她发脾气。
    if _SELF_STATE.search(value):
        return SentimentHit("自述状态", "", 0.0, _search(_SELF_STATE, value))

    # 3) 辱骂分档：顺序固定 severe → moderate → mild，否则「滚蛋」被「滚」抢走。
    matched = _search(_NEG_SEVERE, value)
    if matched:
        return SentimentHit("辱骂-重", *EVENT_MAP["辱骂-重"], matched)
    matched = _search(_NEG_MODERATE, value)
    if matched:
        return SentimentHit("辱骂-中", *EVENT_MAP["辱骂-中"], matched)
    matched = _search(_NEG_MILD, value)
    if matched:
        return SentimentHit("辱骂-轻", *EVENT_MAP["辱骂-轻"], matched)

    # 4) 否定语境先行：「不好意思」「不喜欢」不是夸奖，整段划走。
    negated = _search(_NEGATED_POSITIVE, value)
    positive_matched = _search(_POSITIVE, value)
    if positive_matched:
        # 正向词命中了，但前面挂着否定词 → 不当夸奖。
        # 粗粒度够用：否定窗口和正向词在同一片段里才互相抵消。
        if negated and _negation_covers(negated, positive_matched, value):
            return SentimentHit("中性", "", 0.0, negated)
        return SentimentHit("夸奖", *EVENT_MAP["夸奖"], positive_matched)

    # 5) 明确道歉（「不好意思」已被第 1 步客套归零，走不到这）。
    matched = _search(_APOLOGY, value)
    if matched:
        return SentimentHit("道歉", *EVENT_MAP["道歉"], matched)

    # 6) 亲密信号（抱抱/亲亲/想你/在干嘛）。
    matched = _search(_INTIMATE, value)
    if matched:
        return SentimentHit("亲密", *EVENT_MAP["亲密"], matched)

    # 7) 冷淡/敷衍：单句轻扣，靠累积显形。
    matched = _search(_COLD, value)
    if matched:
        return SentimentHit("冷淡", *EVENT_MAP["冷淡"], matched)

    return SentimentHit("中性", "", 0.0)


def _negation_covers(negated, positive, text):
    """否定词和正向词是否在同一片段里（否定在前、距离够近）。"""
    neg_at = text.find(negated)
    pos_at = text.find(positive)
    if neg_at < 0 or pos_at < 0:
        return False
    # 否定窗口最多隔 3 个字符（_NEGATED_POSITIVE 的 {0,3}）。
    return 0 <= pos_at - neg_at <= len(negated) + 3


def hits_for(text):
    """便捷入口：只要 (event, weight)，没事件就返回 ("", 0.0)。"""
    hit = classify_message(text)
    return hit.event, hit.weight


__all__ = [
    "SentimentHit", "EVENT_MAP", "KIND_NOTE", "classify_message", "hits_for",
]