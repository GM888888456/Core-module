# -*- coding: utf-8 -*-
"""生命叙事层（Life Narrative）· 插件侧客户端与注入入口。

数据平台 ``/v1/life-narrative/*`` 把离散记忆（timeline_events/life_history_*
＋22 条 life_decisions）串成叙事线；本模块负责：

① 触发判定 ``narrative_trigger``：这句话是不是在问她的来处/经历/为什么/
   追求/失去/期望（与平台 CONTINUITY_INTENTS 同口径，略收窄裸「以前」）。
② 平台拉取 ``fetch_context_lines``：被问叙事问题时调平台叙事线
   （POST /v1/life-narrative/context），带进程内缓存（30 分钟 TTL）。
③ fail-open 回退：平台未配置/不可达/超时/任何异常 → 返回内置叙事线
   ``FALLBACK_BLOCK``（六段各一句，事实全部来自库内已确认数据），
   永不抛异常、永不阻断回复链路。
④ 注入入口 ``narrative_context_block``：context/reply 直接拼进提示词
   （命中返回【生命叙事】块，未命中返回空串）。

配置复用 ``amo_data.env``（AMO_DATA_API_URL / AMO_DATA_API_TOKEN /
AMO_DATA_OWNER_ENTITY_ID / AMO_DATA_TIMEOUT），与 episodic_client 同一来源。
"""
from __future__ import annotations

import os
import re
import time
from datetime import date
from typing import Any

try:
    from astrbot.api import logger
except Exception:  # pragma: no cover
    import logging

    logger = logging.getLogger("amo_terminal")

_ENV_FILE_CANDIDATES = (
    "/AstrBot/data/amo_data.env",
    os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), ".env"),
)

#: 数据平台叙事路由（与 life_narrative_routes.py 一致）。
_CONTEXT_PATH = "/v1/life-narrative/context"

#: 她的出生日（life_history_calendar_days 跨度起点，库内已确认）。
_BIRTH_DATE = date(2001, 5, 20)

#: 关系状态 → 平台 relation 口径。
_LOVER_RELATIONS = ("相恋", "恋人", "主人", "伴侣", "妻子", "老婆")


def _load_env() -> None:
    """与 episodic_client._load_env 同语义：仅白名单 AMO_DATA_* 键。"""
    if os.environ.get("AMO_DATA_API_URL"):
        return
    for path in _ENV_FILE_CANDIDATES:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    key, _, value = line.partition("=")
                    key = key.strip()
                    if key.startswith("AMO_DATA_") and key not in os.environ:
                        os.environ[key] = value.strip()
            if os.environ.get("AMO_DATA_API_URL"):
                return
        except Exception:
            continue


def _config() -> dict[str, str]:
    _load_env()
    return {
        "base_url": (os.environ.get("AMO_DATA_API_URL") or "").rstrip("/"),
        "token": os.environ.get("AMO_DATA_API_TOKEN") or "",
        "owner": (os.environ.get("AMO_DATA_OWNER_ENTITY_ID") or "").strip(),
        "timeout": float(os.environ.get("AMO_DATA_TIMEOUT") or 8),
    }


def current_age_year(today: date | None = None) -> int:
    """她现在的年龄（按出生日 2001-05-20 算，供平台年龄带解释用）。"""
    today = today or date.today()
    age = today.year - _BIRTH_DATE.year
    if (today.month, today.day) < (_BIRTH_DATE.month, _BIRTH_DATE.day):
        age -= 1
    return max(0, age)


# ---------------------------------------------------------------------------
# ① 触发判定（与平台 CONTINUITY_INTENTS 同口径，裸「以前」收窄到二三人称）
# ---------------------------------------------------------------------------

_TRIGGER_RES = (
    # 我从哪里来
    re.compile(r"(从哪|哪里|哪儿)来|出身|老家|家乡|哪里人|童年|出生|留守|长大的地方"),
    # 为什么变成现在这样（她的行为动词才触发，世界常识「为什么天是蓝的」不触发）
    re.compile(r"为什么(会)?变成|怎么变成|怎么变成这样|变化|改变|成熟|成长|变成现在|成为现在|为什么是现在|这些年"),
    re.compile(r"为什么.{0,6}(创业|辞职|做|选|去|离开|回国|落地|创办|留学|结婚|生孩子|招人|定|拒|砍|自研|拿|这样|这么|喜欢|讨厌|爱)"),
    # 正在追求什么
    re.compile(r"追求|梦想|理想|想做什么|正在做|事业|目标|打算做|接下来想"),
    # 失去了什么
    re.compile(r"失去|遗憾|后悔|放不下|忘不了|难过|最难|坎|亏欠|对不起"),
    # 希望未来成为什么样的人
    re.compile(r"希望(成为|将来|以后)|想成为|将成为|未来想|以后想|将来想|变成什么样|希望未来|往后的日子|余生"),
    # 曾经是什么样的人（裸「以前/过去/当年」要求二三人称或「什么样」收尾）
    re.compile(r"(你|她|自己)(以前|过去|当年|曾经|那时候|小时候)|(以前|过去|当年|小时候)是(个)?什么样|学生时代|上学那(些|会)|年轻时候|曾经"),
    # 感情叙事
    re.compile(r"怎么认识|怎么在一起|什么时候认识|感情经历|恋爱经历|我们的开始"),
)


