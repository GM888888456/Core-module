# -*- coding: utf-8 -*-
"""fact_guard.py —— 出口幻觉闸门（记忆幻视，2026-12-06）。

用户反馈（私聊，2026-12-06 23:16）：问「今天都吃了啥好东西」，她答
「我啊，家常得很，米饭配两个小菜，晚点又煮了点汤圆当宵夜」「等你回来
我露两手给你吃不就好了」「金华那头的饭菜能比我的好吃嗦」——meal_log
一条记录都没有，自主召回 hits=0（abstain 正常、没给证据），全是模型
自己编的。模型 reasoning 原话：「Since there are no meal facts for me,
it's fine to casually say something plausible」「For casual chat, it's
usually fine to just make small everyday remarks」——retrieval/abstain
生效了，但 prompt 侧没有「没证据就说记不清」的硬规则，出口也没有闸门，
模型就在闲聊里把编的当真事说了。

分工：
-  prompt 侧硬规则在 core_rules.RULES["fact"]（【事实来源】：没记录就
    说「记不清/没印象/不记得了」，绝不编「我吃了X/我会做Y」；2026-12-07
    起不再用「没存过」——那是数据库词，机器腔）；
-  本文件管**出口侧**：确定性检测「我吃了X/我做了X/我会做Y/我的手艺」
    这类第一人称经历断言，meal_log/记忆里没有佐证 → 判为幻视 →
    转老实话（剥掉编的分句；整条都是编的就换「记不太清/瞎说的」）。

判据（2026-12-06 用户口径）：
-  meal_log 没记录＝没吃过：她的三餐事实只认 meal_log（日程→三餐
    记录），「关于对方的记忆」是关于他的，不能佐证她吃过什么；
-  只有真记忆/记录里有的才说；没的一律「记不清/没印象/不记得了/瞎说的」；
-  他/你说的（「他吃了火锅」「你还没吃晚饭吧」）不归她管，不拦；
-  否定句（我没吃）、 habitual（我做饭）、将来意图（下次我也吃点）
    不是编造的经历，不拦。

fail-open：任何异常/缺 db 一律放行原句（宁可放走一条幻视，不许
错杀一条真话）。不调模型、不重试、纯本地。
"""

from __future__ import annotations

import re
from datetime import date, timedelta

# ---------------------------------------------------------------------------
# meal_log 导入（包内相对 / 顶层兜底，与 context.py 同款）
# ---------------------------------------------------------------------------

try:
    from ..meal_log import is_meal_question as _is_meal_question  # type: ignore
except Exception:
    try:
        from meal_log import is_meal_question as _is_meal_question  # type: ignore
    except Exception:
        _is_meal_question = None  # type: ignore

try:
    from ..meal_log import rolling_week as _rolling_week  # type: ignore
    from ..meal_log import latest_summary as _latest_summary  # type: ignore
except Exception:
    try:
        from meal_log import rolling_week as _rolling_week  # type: ignore
        from meal_log import latest_summary as _latest_summary  # type: ignore
    except Exception:
        _rolling_week = _latest_summary = None  # type: ignore

# ---------------------------------------------------------------------------
# 词表
# ---------------------------------------------------------------------------

#: 食物/餐食词（多字为主，分句级「纯描述」检测也用这份）。
#: 收具体吃食，不收「吃/喝」这类泛动词——泛词由断言正则管。
FOOD_WORDS = (
    "汤圆", "宵夜", "夜宵", "烙锅", "丝娃娃", "火锅", "烧烤", "烤串",
    "外卖", "食堂", "奶茶", "咖啡", "蛋糕", "水果", "零食", "小吃",
    "包子", "饺子", "蒸饺", "米线", "炒饭", "面条", "稀饭", "馒头",
    "面包", "汉堡", "披萨", "糯米", "饭菜", "家常", "回锅肉", "辣子鸡",
    "宫保鸡丁", "麻婆豆腐", "酸汤鱼", "泡面", "方便面", "米饭", "小菜",
    "早饭", "早餐", "午饭", "午餐", "晚饭", "晚餐", "三餐", "夜宵饭",
    "烤肉", "海鲜", "串串", "麻辣烫", "川菜", "黔菜", "酸汤", "烙锅",
)

