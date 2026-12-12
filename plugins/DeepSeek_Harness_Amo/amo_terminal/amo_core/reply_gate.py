# -*- coding: utf-8 -*-
"""Amo 终端 · reply_gate

从 main.py 平移而来（阶段 1 拆分），函数体与原文逐行一致，不要在这里改行为。
"""
from __future__ import annotations

import asyncio
import difflib
import hashlib
import inspect
import json
import math
import os
import random
import re
import sqlite3
import threading
import time
import uuid
from datetime import date, datetime, timedelta, timezone

try:
    from astrbot.api import logger
except Exception:  # pragma: no cover
    import logging

    logger = logging.getLogger("amo_terminal")

from .deps import *  # noqa: F401,F403  用到：random, re
from .text import *  # noqa: F401,F403  用到：has_question, overlap, sentiment, tokens, truncate
from .timeutil import *  # noqa: F401,F403  用到：_now, now_ts, quiet_now
from .util import *  # noqa: F401,F403  用到：clamp
__all__ = [
    "ReplyGate",
    "style_scan",
    "safe_clip",
]

class ReplyGate:
    def __init__(self, plugin):
        self.p = plugin



    def private_probability(self, snap, profile):
        probability = 0.95
        category = snap["activity"].get("category")
        probability *= {
            "sleep": 0.02, "work": 0.42, "study": 0.50,
            "commute": 0.60, "meal": 0.85,
        }.get(category, 1.0)
        probability *= {
            "感冒": 0.55, "低烧": 0.35, "轻微不适": 0.70, "疲惫": 0.70,
        }.get(snap["health"]["status"], 1.0)
        probability *= {
            "月经期": 0.80, "黄体期": 0.90, "排卵期": 1.05,
        }.get(snap["period"]["phase"], 1.0)
        # 情绪一律不参与「要不要回私聊」（2026-11-20 用户口径：任何情绪只影响态度和语气，
        # 不阻止她要不要说话）。以前怒 >62 打七折、哀 >62 打八折，等于她一难过就不理人。
        # 语气、句子长短、要不要闹别扭，都在 tone_text() 和提示词里体现。
        try:
            if profile.get("uid") and self.p._depressed_active(str(profile.get("uid"))):
                probability *= 0.35
        except Exception:
            pass
        relation = profile.get("relation", "普通")
        if relation == "相恋":
            probability = max(probability, 0.90)
        elif relation == "仇恨":
            probability *= 0.20
        elif relation == "抵触":
            probability *= 0.45
        return clamp(probability, 0.0, 1.0)


# ---------------------------------------------------------------------------
# 2026-12-06（用户反馈：八股漏拦）：八股根治扫描门 style_scan / safe_clip。
#
# HARD/SOFT 两级规则（思路抄 data 平台 src/amo_data/polish_gate.py）。
# main.py 的八股根治门这样用：style_scan(text) -> {"passed", "hint", "hard"}
#   - passed=True：正常口语，直接放行；
#   - 命中 SOFT：打回重生成一次；重生成不过再 safe_clip 裁一句干净的；
#     裁无可裁 → 按原文发（软规则不扣整条）；
#   - 命中 HARD：重生成 + 裁剪都救不回来 → 整条不发（宁短勿八股）。
#
# 本次漏拦的根因：main.py 的门是 2026-12-06 新接的线，但 style_scan /
# safe_clip 一直没写进本文件——`from .amo_core.reply_gate import style_scan`
# 抛 ImportError，被 main.py 外层 try/except 吞掉（只留一句 debug 日志），
# 整道门静默失效，「这么大庭广众的，你再说一遍我也要当没听见，……不过嘛，
# 我晓得，就先不戳穿你了。」这种标准转折模板腔原文放行。下面把这类
# 「公开场合否认＋不过嘛我晓得」转折模板收进 HARD，客套转折腔收进 SOFT。
# ---------------------------------------------------------------------------