def narrative_trigger(text: str) -> bool:
    """这句话是否属于「该调叙事线」的提问。"""
    t = str(text or "").strip()
    if not t:
        return False
    return any(rx.search(t) for rx in _TRIGGER_RES)


# ---------------------------------------------------------------------------
# ③ fail-open 回退：内置叙事线（六段各一句；事实全部来自库内已确认数据）
# ---------------------------------------------------------------------------

FALLBACK_BLOCK = (
    "【生命叙事】（内置叙事线·数据平台暂不可达时的兜底；仍按这条线讲，别捡碎片记忆）\n"
    "来处：2001年5月生，黔东北山村（复兴镇贾村）；父母南下佛山务工，"
    "她是爷爷奶奶带大的留守儿童。\n"
    "养成：背着书包走四十分钟山路上学，铜仁一中住校熬过来——"
    "「不许自己垮，笨办法补」；2019年考入御茶水女子大学信息科学，"
    "在东京四年半工半读。\n"
    "转折：2016年初中毕业分开（钢笔与刻「沫」的木牌）；2018年他说"
    "「你去嘛」，她东渡日本；2024年创办智慧幻方（启动钱是借父母的三万）；"
    "2025年发工资前夜是最难的坎；2026年与墨辞烟登记结婚。\n"
    "追求：给读书人做「读不舍手」，自研 AiopAmo 理解层，"
    "数据红线「每一条批注都属于用户」。\n"
    "失去：2003年曾祖母冉桂芝去世；2008年凝冻灾；2016到2026年"
    "从毕业分开到结婚，中间隔着十年。\n"
    "期望：做一家能一直做下去的公司；2027年只做「阅读记忆」一个方向。\n"
    "口径：以她的经历答，第一人称；不报数据、不说「检索到」。"
)


# ---------------------------------------------------------------------------
# ② 平台拉取（进程内缓存 + fail-open）
# ---------------------------------------------------------------------------

_CACHE_TTL_SECONDS = 30 * 60
_cache: dict[str, tuple[float, list[str]]] = {}


def _cache_key(text: str, relation: str, age_year: int) -> str:
    compact = re.sub(r"\s+", "", text)[:120]
    return "%d|%s|%s" % (age_year, relation, compact)


def _relation_of(state_hint: dict[str, Any] | None) -> str:
    hint = state_hint or {}
    relation = str(hint.get("relation") or "").strip()
    if relation in _LOVER_RELATIONS:
        return "lover"
    if hint.get("is_group"):
        return "stranger"
    return "friend" if relation else "stranger"


async def fetch_context_lines(text: str,
                              state_hint: dict[str, Any] | None = None) -> list[str]:
    """调平台叙事注入路由；失败/未配置返回 []（调用方再走回退）。"""
    cfg = _config()
    if not cfg["base_url"]:
        return []
    key = _cache_key(text, _relation_of(state_hint), current_age_year())
    now = time.time()
    cached = _cache.get(key)
    if cached and now - cached[0] < _CACHE_TTL_SECONDS:
        return cached[1]
    body = {
        "text": text,
        "relation": _relation_of(state_hint),
        "age_year": current_age_year(),
        "mood": str((state_hint or {}).get("mood") or ""),
    }
    if cfg["owner"]:
        body["owner_entity_id"] = cfg["owner"]
    try:
        import httpx  # 延迟导入：缺依赖时按 fail-open 跳过

        async with httpx.AsyncClient(
            timeout=httpx.Timeout(cfg["timeout"]),
        ) as client:
            response = await client.post(
                cfg["base_url"] + _CONTEXT_PATH,
                json=body,
                headers={"Authorization": "Bearer " + cfg["token"]}
                if cfg["token"] else {},
            )
        if response.status_code >= 300:
            return []
        data = response.json()
        lines = [str(x) for x in (data.get("lines") or []) if str(x).strip()]
    except Exception as exc:  # fail-open：叙事注入永不阻断回复
        try:
            logger.debug("[amo] 生命叙事平台拉取失败（走内置回退）: %s" % exc)
        except Exception:
            pass
        return []
    if len(_cache) > 64:
        _cache.clear()
    _cache[key] = (now, lines)
    return lines


def clear_cache() -> None:
    _cache.clear()


# ---------------------------------------------------------------------------
# ④ 注入入口：context/reply 直接拼进提示词
# ---------------------------------------------------------------------------

async def narrative_context_block(text: str,
                                  state_hint: dict[str, Any] | None = None) -> str:
    """命中叙事提问 → 返回【生命叙事】块（平台优先，回退内置）；否则空串。

    context.py/_dynamic_context 与 reply.py 组装链共用本入口；
    任何异常都吞掉返回空串（fail-open，正常答）。
    """
    try:
        if not narrative_trigger(text):
            return ""
        lines = await fetch_context_lines(text, state_hint)
        if lines:
            return "\n".join(lines)
        return FALLBACK_BLOCK
    except Exception as exc:
        try:
            logger.debug("[amo] 生命叙事注入失败（正常答）: %s" % exc)
        except Exception:
            pass
        return ""