#: 时间副词（「我今天吃了」里的「今天」）：裸动词断言要靠它/「了/过」
#: 才认定是「讲经历」，habitual（「我做饭好吃」）不算。
_TIME_ADVERB = (
    r"(?:现在|这会儿|今天|今晚|昨晚|昨天|前天|早上|中午|晚上|刚才|刚"
    r"|才|又|就|还|都|也|已经|这两天)"
)

#: 将来标记：带这些的裸动词（「下次我也吃点」）是意图，不是编经历。
_FUTURE_WORDS = ("下次", "改天", "回头", "明天", "以后", "要不", "不如",
                 "等", "回头儿")

_EAT_VERB = (
    r"(?:吃了|喝了|煮了|做了|炒了|蒸了|炖了|点了|吃过|喝过|煮过|做过"
    r"|吃|喝|煮|做|炒)"
)

#: 第一人称吃/喝/煮断言（「我」「[时间副词]*」「动词」）。
#: 否定（我没吃）天然不命中：没/不 不在副词/动词表里，引擎匹不上。
EAT_RE = re.compile(
    r"我(?P<adv>" + _TIME_ADVERB + r"*?)(?P<verb>" + _EAT_VERB + r")"
)

#: 做饭/手艺断言（能力与承诺：「我会做/露两手/给你做/我的饭菜」＋
#: 「我啊，家常得很」这类她自己的伙食断言，「比我的好吃」这类比较）。
COOK_RE = re.compile(
    r"(?:我会做|我会做饭|我做饭|我的手艺|我的厨艺|我的饭菜|露两手|下厨"
    r"|给你做|做给你吃|烧饭|做菜|煮饭|比我的(?:好吃|香|强|厉害)"
    r"|我[，、]?(?:啊|呀|嘛|呢|哈)?[，、]?[^。！？\n]{0,4}家常)"
)

#: 能力佐证词：meal_log/meal 行里出现过这些，才认「她会做饭」有据。
#: （「关于对方的记忆」是关于他的，不作她的能力佐证。）
_COOK_ABILITY_WORDS = (
    "会做", "做饭", "厨艺", "手艺", "下厨", "烧饭", "做菜", "煮饭",
    "会烧", "掌勺",
)

#: 否定/嫌恶词： clause 里有这些＝「不喜欢做饭」这类，不是正面断言。
_NEGATION_WORDS = ("不喜欢", "不爱", "讨厌", "懒得", "嫌", "不想", "别")

#: 他/你主语的断言（「他吃了火锅」「你说你点了外卖」）——不归她管。
#: 主语前不能是 给/让/叫/请/替/为：「给你吃/请你吃」的「你」是间接
#: 宾语，不是主语（「给你吃」是她要喂你，不是他在吃）。
HIS_RE = re.compile(
    r"(?:(?<![给让叫请替为])(?:他|她|你|您|你们|人家)"
    r"(?:说|刚|才|又|都|也|还)?"
    r"(?:吃了|喝了|煮了|做了|炒了|点了|吃过|吃|喝|煮|做|炒))"
)

#: 分句切分：中文句读＋换行＋「｜」分段符（她的多段回复用｜隔）。
_SPLIT_RE = re.compile(r"([，。！？、；：\n｜,!?;:])")

#: 整条都是编的时的老实话兜底（meal / cook 两类，确定性取第一条）。
MEAL_FALLBACK = "记不太清咯，这个我还真没记"
COOK_FALLBACK = "瞎说的，说溜了嘴"

#: 剥完后剩余正文的最少实字数（低于此＝整条换兜底）。
_MIN_KEEP_CHARS = 4


# ---------------------------------------------------------------------------
# 证据
# ---------------------------------------------------------------------------

def _fallback_today():
    try:
        from .timeutil import today_str
        return today_str()
    except Exception:
        try:
            from timeutil import today_str  # type: ignore
            return today_str()
        except Exception:
            return date.today().isoformat()