# HARD：强模板骨架。命中即判脏；重生成/裁剪都救不回来时整条不发。
# 每条都对着「正常口语里基本不会出现」的模板骨架写，避免误杀日常短句。
# 2026-12-07（bagu2 根治）：用户口径「唯独八股不可接受」——排比/对仗/工整、
# 客套转折腔、书面腔、AI 腔（值得注意的是/总而言之/作为）全部升进 HARD；
# 补「总之」单用、「一方面…另一方面」、同词排比（X…，Y…，X）、作为体开场。
_BAGU_HARD_RULES = (
    # 公开场合否认模板：「这么大庭广众的」「光天化日」「众目睽睽」
    (re.compile(r"大庭广众|光天化日|众目睽睽|大白天[的之]下"),
     "公开场合否认模板"),
    # 「你再说一遍我也要当没听见」模板（转折前的Denial铺垫）
    (re.compile(r"你(?:再|又)说一遍[^。！？\n]{0,16}"
                r"(?:我|咱)?(?:也|都|照样|还得|仍需|还是要)?"
                r"[^。！？\n]{0,12}"
                r"(?:当没听见|装没听见|假装没听见|当听不见|装听不见|假装听不见|当没听到)"),
     "再说一遍也当没听见模板"),
    # 「不过嘛，我晓得」转折模板（公开否认后突然「我晓得」的客套转折）
    (re.compile(r"不过嘛[，,、]?\s*(?:我晓得|我知道|我清楚|我懂|我心里有数|门儿清|我领你的情)"),
     "不过嘛我晓得转折模板"),
    # 「就先不戳穿你了」模板（转折收尾的「给你留面子」腔；要求带对象/语气词，
    # 免得误杀「看破不说破」这类成语）
    (re.compile(r"(?:就|先|姑且|权且|暂且)?不(?:戳穿|揭穿|拆穿|说破|点破)(?:你|您|他|她|了|吧)"),
     "不戳穿你模板"),
    # enumerative：首先…其次…（逗号可选，bagu2 放宽）／第一…第二…／一方面…另一方面…
    (re.compile(r"首先[^。！？\n]{0,30}其次"),
     "首先其次枚举腔"),
    (re.compile(r"(?:第一|一是)[，,、][^。！？\n]{0,28}(?:第二|二是)"),
     "第一第二枚举腔"),
    (re.compile(r"一方面[^。！？\n]{0,26}另一方面"),
     "一方面另一方面枚举腔"),
    # 书面总结腔：综上所述/总而言之/总的说来；「总之」单用（带标点或句首）
    (re.compile(r"综上所述|总而言之|总的说来"),
     "书面总结腔"),
    (re.compile(r"总之(?:呢|嘛|就是)?[，,、。！？]|(?:^|\n)\s*总之"),
     "总之腔"),
    # AI 腔：值得注意的是／作为…（AI 自我指涉或「作为体」书面开场）
    (re.compile(r"值得注意"),
     "值得注意的是AI腔"),
    (re.compile(r"作为(?:一名|一个)?\s*(?:AI|人工智能|机器人|助理|助手|程序|语言模型)"),
     "AI自我指涉"),
    (re.compile(r"作为(?:一名|一个)"),
     "作为体开场"),
    # 排比/对仗/工整句式：
    # ① 「是…，是…，是…」三连判断排比
    (re.compile(r"是[^，。！？\n]{1,10}[，、]是[^，。！？\n]{1,10}[，、]是"),
     "是字排比腔"),
    # ② 同词排比：同一二字以上词语在第三分句原样复现（「爱你，宝贝，爱你」）；
    #    第三分句前缀 {0,14} 允许复现词落在分句任意位置（含整句即复现词）
    (re.compile(r"([\u4e00-\u9fa5]{2,4})[，、][^，。！？\n]{2,14}[，、][^，。！？\n]{0,14}\1"),
     "同词排比腔"),
    # ③ 「X着…，Y着…，Z着…」状态排比（说着，笑着，闹着）
    (re.compile(r"[\u4e00-\u9fa5]着[，、][\u4e00-\u9fa5]着[，、][\u4e00-\u9fa5]着"),
     "着字排比腔"),
    # 客套转折腔：光杆「不过嘛」「话说回来」类（bagu2 升 HARD：宁短勿八股）
    (re.compile(r"不过嘛|不过说真的|不过话说回来|话又说回来|话说回来"),
     "客套转折腔"),
    # 书面腔双字/文言词（QQ 口语不会出现；单字「亦」留在 SOFT 防人名误杀）
    (re.compile(r"颇为|极为|尚且|皆是|之虞|尤为|堪称|诸如"),
     "书面腔"),
    # 客套收尾：「希望帮到你」类 AI 收尾（bagu2 升 HARD）
    (re.compile(r"希望(?:能|会)?(?:帮到|帮助|对你有)"),
     "客套收尾腔"),
)

# SOFT：客套转折腔/书面腔。命中 → 重生成或裁一句干净的；裁无可裁按原文发。
_BAGU_SOFT_RULES = (
    # 「既然…那就…」客套推展
    (re.compile(r"既然[^。！？\n]{0,16}那就"),
     "既然那就客套腔"),
    # 开场客套：句首「说实话/老实说/坦白说/不瞒你说」
    (re.compile(r"^(?:说实话|老实说|坦白说|不瞒你说|跟你说实话)[，,、]"),
     "开场客套腔"),
    # 书面腔单字残留（QQ 口语不会出现；「亦」可能是人名用字，留 SOFT 级）
    (re.compile(r"亦"),
     "书面腔单字"),
)


def style_scan(text):
    """八股根治扫描：返回 ``{"passed": bool, "hint": str, "hard": bool}``。

    - ``passed`` False = 有模板腔；``hint`` 给重生成提示词用（分号连接）；
    - ``hard`` True = 命中强模板骨架，裁无可裁时整条不发。
    纯函数、不抛异常：输入再怪也按「放行」处理（宁可漏拦不误杀）。
    """
    try:
        s = str(text or "")
        if not s.strip():
            return {"passed": True, "hint": "", "hard": False}
        hard_hints = [hint for pat, hint in _BAGU_HARD_RULES if pat.search(s)]
        soft_hints = [hint for pat, hint in _BAGU_SOFT_RULES if pat.search(s)]
        hints = (hard_hints + soft_hints)[:3]
        return {
            "passed": not hints,
            "hint": "；".join(hints),
            "hard": bool(hard_hints),
        }
    except Exception:
        return {"passed": True, "hint": "", "hard": False}


def safe_clip(text):
    """从脏句里裁一句干净的短句；裁无可裁返回 ``""``。

    八股根治门在重生成失败后用它兜底：按强标点（。！？!?…\\n；;）拆句，
    取第一句「不命中任何 HARD/SOFT 规则、且有实际内容（去标点后 ≥4 字）」
    的分句；整句都是模板腔时返回 ""（此时 hard 规则会让门扣掉整条）。
    """
    try:
        s = str(text or "").strip()
        if not s:
            return ""
        for clause in re.split(r"[。！？!?…\n；;]", s):
            c = clause.strip("，,、：:～~ \t\r")
            if not c:
                continue
            content = re.sub(r"[\W_]+", "", c)
            if len(content) < 4:
                continue
            if style_scan(c).get("passed"):
                return c
        return ""
    except Exception:
        return ""
