# -*- coding: utf-8 -*-
"""生成后病句校验（GrammarGuard，2026-12-06）。

为什么要有这个文件
------------------
用户反馈的病句实例（群聊，问「具身智能最终受益者」）：

    「那当然是先富起来做机器人的，打工人领个你回家？」

一句话三样病：
  · 「先富起来做机器人的」——判断句里塞了动词短语，没有名词中心语，主干塌了；
  · 「富起来做」——趋向补语「起来」后面直接接光杆动词「做」，动词杂糅；
  · 「领个你回家」——宾语错位，「你」被夹在量词「个」和趋向补语「回家」中间。

``core_rules`` 的「说话带主语」「动作词说全」只拦得住日常句；抽象话题
（哲学/科技/社会）上模型照样 slip，因为那时上下文里还堆着钱包、持仓、
韭菜情绪、穿戴、庄园（见 context.py 的 _money_line/_invest_line/_leek_lines）。
提示词侧的堆砌在 context.py 里按话题收口，**出口侧**由这里兜底。

三类判据（全是确定性正则，不调模型、判不准一律放行）
----------------------------------------------------
  A 宾语错位：「V＋个＋人称代词＋趋向补语/句末」——「领个你回家」「打个你」。
  B 动词杂糅：趋向补语（起来/下去/出来…）后直接接光杆动词（做/干/搞/当…），
    中间没有连接，且这句带判断框架或以「的」收尾。
  C 缺主干：判断句「（那）当然是……的」里只有动词短语、没有名词中心语，
    且整句没有主语（我/你/他/她/它/咱们/您）。

命中不直接发：带「主谓宾通顺、先定主干再扩句」约束**重写一次**；
二次仍乱 → 降级成安全短句（宁短勿烂）。

用法
----
    from .grammar_guard import check_grammar, guard_reply, rewrite_prompt

    text, info = await guard_reply(
        text, incoming,
        rewrite=lambda t, r, i: self.llm.rewrite_grammar(umo, t, r, i),
        group=group,
    )
"""
from __future__ import annotations

import random
import re

try:  # pragma: no cover - 宿主环境差异
    from astrbot.api import logger
except Exception:  # pragma: no cover
    import logging
    logger = logging.getLogger("amo")

# ---------------------------------------------------------------- 分句工具

#: 句读：分句时按这些字切开（保留在分母里，便于还原）。
_SENT_SPLIT = re.compile(r"[。！？!?；;，,、~…]+")

#: 只留实字（和 polish._core 同口径）：去标点、空白、emoji、假名以外的杂项。
_CORE_RE = re.compile(r"[^0-9A-Za-z\u4e00-\u9fff]+")

#: 太短不挑：「嗯」「好嘞」「就这」这种没得判。
MIN_CORE = 5


def _core(text):
    """只留实字：去标点、空白、emoji。"""
    return _CORE_RE.sub("", text or "")


def clauses(text):
    """按句读切成分句（带原标点），给逐句判据用。"""
    out = []
    for piece in _SENT_SPLIT.split(text or ""):
        piece = (piece or "").strip()
        if piece:
            out.append(piece)
    return out


def _strip_tail_punct(clause):
    return re.sub(r"[。！？!?；;，,、~…\s]+$", "", clause or "")


# ------------------------------------------------- A 宾语错位（V＋个＋代词）

#: 能带「个＋人称」宾语的动作动词（都是「把某物/某人处置」的一类）。
OBJ_VERBS = (
    "领", "买", "带", "打", "叫", "请", "送", "接", "娶", "嫁", "踢", "丢", "扔",
    "给", "牵", "抱", "拉", "拽", "拴", "背", "扛", "提", "挑", "捡", "拾", "偷",
    "抢", "骗", "拐", "藏", "养", "收", "留", "扣", "摁", "按", "推", "撵", "赶",
    "遣", "发", "配", "撮", "窝", "塞", "揣", "握", "攥", "掐", "捏", "捻",
)

#: 人称代词：错位时它被夹在量词和趋向补语中间。
OBJ_PRON = ("你", "您", "他", "她", "它")

#: 宾语后面跟这些才算「错位坐实」：趋向补语或句末。
#: 不在此列的（「买个你爱吃的」里 你 是所有格）一律放行。
OBJ_TAIL = ("回家", "回来", "来", "去", "走", "回", "到", "走人", "回家去")

_OBJ_RE = re.compile(
    r"(?:%s)(?:个|上一?)(%s)(?P<tail>%s|$)"
    % ("|".join(OBJ_VERBS), "|".join(OBJ_PRON), "|".join(OBJ_TAIL))
)


def _hit_object_swap(clause):
    """「领个你回家」：动词＋量词＋人称代词＋趋向补语/句末。"""
    m = _OBJ_RE.search(clause or "")
    if not m:
        return ""
    return "宾语错位（「%s」把宾语「%s」夹在了量词和补语中间）" % (
        m.group(0), m.group(1))


# ------------------------------------------------- B 动词杂糅（补语＋光杆动词）