def _referenced_day(clause: str, today: str) -> str:
    """分句里提到的日子（昨天/前天/昨晚）→ 具体日期；默认今天。"""
    try:
        base = date.fromisoformat(str(today or _fallback_today()))
    except Exception:
        base = date.today()
    if "前天" in clause:
        return (base - timedelta(days=2)).isoformat()
    if "昨天" in clause or "昨晚" in clause:
        return (base - timedelta(days=1)).isoformat()
    return base.isoformat()


def meal_evidence_text(db, today: str = "") -> str:
    """她的三餐事实唯一来源：meal_log 滚动一周明细＋周总结＋meal 行。

    「关于对方的记忆」是关于他的，不进这里（2026-12-06 用户口径：
    meal_log 没记录＝没吃过，别拿别的当佐证）。
    """
    parts = []
    if _rolling_week is not None and db is not None:
        try:
            week = _rolling_week(db, str(today or _fallback_today()))
            for entry in (week or {}).get("entries") or []:
                if isinstance(entry, dict):
                    parts.append(str(entry.get("what") or ""))
                    parts.append(str(entry.get("place") or ""))
        except Exception:
            pass
        try:
            if _latest_summary is not None:
                summary = _latest_summary(db) or {}
                if isinstance(summary, dict):
                    parts.append(str(summary.get("summary") or ""))
        except Exception:
            pass
    return "\n".join(p for p in parts if p)


def _day_has_record(db, day: str) -> bool:
    """meal_log 里这天有没有任何一餐记录。"""
    if db is None:
        return False
    try:
        row = db.kv_get("meal_log_%s" % str(day or ""), {}) or {}
        if isinstance(row, dict) and (row.get("meals") or []):
            return True
    except Exception:
        pass
    return False


# ---------------------------------------------------------------------------
# 断言判定
# ---------------------------------------------------------------------------

def _is_eat_claim(match, clause: str = "") -> bool:
    """EAT_RE 命中是不是「讲经历」：带「了/过」或带时间副词才算；
    裸动词 habitual（「我做饭好吃」）/将来意图（「下次我也吃点」）不算。"""
    verb = match.group("verb")
    if verb.endswith("了") or verb.endswith("过"):
        return True                      # 完成态＝讲经历
    if not match.group("adv"):
        return False                     # 裸动词、无时间锚＝habitual
    if any(w in str(clause or "") for w in _FUTURE_WORDS):
        return False                     # 「下次我也吃点」＝意图
    return True


def _has_food(clause: str):
    return [w for w in FOOD_WORDS if w in clause]


def _is_her_description(clause: str) -> bool:
    """无动词的纯伙食描述分句（「米饭配两个小菜」「汤圆也是糯米做的」）：
    有食物词、不含他/你、不含否定。"""
    if not _has_food(clause):
        return False
    if re.search(r"(?:他|她|你|您)", clause):
        return False
    if re.search(r"(?:没|沒有|不曾|不想|懒得|别)", clause):
        return False
    return True


def _cook_claimed(clause: str):
    """做饭/手艺断言；否定/嫌恶（「懒得做饭」）不算。"""
    m = COOK_RE.search(clause)
    if not m:
        return None
    if any(w in clause for w in _NEGATION_WORDS):
        return None
    return m


# ---------------------------------------------------------------------------
# 主闸门
# ---------------------------------------------------------------------------

def guard_fabricated_claims(text, db=None, evidence=None, today="",
                            user_text=""):
    """出口幻觉闸门：没佐证的「我吃了X/我做了X/我会做Y」→ 转老实话。

    返回 (new_text, info)；info.action ∈ {"pass", "rewritten", "replaced"}。
    剥掉编的分句后还有正文 → "rewritten"（保留他/别的话题）；
    整条都是编的 → "replaced"（换「记不太清/瞎说的」）。
    任何异常 → 原句放行（fail-open，由调用方再兜一层）。
    """
    info = {"action": "pass", "removed": [], "fallback": "", "kind": ""}
    body = str(text or "")
    if not body.strip():
        return body, info
    try:
        return _guard(body, db, evidence, today, user_text, info)
    except Exception:
        info["action"] = "pass"
        return body, info