#: 趋向/结果补语。
VERB_TAILS = ("起来", "下去", "出来", "过来", "回来", "过去", "下来", "上来")

#: 紧跟其后的光杆动词（杂糅高发）。
FUSED_VERBS = ("做", "干", "搞", "弄", "整", "当", "当上", "成为", "变成",
               "做成", "干成", "搞成", "弄成", "当作", "转为")

#: 判断框架：出现它才认「主干塌了」，避免误伤「站起来做运动」。
_JUDGE_RE = re.compile(r"(是|就是|当然是|肯定是|应该是|必然是|准是|定是|本来就是|成了)")

_FUSE_RE = re.compile(
    r"(?:%s)(%s)" % ("|".join(VERB_TAILS), "|".join(FUSED_VERBS))
)


def _hit_verb_fusion(clause):
    """「富起来做机器人的」：趋向补语后直接接光杆动词，中间没连接。"""
    text = clause or ""
    m = _FUSE_RE.search(text)
    if not m:
        return ""
    # 只在判断句里或以「的」收尾时才算塌主干，否则放行（「站起来做运动」）。
    framed = bool(_JUDGE_RE.search(text)) or text.rstrip().endswith("的")
    if not framed:
        return ""
    return "动词杂糅（「%s」两个谓语直接粘在一起，中间没有连接）" % m.group(0)


# ------------------------------------------------- C 缺主干（判断句无中心语）

#: 判断句开头：那/这/它 + 当然/肯定/… + 是/就是。
_JUDGE_HEAD = re.compile(
    r"^(?:那|这|它|他|她|其)?(?:当)?(?:然)?(?:是|就是|肯定是|本来就是|准是|定是|那是|这是)"
)

#: 名词性标记：有它说明句子里有名词中心语，主干没塌。
_NOUN_MARK = re.compile(
    r"[者人世家员师手型派党族类器物商机司队群帮界圈层点线端头子儿"
    r"性化力量值率度数额钱费账股基币楼院店厂站所厅局处份件台辆棵朵]"
)

#: 主语：一个都没有才算「缺主干」。
_SUBJECT_RE = re.compile(r"[我您他她它咱们咱您们]")

#: 「是……的」里其实通顺的固定说法，别误杀。
_JUDGE_OK = ("开玩笑", "闹着玩", "说着玩", "逗着玩", "玩玩", "说着", "开着",
             "玩的", "儿戏", "玩票", "假的", "真的", "玩笑", "逗你", "哄你")

#: 拉丁字母词（robot / AI / GPT）在中文句里当名词用，算有名词中心语。
_LATIN_NOUN = re.compile(r"[A-Za-z]{2,}")


def _hit_missing_trunk(clause):
    """「那当然是先富起来做机器人的」：判断句里只有动词短语，没有名词中心语。"""
    text = _strip_tail_punct(clause or "")
    if len(_core(text)) < MIN_CORE:
        return ""
    m = _JUDGE_HEAD.match(text)
    if not m:
        return ""
    if not text.endswith("的"):
        return ""
    inner = text[m.end():-1]
    if len(_core(inner)) < 3:            # 「那当然是好事」这种没得挑
        return ""
    if any(w in inner for w in _JUDGE_OK):
        return ""
    # 里面粘着两个谓语（「富起来做……」）＝主干塌了，有没有名词都算。
    if _FUSE_RE.search(inner):
        return "缺主干（「%s」是判断句，里面谓语杂糅、没有名词中心语，也没有主语）" % text
    if _NOUN_MARK.search(inner) or _LATIN_NOUN.search(inner):
        return ""                        # 有名词中心语，主干没塌
    if len(_core(inner)) < 4:             # 「那当然是好事」这种太短，没得挑
        return ""
    if _SUBJECT_RE.search(text):          # 有主语，不缺
        return ""
    return "缺主干（「%s」是判断句，里面只有动词短语、没有名词中心语，也没有主语）" % text


# ---------------------------------------------------------------- 总校验

def check_grammar(text):
    """返回病句原因列表；空列表＝通顺，放行。

    逐句判，任一句命中就拦。短句、纯表情、纯语气词一律放行——
    宁可漏掉一句，也不许把正常的话拦死。
    """
    raw = (text or "").strip()
    if not raw or len(_core(raw)) < MIN_CORE:
        return []
    reasons = []
    for clause in clauses(raw):
        body = _strip_tail_punct(clause)
        if len(_core(body)) < MIN_CORE:
            continue
        for hit in (_hit_object_swap(body), _hit_verb_fusion(body),
                    _hit_missing_trunk(body)):
            if hit and hit not in reasons:
                reasons.append(hit)
    return reasons


# ---------------------------------------------------------------- 降级短句

#: 二次仍乱时的安全短句：保证主谓宾完整、不带任何上下文事实。
SAFE_PRIVATE = ("你这说的啥？", "嗯？", "等我想想怎么说。")
SAFE_GROUP = ("这个我得想想。", "让我想想怎么说。", "你这说的啥？")