def _guard(body, db, evidence, today, user_text, info):
    today = str(today or _fallback_today())
    ev = evidence if isinstance(evidence, dict) else {}
    meal_line = str(ev.get("meal_line") or "")

    first_claim = bool(EAT_RE.search(body) or COOK_RE.search(body))
    meal_q = False
    if _is_meal_question is not None:
        try:
            meal_q = bool(_is_meal_question(user_text))
        except Exception:
            meal_q = False
    if not first_claim and not meal_q:
        return body, info

    ev_text = meal_line + "\n" + meal_evidence_text(db, today)
    ev_words = [w for w in FOOD_WORDS if w in ev_text]
    cook_supported = any(w in ev_text for w in _COOK_ABILITY_WORDS)

    pairs = _SPLIT_RE.split(body)
    # split 带捕获组 → [content, delim, content, delim, ..., content]
    kept = []
    removed = []
    saw_eat = saw_cook = False
    i = 0
    n = len(pairs)
    while i < n:
        clause = pairs[i]
        delim = pairs[i + 1] if i + 1 < n else ""
        i += 2
        verdict = "keep"
        kind = ""
        if HIS_RE.search(clause):
            verdict = "keep"                      # 他/你说的，不归她管
        else:
            cook = _cook_claimed(clause)
            eat = None
            if cook is None:
                for m in EAT_RE.finditer(clause):
                    if _is_eat_claim(m, clause):
                        eat = m
                        break
            if cook is not None:
                verdict = "keep" if cook_supported else "cut"
                kind = "cook"
                saw_cook = True
            elif eat is not None:
                foods = _has_food(clause)
                if foods:
                    supported = any(w in ev_words for w in foods)
                else:
                    # 裸断言（「我吃了」）：只认 meal_log 那天的记录
                    supported = _day_has_record(
                        db, _referenced_day(clause, today))
                verdict = "keep" if supported else "cut"
                kind = "eat"
                saw_eat = True
            elif _is_her_description(clause) and (first_claim or meal_q):
                # 纯伙食描述分句（「米饭配两个小菜」）：reply 里已有
                # 第一人称断言、或本轮就是被问三餐 → 也按她的断言查。
                supported = any(w in ev_words for w in _has_food(clause))
                verdict = "keep" if supported else "cut"
                kind = "desc"
                saw_eat = True
        if verdict == "cut":
            removed.append((clause + delim).strip() or clause)
        else:
            kept.append(clause)
            kept.append(delim)

    if not removed:
        return body, info

    info["removed"] = [x.strip() or x for x in removed]
    info["kind"] = ("cook" if (saw_cook and not saw_eat) else "meal")

    rebuilt = "".join(kept)
    # 孤主语开头（「我，」后面接倒是/不过…）：剥掉，别留半截主语。
    rebuilt = re.sub(
        r"^我(?:啊|呀|嘛|呢|哈)?[，、]\s*"
        r"(?=(?:倒是|不过|然后|再说|而且|就是|却|但|结果|谁知|不然)|$)",
        "", rebuilt, count=1)
    # 收掉剥分句留下的空档。
    rebuilt = re.sub(r"[，、]{2,}", "，", rebuilt)
    rebuilt = re.sub(r"。{2,}", "。", rebuilt)
    rebuilt = rebuilt.strip("，、。！？；：\n｜ \t")

    solid = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]", "", rebuilt)
    if len(solid) >= _MIN_KEEP_CHARS and not rebuilt.startswith(
            ("就", "才", "都", "而", "但", "却")):
        info["action"] = "rewritten"
        return rebuilt, info

    fallback = COOK_FALLBACK if info["kind"] == "cook" else MEAL_FALLBACK
    info["action"] = "replaced"
    info["fallback"] = fallback
    return fallback, info