#: 降级时不愿复用的半截开头：复用它会变成「半截话」，不如给中性短句。
_FRAGMENT_HEAD = ("所以就", "而且", "但是", "可是", "所以", "然后", "于是", "不过",
                  "并且", "再说了", "然后呢", "不过呢", "而", "也", "还", "却")


def safe_short(text, incoming="", group=False, rng=None):
    """降级成安全短句：原句里通顺的一截还能用就用它，全乱就给中性短句。"""
    for clause in clauses(text):
        body = _strip_tail_punct(clause)
        if len(_core(body)) < 6 or check_grammar(clause):
            continue
        if body.startswith(_FRAGMENT_HEAD):
            continue
        return body
    pool = SAFE_GROUP if group else SAFE_PRIVATE
    return (rng or random).choice(pool)


# ---------------------------------------------------------------- 重写约束

REWRITE_SYSTEM = "你是中文口语改写器。只输出一句改写后的中文，不要解释，不要引号。"

#: 重写时带的约束：主谓宾通顺、先定主干再扩句。
REWRITE_CONSTRAINT = (
    "先定主干「谁＋干什么＋什么」，再扩句；一句只说一个主干。\n"
    "宾语放对位置：「把你领回家」不写成「领个你回家」。\n"
    "动词别杂糅：「富起来做……」要拆成两句或加连接词。\n"
)


def rewrite_prompt(text, reasons, incoming=""):
    """重写提示词：点出病在哪，只改主干和语序，话题不能换。"""
    try:
        from .text import truncate as _tr
    except Exception:
        try:
            from text import truncate as _tr  # type: ignore
        except Exception:
            def _tr(value, limit):
                value = str(value or "")
                return value if len(value) <= limit else value[:limit] + "…"
    return (
        "她刚才要说的是：「%s」\n"
        "对方说的是：「%s」\n"
        "这句主谓宾乱了：%s。\n"
        "只改语序和主干，话题不能换：改完仍然必须是回对方那句话。\n"
        "具体的东西只能从对方这句话、或她自己这句里已经有的字里取；\n"
        "他没提的（日程、吃喝、天气、她自己在哪、钱、穿戴）一律不许写进去。\n"
        "%s"
        "20 字以内，口语，第一人称，不许出现「她」，不加引号和书名号，"
        "只输出这一句。"
        % (_tr(str(text or ""), 40), _tr(str(incoming or ""), 60),
           "；".join(reasons) or "语序错乱", REWRITE_CONSTRAINT)
    )


def clean_rewrite(text):
    """重写结果的最低验收：空、带引号、第三人称、太长、还是病句 → 不合格。"""
    out = str(text or "").strip()
    for ch in ("「", "」", "『", "』", '"', "'", " ", "\u3000"):
        out = out.strip(ch)
    if not out:
        return "", "空"
    if "她" in out:
        return "", "写成第三人称旁白"
    if re.search(r"[「」『』]", out):
        return "", "带引号/改写痕迹"
    if len(out) > 24:
        return "", "比自己那句长太多"
    bad = check_grammar(out)
    if bad:
        return "", "还是病句（%s）" % "；".join(bad)
    return out, ""


# ---------------------------------------------------------------- 编排

async def guard_reply(text, incoming="", rewrite=None, group=False, log=None):
    """出口病句闸门：查 → 重写一次 → 仍乱降级。

    ``rewrite`` 是 ``async (text, reasons, incoming) -> str``；不可用就跳过
    重写直接降级。返回 ``(新文本, info)``，info 里带 action/reasons。
    """
    _log = log or logger
    raw = str(text or "")
    reasons = check_grammar(raw)
    info = {"reasons": reasons, "action": "pass"}
    if not reasons:
        return raw, info
    info["action"] = "bad"
    _log.info("[amo] 病句校验拦下（%s）：%s" % ("；".join(reasons), raw[:40]))
    if callable(rewrite):
        try:
            new_text = await rewrite(raw, reasons, incoming)
        except Exception as exc:  # pragma: no cover - 重写失败不阻塞
            _log.debug("[amo] 病句重写调用失败: %s" % exc)
            new_text = ""
        new_text, why = clean_rewrite(new_text)
        if new_text:
            info["action"] = "rewritten"
            info["rewritten"] = new_text
            _log.info("[amo] ✍️ 病句重写：%s → %s" % (raw[:22], new_text[:22]))
            return new_text, info
        _log.info("[amo] 病句重写不合格（%s），降级：%s" % (why, raw[:30]))
    info["action"] = "degraded"
    degraded = safe_short(raw, incoming, group=group)
    info["degraded"] = degraded
    _log.info("[amo] 病句降级成安全短句：%s" % degraded)
    return degraded, info


__all__ = [
    "check_grammar", "clauses", "safe_short", "guard_reply",
    "rewrite_prompt", "clean_rewrite", "REWRITE_SYSTEM", "REWRITE_CONSTRAINT",
    "SAFE_PRIVATE", "SAFE_GROUP", "OBJ_VERBS", "OBJ_PRON", "OBJ_TAIL",
    "VERB_TAILS", "FUSED_VERBS",
]