# ---------------------------------------------------------------------------
# 本轮证据暂存（context/reply 组装后写，出口闸门读）
# ---------------------------------------------------------------------------

def stash_evidence(obj, umo, memory_text="", meal_line="", user_text=""):
    """把本轮注入的记忆/三餐行/用户原话暂存到 obj._turn_evidence[umo]。

    出口闸门（main.on_decorating_result）拿它判「这轮有没有证据」。
    fail-open：存不上不影响聊天。
    """
    try:
        store = getattr(obj, "_turn_evidence", None)
        if not isinstance(store, dict):
            store = {}
            object.__setattr__(obj, "_turn_evidence", store)
        key = str(umo or "")
        store[key] = {
            "memory_text": str(memory_text or "")[:2000],
            "meal_line": str(meal_line or "")[:500],
            "user_text": str(user_text or "")[:500],
        }
        if len(store) > 64:
            store.pop(next(iter(store)))
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 一般判断断言检测（元认知扩展，2026-12-07，蓝图 B1「01 认知」）
# ---------------------------------------------------------------------------
# 蓝图验收：「元认知测试——检索 hits=0 时断言『记不清』而非编造（fact_guard
# 从经历断言扩展到一般判断）」。上面管「我吃了X/我会做Y」这类第一人称
# 经历断言（改写层）；这里管「我记得/肯定是/去过」这类**一般判断断言**
# ——检测层：只标注不拦截，改写决策留给认知系统（cognition/metacognition
# .guard_reply）与回复层，保持本文件既有 fail-open 行为不变。

#: 一般判断断言标记：第一人称记忆/确定性/经历知识断言。
GENERAL_CLAIM_RE = re.compile(
    r"(?:我记得|我知道|我清楚|我确定|肯定是|一定是|绝对是|准是|"
    r"去过|见过|尝过|玩过|用过|应该是|大概是|估计是)"
)

#: 模糊限制词：带这些＝说话人自己已留不确定性，不算无佐证断言。
_HEDGE_RE = re.compile(
    r"(?:好像|似乎|大概|可能|也许|或许|估计|应该|不确定|说不准|"
    r"记不清|记不太清|印象不深|说不好|不太清楚|不记得|没见过|没去过|不知道)"
)

#: 检测层兜底老实话（与 MEAL_FALLBACK 同口径：没证据就说记不清）。
GENERAL_ABSTAIN = "记不太清了，这个我说不好"


def _claim_bigrams(clause: str):
    t = re.sub(r"\s+", "", str(clause or ""))
    return {t[i:i + 2] for i in range(len(t) - 1)} if len(t) > 1 else ({t} if t else set())


def unsupported_general_claims(text, evidence_text="") -> list:
    """检测文本里**无佐证**的第一人称记忆/确定性/知识断言（只检测不改写）。

    判据（分句级）：命中 ``GENERAL_CLAIM_RE``，且分句不含模糊限制/
    否定弃权词，且断言内容词在 ``evidence_text`` 里找不到佐证 →
    计入返回。返回无佐证断言分句列表（空列表=全部有据或无断言）。

    fail-open 语义由调用方把握：本函数纯本地、不调模型、不抛异常。
    """
    out = []
    try:
        ev = str(evidence_text or "")
        for clause in re.split(r"[，。！？、；：\n｜,!?;:]", str(text or "")):
            clause = clause.strip()
            if not clause or not GENERAL_CLAIM_RE.search(clause):
                continue
            if _HEDGE_RE.search(clause):
                continue                      # 自己已留不确定性，不算编造
            if ev and (_claim_bigrams(clause) & _claim_bigrams(ev)):
                continue                      # 证据里找得到佐证
            out.append(clause)
    except Exception:
        return out
    return out


__all__ = [
    "FOOD_WORDS", "EAT_RE", "COOK_RE", "HIS_RE",
    "MEAL_FALLBACK", "COOK_FALLBACK",
    "GENERAL_CLAIM_RE", "GENERAL_ABSTAIN",
    "meal_evidence_text", "guard_fabricated_claims", "stash_evidence",
    "unsupported_general_claims",
]