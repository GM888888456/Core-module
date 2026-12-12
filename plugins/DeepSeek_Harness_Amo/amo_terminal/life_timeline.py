# -*- coding: utf-8 -*-
"""因果时间线生活模拟（2026-12-06 去固定化，Agent 10）。

用户口径：「日程不再固定写死，让她自己去哪里去那里，但要基于现实物理规律，
不能前一分钟还在 A 点、一分钟后就去 B 点，要有过程、因果关系：为什么去这里、
去这里干什么、获得了什么，链式因果关系。把时间和因果深深关联起来做出时间线。」

四条设计约束：

1. **去固定化＋自主决策**：不再按「工作日表/休息日表」写死每一格。
   先把状态折成意愿（``build_desires``：心情/精力/饱腹/天气/钱/关系），
   再从活动选项池里**加权抽**（``decide``）。硬约束（上班/睡觉/生病/痛经/
   没钱/坏天气）只负责**筛掉不合法的选项**，不决定她选哪个。
2. **物理规律**：地点之间的耗时一律走 ``route_time.drive_minutes``
   （OSRM/缓存/估算，永不瞬移），再按交通方式折算（走路≈4.5 倍车程、
   地铁加候车…）。一次外出展开成「准备→出发→路上→到达安顿→做→收尾→
   回程」的连续过程（``expand_process``），下一场不可能早于到达开始。
3. **链式因果**：每个活动节点记录 why（为什么去）→ what（干什么）→
   gain（获得什么：心情/精力/饱腹/关系/技能）。gain 折回状态
   （``apply_gains``），直接改变下一场的意愿权重；相邻节点之间有 cause
   文本承接（``cause_text``），形成 prev_id 链。
4. **时间线**：``build_day_timeline`` 产出按时间排序、带因果链和来源
   （source）的节点序列；``to_platform_records`` 转成 data 平台
   ``POST /v1/timeline``（timeline_events）的 payload；插件侧先落本地 kv
   （``save_local``/``load_local``），不直接写生产库。

除 ``travel_minutes`` 里对 route_time 的受控引用外全部是纯函数：
rng 显式传入、无全局状态、同一天同种子结果可复现，便于单测。
"""

from __future__ import annotations

import random
from typing import Any, Callable, Optional

# ---------------------------------------------------------------------------
# 常量：物理规律参数
# ---------------------------------------------------------------------------

#: 交通方式相对「开车分钟数」的折算系数（>1 更慢）。route_time 给的是车程，
#: 走路按 4.5 倍车程估（≈2.2 米/秒的步行速度折算到市区路网），地铁另加候车。
MODE_FACTORS = {
    "walk": 4.5,
    "bike": 2.2,
    "bus": 1.5,
    "subway": 1.2,
    "taxi": 1.05,
    "drive": 1.0,
}
#: 公交/地铁的固定候车分钟
MODE_WAIT = {"bus": 6, "subway": 8}
#: 到达后安顿（找路/放东西/入座）与离场收尾的分钟范围
SETTLE_RANGE = (5, 10)
WRAP_RANGE = (5, 12)
#: 出门前准备（换衣服/出门/锁门）
PREP_RANGE = (8, 18)
#: 低于这个车程分钟数就不单独占一格「路上」（走两步就到，和 _apply_travel 同口径）
TRIP_SEGMENT_MIN = 12

#: 一日锚点（分钟）
WAKE_DEFAULT = 7 * 60
WAKE_LATE = 8 * 60 + 20        # 昨晚熬夜 → 赖床
SLEEP_DEFAULT = 23 * 60 + 15
WORK_START = 9 * 60
WORK_END = 18 * 60
LUNCH_WINDOW = (12 * 60, 13 * 60 + 30)
DINNER_WINDOW = (18 * 60, 19 * 60 + 30)
BREAKFAST_WINDOW = (7 * 60, 8 * 60 + 30)

#: 心情/状态中文标签（gain 文案用）
FEEL_LABEL = {
    "joy": "心情", "anger": "火气", "sadness": "情绪", "fear": "不安",
    "love": "亲近感", "surprise": "惊喜", "energy": "精神", "hunger": "饱腹",
}
#: 七情六欲键（与 schedule_engine.FEEL_KEYS 同名子集，避免跨模块 import 环）
_STATE_KEYS = ("joy", "anger", "sadness", "fear", "love", "surprise",
               "energy", "hunger")


# ---------------------------------------------------------------------------
# 活动选项池：去固定化的「她可能做的事」
# ---------------------------------------------------------------------------
# 每项字段：
#   id/label   选项标识与默认文案
#   place/zone/category  地点与日程枚举（zone/category 必须在 amo_enums 里）
#   dur        (min, max) 本体时长分钟
#   cost_cents 花费（分）；None 表示不受钱限制
#   serves     这个选项满足哪些意愿（键 → 0~1 权重），决策时乘进权重
#   outdoor    是否需要好天气
#   home       是否在家（在家不产生通勤过程）
#   needs      硬前置：{"energy_min":..,"satiety_max":..,"cash_min":..}
#   meal       是否餐食（饱腹低于阈值时会被物理强制）
#   why/gain_text  文案池（rng 挑）
#   gains      基础获得（会再按状态微调）
#   tags       供 cause/why 生成时引用（如「运动」「社交」「安静」）

ACTIVITY_OPTIONS = [
    {
        "id": "park_stroll", "label": "去公园散步", "place_kind": "park",
        "zone": "park", "category": "exercise", "dur": (35, 70), "cost_cents": 0,
        "serves": {"outdoor": 1.0, "comfort": 0.3}, "outdoor": True, "home": False,
        "needs": {"energy_min": 30},
        "why": ["天气不错，想出去透口气", "坐得久了，想去公园走走",
                "心里有点闷，想换个地方待着"],
        "gains": {"joy": 6, "energy": -4, "hunger": -4},
        "gain_text": ["走得有点累，但心里松快多了", "出了一身汗，精神反而好了",
                      "逛了一圈，心情平了不少"],
        "tags": ("户外", "运动"),
    },
    {
        "id": "lakeside_ride", "label": "去湖边绿道骑车", "place_kind": "scenic",
        "zone": "scenic", "category": "play", "dur": (50, 100), "cost_cents": 0,
        "serves": {"outdoor": 1.0, "comfort": 0.4}, "outdoor": True, "home": False,
        "needs": {"energy_min": 40},
        "why": ["想骑车兜风，把脑子放空", "最近老闷在屋里，想去湖边骑一圈",
                "心情需要一点风"],
        "gains": {"joy": 9, "energy": -8, "surprise": 3, "hunger": -6},
        "gain_text": ["骑完腿有点酸，但整个人都亮了", "湖风一吹，那些烦心事小了",
                      "骑得远了点，累但特别值"],
        "tags": ("户外", "运动"),
    },
    {
        "id": "cafe_sit", "label": "去咖啡馆坐坐", "place_kind": "cafe",
        "zone": "cafe", "category": "life", "dur": (45, 90), "cost_cents": 3200,
        "serves": {"comfort": 1.0, "social": 0.3, "order": 0.2},
        "outdoor": False, "home": False, "needs": {"cash_min": 3200},
        "why": ["想找个安静的地方坐坐", "想喝杯东西，换换环境",
                "在家待不住了，想去外面有点人声的地方"],
        "gains": {"joy": 5, "sadness": -4, "energy": 2, "hunger": 6},
        "gain_text": ["一杯咖啡下去，人舒展了些", "坐着看了会儿人，挺有意思",
                      "待了一下午，情绪缓过来不少"],
        "tags": ("安静", "享受"),
    },
    {
        "id": "mall_walk", "label": "去商场逛逛街", "place_kind": "mall",
        "zone": "mall", "category": "play", "dur": (60, 120), "cost_cents": 8000,
        "serves": {"comfort": 0.8, "social": 0.5, "outdoor": 0.4},
        "outdoor": False, "home": False, "needs": {"cash_min": 8000, "energy_min": 35},
        "why": ["想去商场走走，看看有什么新东西", "心情不好，想逛逛街",
                "想给家里添点小东西，顺便逛逛"],
        "gains": {"joy": 7, "surprise": 4, "energy": -7, "love": 2},
        "gain_text": ["逛累了，但买到了想要的，开心", "兜了一圈，心情跟着亮堂了",
                      "腿逛断了，满足"],
        "tags": ("逛街", "社交"),
    },
    {
        "id": "friend_meet", "label": "约朋友喝茶吃饭", "place_kind": "restaurant",
        "zone": "restaurant", "category": "social", "dur": (70, 130),
        "cost_cents": 12000, "serves": {"social": 1.0, "comfort": 0.5},
        "outdoor": False, "home": False,
        "needs": {"cash_min": 6000, "energy_min": 30},
        "why": ["好一阵没见朋友了，想约她出来坐坐", "想找人说说话",
                "一个人待着没意思，想热闹一下"],
        "gains": {"joy": 10, "love": 8, "surprise": 3, "energy": -5, "hunger": 18},
        "gain_text": ["聊完痛快多了，朋友还是好用", "吃了很久，话也说了够",
                      "散场的时候人都松快了"],
        "tags": ("社交",),
    },
    {
        "id": "bookshop", "label": "去书店待一会儿", "place_kind": "city",
        "zone": "city", "category": "life", "dur": (40, 90), "cost_cents": 0,
        "serves": {"order": 0.9, "comfort": 0.3}, "outdoor": False, "home": False,
        "needs": {},
        "why": ["想静下来，去书店翻翻书", "心里乱，想去安静的地方",
                "想看看有什么新书"],
        "gains": {"joy": 4, "anger": -4, "sadness": -3, "energy": -2},
        "gain_text": ["翻了几页，心静了不少", "看完书出来，情绪稳了些",
                      "安静待了会儿，回血"],
        "tags": ("安静",),
    },
    {
        "id": "market_run", "label": "去超市/菜市场买点东西", "place_kind": "street",
        "zone": "street", "category": "life", "dur": (30, 60), "cost_cents": 5000,
        "serves": {"order": 0.7, "comfort": 0.4}, "outdoor": False, "home": False,
        "needs": {"energy_min": 25},
        "why": ["家里缺些东西，想去补点货", "想出去走走，顺便把日子补整齐",
                "想自己做点好吃的，先去买点菜"],
        "gains": {"joy": 3, "order_sense": 5, "energy": -4, "hunger": 8},
        "gain_text": ["拎着东西回家，日子踏实", "买齐了，挺有成就感",
                      "逛完一圈，家里有着落了"],
        "tags": ("居家",),
    },
    {
        "id": "home_cook", "label": "在家研究做点吃的", "place_kind": "home",
        "zone": "home", "category": "meal", "dur": (45, 90), "cost_cents": 2500,
        "serves": {"hunger": 1.0, "comfort": 0.6, "order": 0.3},
        "outdoor": False, "home": True, "meal": True,
        "needs": {"energy_min": 25},
        "why": ["有点饿，想吃点好的", "想自己动手做点吃的",
                "想吃点热的，犒劳一下自己"],
        "gains": {"hunger": 30, "joy": 6, "energy": 3, "surprise": 2},
        "gain_text": ["吃得很饱，幸福感拉满", "做完吃掉，满足",
                      "厨房一团乱但吃得很开心"],
        "tags": ("餐食", "居家"),
    },
    {
        "id": "home_tidy", "label": "在家收拾整理", "place_kind": "home",
        "zone": "home", "category": "life", "dur": (40, 90), "cost_cents": 0,
        "serves": {"order": 1.0}, "outdoor": False, "home": True,
        "needs": {"energy_min": 30},
        "why": ["看着有点乱，想收拾收拾", "想把家里理出个头绪",
                "做点机械的家务，让脑子放空"],
        "gains": {"joy": 4, "order_sense": 8, "anger": -5, "energy": -6},
        "gain_text": ["收拾完家里清爽了，心也跟着清爽", "累但看着整齐的家，值",
                      "房间干净了，情绪也顺了"],
        "tags": ("居家",),
    },
    {
        "id": "home_rest", "label": "在家窝着歇着", "place_kind": "home",
        "zone": "home", "category": "rest", "dur": (40, 100), "cost_cents": 0,
        "serves": {"rest_home": 1.0}, "outdoor": False, "home": True,
        "needs": {},
        "why": ["有点累，就想窝着", "今天什么也不想干，歇着",
                "电量不足，需要回血"],
        "gains": {"energy": 10, "joy": 2, "anger": -3},
        "gain_text": ["歇过来一点了", "窝着窝着，人缓过来了", "休息得差不多，该动了"],
        "tags": ("休息",),
    },
    {
        "id": "home_selfcare", "label": "泡澡/敷面膜/护理", "place_kind": "home",
        "zone": "home", "category": "life", "dur": (40, 80), "cost_cents": 0,
        "serves": {"comfort": 0.9, "rest_home": 0.3}, "outdoor": False, "home": True,
        "needs": {},
        "why": ["想好好护理一下自己", "想洗个热水澡，把自己收拾舒服",
                "对自己好一点，敷个面膜"],
        "gains": {"joy": 6, "love": 3, "energy": 5, "sadness": -4},
        "gain_text": ["收拾完整个人都清爽了", "护理完，心情也跟着好了",
                      "香香软软地回血了"],
        "tags": ("居家", "享受"),
    },
    {
        "id": "home_read", "label": "在家看书看剧", "place_kind": "home",
        "zone": "home", "category": "rest", "dur": (50, 110), "cost_cents": 0,
        "serves": {"order": 0.4, "rest_home": 0.6}, "outdoor": False, "home": True,
        "needs": {},
        "why": ["想安静看会儿书", "想找部剧放着，不动脑子",
                "今晚想早点结束，在家待着"],
        "gains": {"joy": 3, "energy": 4, "anger": -2},
        "gain_text": ["看得入迷，时间过得很快", "看完一集，挺放松",
                      "安静待着，回血"],
        "tags": ("安静", "居家"),
    },
    {
        "id": "home_work", "label": "在家处理自己的事", "place_kind": "home",
        "zone": "home", "category": "work", "dur": (45, 100), "cost_cents": 0,
        "serves": {"order": 0.8}, "outdoor": False, "home": True,
        "needs": {"energy_min": 35},
        "why": ["有件事一直挂着，想今天办完", "想把下周的安排理一理",
                "趁现在状态还行，把正事做了"],
        "gains": {"joy": 3, "order_sense": 7, "energy": -7, "anger": -3},
        "gain_text": ["办完一件事，轻量了不少", "理清楚了，踏实",
                      "累是累，但事情往前推了"],
        "tags": ("正事",),
    },
]

#: 选项索引（id → option）
OPTIONS_BY_ID = {opt["id"]: opt for opt in ACTIVITY_OPTIONS}


# ---------------------------------------------------------------------------
# 意愿模型：状态 → 意愿（纯函数）
# ---------------------------------------------------------------------------

def _clamp(value, low=0.0, high=100.0) -> float:
    try:
        return max(low, min(high, float(value)))
    except (TypeError, ValueError):
        return low


def build_desires(ctx: dict, clock_min: int, state: Optional[dict] = None,
                  cash_cents: Optional[int] = None) -> dict:
    """把心情/精力/饱腹/天气/钱/昨日遗留折成 0~1 的意愿。

    意愿决定「想去」的强度，不决定「一定去」——一定去由硬约束兜底。
    """
    ctx = ctx or {}
    feel = dict((ctx.get("feel") or {}))
    if state:
        feel.update({key: state.get(key) for key in _STATE_KEYS
                     if state.get(key) is not None})
    health = ctx.get("health") or {}
    weather = ctx.get("weather") or {}
    yesterday = ctx.get("yesterday") or {}
    meta = ctx.get("meta") or {}
    good_weather = bool(ctx.get("good_weather", True))
    sick = bool(health.get("sick"))
    tired_yesterday = bool(yesterday.get("late_night"))

    joy = _clamp(feel.get("joy", 34))
    anger = _clamp(feel.get("anger", 34))
    sadness = _clamp(feel.get("sadness", 34))
    fear = _clamp(feel.get("fear", 34))
    love = _clamp(feel.get("love", 34))
    energy = _clamp(feel.get("energy", 65))
    satiety = _clamp(feel.get("hunger", 35))  # 沿用 FEEL 的 hunger 键＝饱腹度

    hour = clock_min // 60
    # 户外意愿：好天气加分；心情闷/气往外撒；累/病/坏天气减分；休息日更想出门
    outdoor = 0.30
    outdoor += 0.25 if good_weather else -0.35
    outdoor += 0.15 if (sadness >= 55 or anger >= 55) else 0.0
    outdoor += 0.10 if joy >= 60 else 0.0
    outdoor += 0.15 if meta.get("rest") else 0.0
    outdoor += 0.10 if energy >= 65 else -0.15
    outdoor -= 0.40 if sick else 0.0
    outdoor -= 0.15 if tired_yesterday else 0.0

    # 社交意愿：心情好/想人陪加分；害怕/低落想躲起来减分
    social = 0.25
    social += 0.20 if love >= 55 else 0.0
    social += 0.15 if joy >= 60 else 0.0
    social -= 0.15 if fear >= 55 else 0.0
    social -= 0.10 if sickness_or_pain(ctx) else 0.0

    #  comfort（想吃点好的/想被安慰）：情绪低落加分；钱少减分
    comfort = 0.30
    comfort += 0.25 if (sadness >= 55 or anger >= 55) else 0.0
    comfort += 0.10 if joy >= 65 else 0.0
    if cash_cents is not None:
        comfort += 0.10 if cash_cents >= 20000 else -0.20

    # 秩序/想把事情理顺：焦虑（fear/anger 高）时想收拾
    order = 0.20
    order += 0.20 if (fear >= 50 or anger >= 50) else 0.0
    order += 0.10 if meta.get("rest") else 0.0

    # 宅家休息意愿：累/病/熬夜/深夜
    rest_home = 0.15
    rest_home += 0.35 if energy <= 40 else 0.0
    rest_home += 0.30 if sick else 0.0
    rest_home += 0.20 if tired_yesterday else 0.0
    rest_home += 0.25 if hour >= 21 else 0.0

    # 饱腹意愿（饭点物理加压：到点且真饿才加压，吃撑了不硬塞）
    hunger_need = max(0.0, (70.0 - satiety) / 70.0)
    if satiety < 70:
        if _near_window(clock_min, LUNCH_WINDOW):
            hunger_need = max(hunger_need, 0.85)
        elif _near_window(clock_min, DINNER_WINDOW):
            hunger_need = max(hunger_need, 0.8)
        elif _near_window(clock_min, BREAKFAST_WINDOW):
            hunger_need = max(hunger_need, 0.6)
    if sick:
        hunger_need *= 0.5  # 生病没胃口

    return {
        "outdoor": round(min(1.0, max(0.0, outdoor)), 3),
        "social": round(min(1.0, max(0.0, social)), 3),
        "comfort": round(min(1.0, max(0.0, comfort)), 3),
        "order": round(min(1.0, max(0.0, order)), 3),
        "rest_home": round(min(1.0, max(0.0, rest_home)), 3),
        "hunger": round(min(1.0, max(0.0, hunger_need)), 3),
        "_satiety": satiety,
        "_energy": energy,
    }


def _near_window(clock_min: int, window) -> bool:
    start, end = window
    return start - 20 <= clock_min <= end + 20


def sickness_or_pain(ctx: dict) -> bool:
    health = (ctx or {}).get("health") or {}
    period = (ctx or {}).get("period") or {}
    try:
        pain = int(period.get("pain") or 0)
    except (TypeError, ValueError):
        pain = 0
    return bool(health.get("sick")) or pain >= 8


# ---------------------------------------------------------------------------
# 硬约束：只筛选项，不决定选择
# ---------------------------------------------------------------------------

def hard_constraints(ctx: dict, clock_min: int, desires: dict,
                     cash_cents: Optional[int] = None):
    """返回 (allowed_ids, forced_option_id_or_None)。

    allowed_ids：当前物理/社会条件下合法的选项（睡觉点、上班时段、生病、
    痛经、坏天气、没钱、精力不足都会筛）。forced：饱腹低于阈值且到了饭点，
    物理上必须吃——这时选项池被压到只剩餐食。
    """
    ctx = ctx or {}
    meta = ctx.get("meta") or {}
    health = ctx.get("health") or {}
    sick = bool(health.get("sick"))
    pain = 0
    try:
        pain = int((ctx.get("period") or {}).get("pain") or 0)
    except (TypeError, ValueError):
        pain = 0
    good_weather = bool(ctx.get("good_weather", True))
    energy = desires.get("_energy", 65)
    satiety = desires.get("_satiety", 50)

    allowed = []
    forced = None
    for opt in ACTIVITY_OPTIONS:
        oid = opt["id"]
        if sick or pain >= 8:
            # 生病/痛经：只留在家选项（身体不许出远门）
            if not opt.get("home"):
                continue
            if opt["category"] in ("play", "exercise", "social") and oid != "home_selfcare":
                continue
        if opt.get("outdoor") and not good_weather and not sick:
            continue  # 坏天气不去户外（生病卧床另算，上面已筛）
        needs = opt.get("needs") or {}
        if energy < float(needs.get("energy_min") or 0):
            continue  # 精力不够，做不动
        cost = opt.get("cost_cents") or 0
        if cash_cents is not None and cost > 0 and cash_cents < max(
                cost, int(needs.get("cash_min") or 0)):
            continue  # 钱不够
        allowed.append(oid)

    # 饭点物理强制：到饭点且饱腹很低 → 只剩餐食选项（人可以硬扛，日程不能不吃饭）
    in_meal_window = (_near_window(clock_min, LUNCH_WINDOW)
                      or _near_window(clock_min, DINNER_WINDOW)
                      or _near_window(clock_min, BREAKFAST_WINDOW))
    if in_meal_window and satiety < 45 and not sick and pain < 8:
        meals = [oid for oid in allowed
                 if OPTIONS_BY_ID[oid].get("meal") or OPTIONS_BY_ID[oid]["category"] == "meal"]
        # 工作日中午不在家吃饭（人在单位）：强制选项由调用方按 anchor 再筛
        if meals:
            forced = meals[0]
    return allowed, forced


# ---------------------------------------------------------------------------
# 决策：意愿 × 选项 → 加权抽（纯函数，rng 显式传入）
# ---------------------------------------------------------------------------

def option_weight(opt: dict, desires: dict, recent_ids=(),
                  home_boost: float = 1.0) -> float:
    """意愿对选项的加权：满足的意愿越强，抽中概率越高。

    ``home_boost``：宅家日给「在家」选项的整体加权（硬偏好，不是脚本——
    意愿强到一定程度、或动机引擎排在前面，她照样出门）。
    """
    weight = 1.0
    serves = opt.get("serves") or {}
    for dim, factor in serves.items():
        want = float(desires.get(dim, 0.5) or 0.5)
        weight *= (0.4 + 1.2 * want) ** float(factor or 0.0)
    if opt["id"] in recent_ids:
        weight *= 0.15  # 刚做过的事，今天不想连着做第二次
    if home_boost != 1.0 and opt.get("home"):
        weight *= float(home_boost)
    return max(0.001, weight)


def decide(options, desires: dict, allowed_ids, rng: random.Random,
           recent_ids=(), home_boost: float = 1.0) -> Optional[dict]:
    """在合法选项里按意愿加权抽一个。allowed 为空时返回 None（调用方兜底）。"""
    pool = [opt for opt in options if opt["id"] in set(allowed_ids)]
    if not pool:
        return None
    weights = [option_weight(opt, desires, recent_ids,
                             home_boost=home_boost) for opt in pool]
    idx = rng.choices(range(len(pool)), weights=weights, k=1)[0]
    return dict(pool[idx])


# ---------------------------------------------------------------------------
# 物理耗时：route_time 车程 × 交通方式（可注入 drive_fn，便于单测）
# ---------------------------------------------------------------------------

def same_place(a: str, b: str) -> bool:
    x, y = str(a or "").strip(), str(b or "").strip()
    if not x or not y:
        return True
    if x == y or x in y or y in x:
        return True
    for tail in ("门口", "附近", "楼下", "小区"):
        if x.endswith(tail):
            x = x[: -len(tail)]
        if y.endswith(tail):
            y = y[: -len(tail)]
    return bool(x and y) and (x == y or x in y or y in x)


def _mode_weather(ctx: dict) -> str:
    """从 ctx 取天气文本供 choose_mode 状态偏置（good_weather=False 记为 bad）。"""
    ctx = ctx or {}
    weather = ctx.get("weather")
    if isinstance(weather, dict):
        text = str(weather.get("text") or weather.get("tag") or "")
    else:
        text = str(ctx.get("weather_text") or weather or "")
    if not ctx.get("good_weather", True):
        text = (text + " bad") if text else "bad"
    return text


def choose_mode(distance_km: float, has_car: bool, rng: random.Random,
                energy: Optional[float] = None, weather: str = "") -> str:
    """按距离/有没有车/精力/天气选交通方式（她自己的自主决定，不是写死的）。

    v4.0 自主性：状态在极端处直接决定（可追溯、可测），中间地带保留 rng 概率
    （避免每次完全一样露馅）。无状态输入时退回原有 rng 行为（fail-open）。
      · 天气差 / 精力低 → 中长途更倾向地铁（少露天等待），短途不骑车（不淋雨不耗力）；
      · 精力好 + 天气好 → 短途愿意骑车兜风。
    """
    weather_bad = any(
        word in str(weather or "").lower()
        for word in ("雨", "雪", "rain", "snow", "storm", "雷", "bad")
    )
    try:
        energy_v = float(energy) if energy is not None else None
    except (TypeError, ValueError):
        energy_v = None
    low_energy = energy_v is not None and energy_v <= 30.0
    high_energy = energy_v is not None and energy_v >= 75.0
    avoid_exertion = weather_bad or low_energy

    if has_car and distance_km > 1.0:
        return "drive" if rng.random() < 0.7 else "taxi"
    if distance_km <= 1.2:
        return "walk"
    if distance_km <= 3.0:
        # 短途自主决定：精力好+天气好→骑车；天气差/精力低→步行（不淋雨不耗力）
        if high_energy and not weather_bad:
            return "bike"
        if avoid_exertion:
            return "walk"
        return "bike" if rng.random() < 0.4 else "walk"
    if distance_km <= 12.0:
        # 中长途：天气差/精力低→地铁（少露天等待）；否则 rng
        if avoid_exertion:
            return "subway"
        return "subway" if rng.random() < 0.5 else "bus"
    return "taxi" if not has_car else "drive"


def travel_minutes(origin: str, dest: str, mode: str, city: str = "",
                   drive_fn: Optional[Callable[..., Any]] = None):
    """两地之间真实耗时 → (minutes, km, source)。永不返回 0（除非同一处）。

    车程基准来自 route_time.drive_minutes（OSRM/缓存/估算）；查不到时按
    同城 18 分钟/异地 150 分钟兜底（与 route_time 同口径），再乘方式系数。
    """
    if same_place(origin, dest):
        return 0, 0.0, "same"
    minutes = km = None
    fn = drive_fn
    if fn is None:
        try:
            try:
                from .route_time import drive_minutes as fn  # type: ignore
            except ImportError:
                from route_time import drive_minutes as fn  # type: ignore
        except Exception:
            fn = None
    if fn is not None:
        try:
            got = fn(origin, dest, city=city)
            if got and float(got[0] or 0) > 0:
                minutes, km = float(got[0]), float(got[1] or 0)
        except Exception:
            minutes = km = None
    if minutes is None:
        # route_time 不可用/查不到：同城/异地兜底，绝不瞬移。
        # 同城判据：地名有共同前缀，或两个地名都带同一个城市名；
        # 判不实就按异地算（宁可高估车程，不可瞬移）。
        city_both = bool(city) and str(city) in str(origin) and str(city) in str(dest)
        same_city = _same_city_guess(origin, dest) or city_both
        minutes = 18.0 if same_city else 150.0
        km = 0.0
        source = "fallback_estimate"
    else:
        source = "route_time"
    factor = MODE_FACTORS.get(mode, 1.0)
    total = minutes * factor + MODE_WAIT.get(mode, 0)
    return max(3, int(round(total))), round(km, 1), source


def _same_city_guess(a: str, b: str) -> bool:
    # 兜底判断：两个地名都带同一个城市前缀就算同城（保守：不同城按长途）
    xa, xb = str(a or ""), str(b or "")
    for size in range(2, min(len(xa), len(xb)) + 1):
        if xa[:size] == xb[:size]:
            return size >= 2
    return False


# ---------------------------------------------------------------------------
# 过程展开：出发 → 路上 → 到达 → 做 → 收尾 → 回程（物理连续，不瞬移）
# ---------------------------------------------------------------------------

def _fmt(minute: int) -> str:
    minute = max(0, min(24 * 60, int(minute)))
    if minute >= 24 * 60:
        return "24:00"
    return "%02d:%02d" % (minute // 60, minute % 60)


def _seg(start: int, end: int, activity: str, place: str, zone: str,
         category: str, transit: str = "", detail: str = "",
         role: str = "", **extra) -> dict:
    row = {
        "start": _fmt(start), "end": _fmt(end),
        "start_min": int(start), "end_min": int(end),
        "activity": activity, "place": place, "zone": zone,
        "category": category, "transit": transit, "detail": detail,
        "role": role,
    }
    row.update(extra)
    return row


def place_for(opt: dict, ctx: dict, rng: random.Random) -> str:
    """选项 → 具体地点名（带城市/家的真实感，不是「某地」）。"""
    kind = opt.get("place_kind") or "city"
    city = str(ctx.get("city") or "").strip()
    home = str(ctx.get("home") or "家").strip() or "家"
    if kind == "home":
        return home
    if kind == "park":
        return ("观山湖公园" if "贵阳" in city or not city else city + "公园") \
            if rng.random() < 0.5 else (city + "滨河公园" if city else "滨江公园")
    if kind == "scenic":
        return (city + "湖边绿道") if city else "湖边绿道"
    if kind == "cafe":
        return "街角咖啡馆"
    if kind == "mall":
        return (city + "购物中心") if city else "购物中心"
    if kind == "restaurant":
        return "常去的那家私房菜"
    if kind == "street":
        return (city + "的超市") if city else "超市"
    if kind == "city":
        return (city + "书店") if city else "书店"
    return city or "城里"


def expand_process(opt: dict, start_min: int, origin: str, ctx: dict,
                   rng: random.Random, drive_fn=None,
                   deadline: Optional[int] = None,
                   place_override: str = "") -> dict:
    """把一次外出/在家的活动展开成物理连续的过程段。

    返回 {"segments": [...], "end_min": int, "travel_min": int, "mode": str,
          "km": float, "place": str, "travel_source": str}
    外出：准备 → 路上（真实车程×方式）→ 到达安顿 → 本体 → 收尾 → 回程 → 到家。
    在家：直接本体（+可选收尾），不产生通勤。
    ``place_override``：世界锚点的目的地（景区名等），优先于 place_kind 推导。
    ``deadline``：这一场必须在此之前收尾（留回程时间），防止活动玩到半夜。
    """
    city = str(ctx.get("city") or "").strip()
    home = str(ctx.get("home") or "家").strip() or "家"
    has_car = bool(ctx.get("car") or ctx.get("has_gift_car"))
    place = str(place_override or "").strip() or place_for(opt, ctx, rng)
    dur_lo, dur_hi = opt.get("dur") or (40, 80)
    dur = rng.randint(dur_lo, dur_hi)
    if deadline:
        # 物理规律：太晚会做不长（还要留回程和睡觉时间），本体时长按截止倒扣
        dur = max(20, min(dur, int(deadline) - int(start_min) - 40))
    settle_lo, settle_hi = SETTLE_RANGE
    wrap_lo, wrap_hi = WRAP_RANGE
    prep_lo, prep_hi = PREP_RANGE

    segments = []
    clock = int(start_min)

    if opt.get("home") or same_place(origin, place):
        # 在家活动：不产生通勤过程
        body_end = clock + dur
        segments.append(_seg(clock, body_end, opt["label"], place, opt["zone"],
                             opt["category"], role="做", detail=opt.get("why", [""])[0]))
        clock = body_end
        return {"segments": segments, "end_min": clock, "travel_min": 0,
                "mode": "", "km": 0.0, "place": place, "travel_source": "home"}

    # 1) 在家/原地点做准备（换衣服、出门）
    prep = rng.randint(prep_lo, prep_hi)
    segments.append(_seg(clock, clock + prep, "收拾了一下出门", origin,
                         "home" if same_place(origin, home) else "street",
                         "life", role="准备",
                         detail="换了衣服，检查了钥匙和手机"))
    clock += prep

    # 2) 去程：先拿真实车程（route_time 基准是开车分钟），再按距离选方式折算
    base_min, km, source = travel_minutes(origin, place, "drive", city,
                                          drive_fn=drive_fn)
    mode = choose_mode(max(km, 0.5), has_car, rng, weather=_mode_weather(ctx))
    mins = max(3, int(round(base_min * MODE_FACTORS.get(mode, 1.0)
                            + MODE_WAIT.get(mode, 0))))
    transit_text = {"walk": "走路去", "bike": "骑共享单车去", "bus": "坐公交去",
                    "subway": "坐地铁去", "taxi": "打车去", "drive": "开车去"}.get(mode, "去")
    if mins >= TRIP_SEGMENT_MIN:
        detail = "%s → %s" % (origin, place)
        if km:
            detail += "，约 %.0f 公里" % km
        detail += "，%s约 %d 分钟" % (mode_label(mode), mins)
        segments.append(_seg(clock, clock + mins, "%s，路上花了些时间" % transit_text,
                             "路上", "road", "commute", transit=mode,
                             vehicle=str(ctx.get("car") or "") if mode in ("drive", "taxi") else "",
                             detail=detail, role="去程"))
        clock += mins
    # 车程太短（<12 分钟）不单独占格：人已经在路上了，下一段直接是到达

    # 3) 到达安顿
    settle = rng.randint(settle_lo, settle_hi)
    segments.append(_seg(clock, clock + settle, "到了，先安顿一下", place,
                         opt["zone"], "life", role="到达",
                         detail="找了位置/放了东西"))
    clock += settle

    # 4) 本体：她在这里做的事
    segments.append(_seg(clock, clock + dur, opt["label"], place, opt["zone"],
                         opt["category"], role="做",
                         detail=(opt.get("gain_text") or [""])[0]))
    clock += dur

    # 5) 收尾
    wrap = rng.randint(wrap_lo, wrap_hi)
    segments.append(_seg(clock, clock + wrap, "收拾了一下，准备走", place,
                         opt["zone"], "life", role="收尾"))
    clock += wrap

    # 6) 回程：又是真实车程（同一套路：车程基准 × 方式系数）
    back_base, back_km, _back_src = travel_minutes(place, home, "drive", city,
                                                   drive_fn=drive_fn)
    back_mode = choose_mode(max(back_km, 0.5), has_car, rng, weather=_mode_weather(ctx))
    back_mins = max(3, int(round(back_base * MODE_FACTORS.get(back_mode, 1.0)
                                 + MODE_WAIT.get(back_mode, 0))))
    if back_mins >= TRIP_SEGMENT_MIN:
        back_text = {"walk": "走回来", "bike": "骑回去", "bus": "坐公交回",
                     "subway": "坐地铁回", "taxi": "打车回", "drive": "开车回"}.get(back_mode, "回")
        detail = "%s → %s，约 %d 分钟" % (place, home, back_mins)
        segments.append(_seg(clock, clock + back_mins, "%s，回程" % back_text,
                             "路上", "road", "commute", transit=back_mode,
                             vehicle=str(ctx.get("car") or "") if back_mode in ("drive", "taxi") else "",
                             detail=detail, role="回程"))
        clock += back_mins

    # 7) 到家缓冲
    segments.append(_seg(clock, clock + 8, "到家了，缓了一口气", home, "home",
                         "rest", role="到家缓冲", detail="换了鞋，喝了杯水"))
    clock += 8

    return {"segments": segments, "end_min": clock, "travel_min": mins,
            "mode": mode, "km": km, "place": place, "travel_source": source}


def mode_label(mode: str) -> str:
    return {"walk": "步行", "bike": "骑行", "bus": "公交", "subway": "地铁",
            "taxi": "打车", "drive": "开车"}.get(mode, mode or "出行")


# ---------------------------------------------------------------------------
# 因果：why → what → gain，gain 折回状态影响下一场
# ---------------------------------------------------------------------------

def apply_gains(state: dict, gains: dict) -> dict:
    """把一场活动的获得折回状态（0~100 截断），供下一场决策使用。"""
    out = dict(state or {})
    for key, delta in (gains or {}).items():
        if key in _STATE_KEYS:
            out[key] = _clamp(out.get(key, 34.0) + float(delta or 0))
        elif key == "energy":
            out["energy"] = _clamp(out.get("energy", 65.0) + float(delta or 0))
    return out


def gain_text(gains: dict, rng: Optional[random.Random] = None) -> str:
    """把 gain 字典渲染成一句人话（时间线/平台 payload 用）。"""
    parts = []
    for key, delta in (gains or {}).items():
        if key == "order_sense":
            parts.append("把日子理顺了一点")
            continue
        label = FEEL_LABEL.get(key, key)
        if not delta:
            continue
        parts.append("%s%+d" % (label, int(delta)))
    return "、".join(parts) if parts else "没什么特别的收获"


def desire_phrase(opt: dict, desires: dict, ctx: dict) -> str:
    """这个选项满足的主导意愿 → 一句环境/状态短语（和选项对得上才写）。"""
    serves = opt.get("serves") or {}
    if "outdoor" in serves and float(desires.get("outdoor", 0) or 0) >= 0.5:
        return "天气不错，正适合出去" if ctx.get("good_weather") else ""
    if "hunger" in serves and float(desires.get("hunger", 0) or 0) >= 0.6:
        return "有点饿了，得吃点东西"
    if "social" in serves and float(desires.get("social", 0) or 0) >= 0.5:
        return "想见见人、说说话"
    if "rest_home" in serves and float(desires.get("rest_home", 0) or 0) >= 0.5:
        return "有点累，想歇着"
    if "comfort" in serves and float(desires.get("comfort", 0) or 0) >= 0.55:
        return "想对自己好一点"
    if "order" in serves and float(desires.get("order", 0) or 0) >= 0.45:
        return "想把事情理顺一点"
    return ""


def why_for(opt: dict, desires: dict, prev_node: Optional[dict], ctx: dict,
            rng: random.Random) -> str:
    """为什么去/做这件事：上一场的结果 + 选项自己的动机 + 主导意愿，拼成人话。"""
    clauses = []
    if prev_node:
        prev_gains = prev_node.get("gain") or {}
        prev_text = prev_node.get("gain_text") or ""
        if any(v > 0 for k, v in prev_gains.items() if k in ("joy", "love", "surprise")):
            clauses.append("上一场「%s」之后人松快了，想接着安排" % (
                prev_node.get("what") or "刚才"))
        elif any(v < 0 for k, v in prev_gains.items() if k in ("anger", "sadness", "fear")):
            clauses.append("上一场没缓过来，想换换状态")
        elif prev_text:
            clauses.append("接上刚才的状态")
    pool = opt.get("why") or []
    if pool:
        clauses.append(rng.choice(pool))
    else:
        clauses.append("看心情想安排点什么")
    phrase = desire_phrase(opt, desires, ctx)
    if phrase:
        clauses.append(phrase)
    return "，".join(clauses)


def cause_text(prev_node: Optional[dict], opt: dict) -> str:
    """上一场 → 这一场的因果承接（时间线里的 cause 字段）。"""
    if not prev_node:
        return "一天开始，无前置"
    prev_what = prev_node.get("what") or "上一场"
    gains = prev_node.get("gain") or {}
    mood_shift = []
    if (gains.get("joy") or 0) > 0:
        mood_shift.append("心情变好")
    if (gains.get("energy") or 0) < 0:
        mood_shift.append("体力消耗")
    if (gains.get("love") or 0) > 0:
        mood_shift.append("关系拉近")
    shift = "、".join(mood_shift) if mood_shift else "状态持平"
    return "因为上一场「%s」（%s），所以接着安排「%s」" % (prev_what, shift, opt.get("label"))


def gain_for(opt: dict, state: dict, rng: random.Random) -> dict:
    """基础获得 + 状态微调（累的时候运动更费、心情差时安慰更有效）。"""
    gains = dict(opt.get("gains") or {})
    energy = float(state.get("energy", 65) or 65)
    if (gains.get("energy") or 0) < 0 and energy < 45:
        gains["energy"] = gains["energy"] - 3  # 低精力时更累
    if (gains.get("joy") or 0) > 0 and float(state.get("sadness", 34) or 34) >= 55:
        gains["joy"] = gains["joy"] + 2  # 低落时一点开心更珍贵
    return gains


# ---------------------------------------------------------------------------
# 动机引擎接入（2026-12-06 Agent 10 补充）：兴趣+需求+情绪+精力+环境+过去 → 意愿
# ---------------------------------------------------------------------------
# 随机加权抽（decide）→ 改调 amo_core/motivation_client.rank_intentions(state)：
# 动机引擎返回排序意愿列表（每个带 evidence + plan_change_reason），意愿按序映射
# 到活动选项；资金/距离/营业等约束由 plan_change_reason 解释「计划为什么这样改」。
# fail-open：client 不可达/报错/返回不可用 → 回退现有随机加权，绝不阻断日程。

#: 意愿文本 → 选项关键词（动机引擎的词表没对齐时靠这个映射；命中数即得分）
INTENT_KEYWORDS = {
    "park_stroll": ("公园", "散步", "走走", "透气", "户外", "走路", "遛",
                    "看看", "出门", "出去"),
    "lakeside_ride": ("骑车", "骑行", "单车", "湖边", "绿道", "兜风"),
    "cafe_sit": ("咖啡", "坐坐", "下午茶", "换环境", "咖啡馆", "喝点", "喝点东西"),
    "mall_walk": ("商场", "逛街", "购物", "买东", "逛店", "新店"),
    "friend_meet": ("朋友", "约", "聚", "见人", "社交", "聊天", "请客",
                    "说话", "说说", "陪着", "哄"),
    "bookshop": ("书店", "新书", "翻书", "买书"),
    "market_run": ("超市", "买菜", "菜市场", "补货", "采购"),
    "home_cook": ("做饭", "做菜", "厨房", "自己做", "研究吃"),
    "home_tidy": ("收拾", "整理", "打扫", "家务"),
    "home_rest": ("休息", "歇", "躺着", "窝着", "回血", "放松",
                  "在家", "家里", "待着", "静静", "安慰", "一个人", "没什么"),
    "home_selfcare": ("泡澡", "面膜", "护理", "洗澡", "护肤"),
    "home_read": ("看剧", "追剧", "影音", "电影", "看会儿剧"),
    "home_work": ("干活", "处理事", "正事", "文件", "报表", "办公"),
}

#: 意愿维度提示 → 选项 served 维度（动机引擎给 type/dims 时用）
INTENT_DIM_HINT = {
    "outdoor": "outdoor", "exercise": "outdoor", "walk": "outdoor",
    "social": "social", "friend": "social", "meet": "social",
    "comfort": "comfort", "treat": "comfort", "eat_out": "comfort",
    "order": "order", "tidy": "order", "work": "order",
    "rest": "rest_home", "relax": "rest_home", "sleep": "rest_home",
    "hunger": "hunger", "meal": "hunger", "food": "hunger",
    # 动机引擎（amo_data.motivation）的意愿 kind → served 维度
    "stay_home": "rest_home", "cool_down": "rest_home", "idle": "rest_home",
    "go_out": "outdoor", "visit": "outdoor", "visit_new_shop": "outdoor",
    "return_to": "outdoor", "talk": "social", "want_company": "social",
    "eat": "hunger", "drink": "comfort",
}


def _intention_text(intent) -> str:
    """意愿条目 → 可匹配的文本（dict 取常见字段，str 原样）。"""
    if isinstance(intent, str):
        return intent
    if isinstance(intent, dict):
        parts = []
        for key in ("id", "intention", "name", "label", "title", "what",
                    "text", "desc", "reason", "summary"):
            value = intent.get(key)
            if isinstance(value, str) and value.strip():
                parts.append(value)
        for key in ("tags", "keywords"):
            value = intent.get(key)
            if isinstance(value, (list, tuple)):
                parts.extend(str(x) for x in value if x)
        return " ".join(parts)
    return str(intent or "")


def match_option_for_intent(intent, allowed_ids=()) -> Optional[dict]:
    """一条意愿 → 最匹配的活动选项（关键词命中数；0 命中算匹配不上）。

    allowed_ids 为空时不筛；有值时只在合法选项里匹配（硬约束先于动机）。
    """
    text = _intention_text(intent)
    if not text:
        return None
    allowed = set(allowed_ids or ())
    best, best_score = None, 0
    for opt in ACTIVITY_OPTIONS:
        # allowed 有值时只在合法选项里匹配（硬约束先于动机）；匹配不上
        # 返回 None，由调用方看下一条意愿/回退随机，绝不放出被约束筛掉的选项
        if allowed and opt["id"] not in allowed:
            continue
        # 选项 id 直接同名（动机引擎和选项池对齐时最稳）
        if opt["id"] in text:
            return dict(opt)
        score = sum(1 for word in INTENT_KEYWORDS.get(opt["id"], ())
                    if word in text)
        # 维度提示（动机引擎给 type/dims/category 时）：满足该维度的选项加分
        if isinstance(intent, dict):
            for key in ("type", "dims", "category", "kind"):
                value = intent.get(key)
                for raw in (value if isinstance(value, (list, tuple)) else [value]):
                    dim = INTENT_DIM_HINT.get(str(raw or "").strip().lower())
                    if dim and dim in (opt.get("serves") or {}):
                        score += 1
        if score > best_score:
            best, best_score = opt, score
    return dict(best) if best and best_score > 0 else None


def _motivation_state(ctx: dict, clock_min: int, state: Optional[dict],
                      cash_cents: Optional[int], recent_ids=()) -> dict:
    """把当前状态折成动机引擎的输入（接口约定：dict，字段名按 lead 口径）。"""
    ctx = ctx or {}
    feel = ctx.get("feel") or {}
    weather = ctx.get("weather") or {}
    state = state or {}
    # 过去经历/兴趣：ctx 里带就透传给动机引擎（v4.0「过去经历」驱动），不带留空
    interests = ctx.get("interests")
    past = (ctx.get("past_experiences") or ctx.get("past")
            or ctx.get("recent_experiences"))
    yesterday_unresolved = (ctx.get("yesterday_unresolved")
                            or ctx.get("unresolved_intentions"))
    return {
        "day": ctx.get("day"),
        "hour": int(clock_min) // 60,
        "minute": int(clock_min),
        "mood": {key: feel.get(key) for key in ("joy", "anger", "sadness",
                                                "fear", "love", "surprise")},
        "energy": state.get("energy", feel.get("energy")),
        "hunger": state.get("hunger", feel.get("hunger")),
        "satiety": state.get("hunger", feel.get("hunger")),
        "weather": weather.get("tag") or weather.get("text") or "",
        "good_weather": bool(ctx.get("good_weather", True)),
        "cash_cents": cash_cents,
        "rest_day": bool((ctx.get("meta") or {}).get("rest")),
        "sick": bool((ctx.get("health") or {}).get("sick")),
        "city": ctx.get("city"),
        "home": ctx.get("home"),
        "workplace": ctx.get("workplace"),
        "recent": list(recent_ids or []),
        "interests": interests if isinstance(interests, list) and interests else None,
        "past": past if isinstance(past, list) and past else None,
        "yesterday_unresolved": (yesterday_unresolved
                                 if isinstance(yesterday_unresolved, list)
                                 and yesterday_unresolved else None),
    }


def load_motivation_client():
    """找到 amo_core/motivation_client（包内/绝对/裸名三种加载方式都试）。"""
    client = None
    try:
        from . import motivation_client as client  # type: ignore
    except ImportError:
        client = None
    if client is None:
        try:
            from amo_core import motivation_client as client  # type: ignore
        except Exception:
            client = None
    if client is None:
        try:
            import motivation_client as client  # type: ignore
        except Exception:
            client = None
    fn = getattr(client, "rank_intentions", None)
    return fn if callable(fn) else None


def rank_intentions_safe(mstate: dict, client_fn=None) -> Optional[list]:
    """调 rank_intentions(state)；client/路由不可达、报错、返回不可用 → None。"""
    fn = client_fn
    if fn is None:
        fn = load_motivation_client()
    if fn is None:
        return None
    try:
        got = fn(mstate)
    except Exception:
        return None  # fail-open：动机引擎挂了不阻断日程
    if not isinstance(got, (list, tuple)) or not got:
        return None
    return [x for x in got if x is not None] or None


def decide_by_motivation(ctx: dict, clock_min: int, state: Optional[dict],
                         cash_cents: Optional[int], recent_ids,
                         allowed_ids, client_fn=None):
    """动机排序意愿 → 第一个能映射到合法选项的意愿。

    返回 (opt, evidence, plan_change_reason)；动机不可达/映射不上返回 None，
    调用方回退随机加权（decide）。
    """
    intentions = rank_intentions_safe(
        _motivation_state(ctx, clock_min, state, cash_cents, recent_ids),
        client_fn=client_fn)
    if not intentions:
        return None
    for intent in intentions:
        opt = match_option_for_intent(intent, allowed_ids)
        if opt is None:
            continue
        evidence = plan_reason = ""
        if isinstance(intent, dict):
            raw_evidence = intent.get("evidence")
            if raw_evidence:
                try:
                    import json as _json
                    evidence = _json.dumps(raw_evidence, ensure_ascii=False,
                                           default=str)[:500]
                except Exception:
                    evidence = str(raw_evidence)[:500]
            plan_reason = str(intent.get("plan_change_reason") or "").strip()
        return opt, evidence, plan_reason
    return None


def carry_forward_unresolved(payload: dict, limit: int = 3) -> list:
    """昨天→今天连续性：取出昨天「计划未发生」的意愿，供今天承接。

    ``payload`` 为 build_day_timeline 的返回（含 ``unresolved_intentions``：
    overflow 取消 / 动机回退等「有计划但没发生」的记录）。返回至多 limit 条
    ``{label, reason, kind}``；调用方可把它塞进今天的
    ``ctx["yesterday_unresolved"]``，让今天的动机/日程记得昨天没做成什么
    （数字生命基础感：昨天→今天→明天一致，不是每天从零开始）。
    """
    payload = payload if isinstance(payload, dict) else {}
    unresolved = payload.get("unresolved_intentions")
    if not isinstance(unresolved, list):
        return []
    carried: list = []
    for item in unresolved:
        if not isinstance(item, dict):
            continue
        carried.append({
            "label": item.get("label"),
            "reason": item.get("reason"),
            "kind": item.get("kind"),
        })
        if len(carried) >= max(1, int(limit)):
            break
    return carried


# ---------------------------------------------------------------------------
# 世界锚点（2026-12-06 Agent 10）：景区/玩水/长假计划/朋友聚餐
# ---------------------------------------------------------------------------
# 用户口径：「不要写死、让她自己想干什么就干什么」——但今天确实要发生的事
# （天公作美的景区之行、朋友约的晚饭）不是「写死的脚本」，是外部事实/承诺。
# 锚点之外的时间（尤其晚上）仍由她按动机/情绪/状态自主决定。
# 宅家日不去景区/玩水（与旧骨架同口径：宅家意愿优先）。

def build_anchors(ctx: dict, day_id: str = "") -> tuple:
    """→ (白天锚, 晚上锚)；没有锚返回 (None, None)。"""
    ctx = ctx or {}
    day_anchor = None
    evening_anchor = None
    homebody = (day_id == "homebody")
    if not homebody:
        scenic = ctx.get("scenic") or {}
        swim = ctx.get("swim") or {}
        holiday = ctx.get("holiday_plan") or {}
        if scenic.get("name"):
            day_anchor = {
                "id": "anchor_scenic",
                "label": "去%s逛一圈" % str(scenic.get("name")),
                "place": str(scenic.get("name")),
                "zone": "scenic", "category": "play",
                "dur": (150, 240), "cost_cents": 0,
                "why": [str(scenic.get("why") or "天气不错，想出去走走")],
                "gains": {"joy": 12, "energy": -12, "surprise": 5, "hunger": -8},
                "gain_text": ["逛了一整天，累但特别满足", "走了很多路，心情敞亮了"],
                "source": "anchor:scenic",
            }
        elif swim:
            day_anchor = {
                "id": "anchor_swim",
                "label": str(swim.get("activity") or "去玩水"),
                "place": str(swim.get("place") or swim.get("spot") or "泳池"),
                "zone": "scenic", "category": "play",
                "dur": (120, 200), "cost_cents": 0,
                "why": [str(swim.get("why") or "天气挺热，想去玩水")],
                "gains": {"joy": 10, "energy": -10, "surprise": 4, "hunger": -8},
                "gain_text": ["玩水玩到没力气，但超开心", "泡在水里，暑气全消了"],
                "source": "anchor:swim",
            }
        elif holiday.get("kind"):
            kind = str(holiday.get("kind"))
            labels = {"beach": "去海边玩一天", "shopping": "去商场购物",
                      "amusement": "去游乐园玩", "scenic": "去景区逛逛"}
            label = labels.get(kind, "出去玩")
            day_anchor = {
                "id": "anchor_holiday",
                "label": label,
                "place": str(holiday.get("place") or holiday.get("name") or "景区"),
                "zone": "scenic", "category": "play",
                "dur": (150, 240), "cost_cents": 0,
                "why": ["今天的计划：%s" % label],
                "gains": {"joy": 10, "energy": -10, "surprise": 4, "hunger": -6},
                "gain_text": ["按计划玩了一天，累但值得", "玩透了，心情很好"],
                "source": "anchor:holiday",
            }
    # 朋友聚餐：休息日晚上的承诺（与旧骨架同口径，工作日不排）
    event = ctx.get("event") or {}
    if (str(event.get("kind") or "") == "friend_dinner"
            and (ctx.get("meta") or {}).get("rest")):
        evening_anchor = {
            "id": "anchor_friend_dinner",
            "label": "和朋友吃饭",
            "place": "常去的那家私房菜",
            "zone": "restaurant", "category": "social",
            "dur": (70, 130), "cost_cents": 12000,
            "why": [str(event.get("note") or "朋友说好久没见了，晚上一起吃饭")],
            "gains": {"joy": 12, "love": 8, "surprise": 4, "energy": -4,
                      "hunger": 22},
            "gain_text": ["聊完痛快多了，朋友还是好用", "吃了很久，话也说了够"],
            "source": "anchor:friend_dinner",
        }
    return day_anchor, evening_anchor


# ---------------------------------------------------------------------------
# 主入口：构建一天的因果时间线
# ---------------------------------------------------------------------------

def build_day_timeline(ctx: dict, cash_cents: Optional[int] = None,
                       drive_fn=None, motivation_client=None,
                       db=None) -> Optional[dict]:
    """她一天的因果时间线：去固定化决策 + 物理耗时 + why/what/gain 链。

    返回 None 表示「这天不适合因果模拟」（生病/痛经/加班/出差），调用方
    回退旧骨架。景区/玩水/长假计划/朋友聚餐作为「世界锚点」进日程
    （白天锚/晚上锚），锚之外由她自己决定。正常工作日/休息日返回：

    {
      "day": "2026-12-06",
      "items": [ ...日程细格（与旧骨架同构，可直接进 _hourly_schedule）... ],
      "timeline": [ {id, seq, start, end, place, what, why, gain, gain_text,
                     cause, prev_id, source, chain, mode, travel_min} ... ],
      "chains": [ {"id":..., "node_ids": [...], "summary": ...} ],
      "state": 折完 gains 之后的最终状态,
      "decisions": [ 每次决策的意愿快照（source 溯源） ],
    }
    """
    ctx = ctx or {}
    # 未竟意愿承接（昨天→今天）：ctx 没带就从本地 kv 读昨天「计划未发生」的清单，
    # 交给动机引擎做 continuity 承接（数字生命：昨天→今天一致，不是每天从零开始）。
    if not ctx.get("yesterday_unresolved") and db is not None:
        try:
            carried = load_yesterday_unresolved(db, ctx.get("day"))
            if carried:
                ctx = dict(ctx)
                ctx["yesterday_unresolved"] = carried
        except Exception:
            pass
    if sickness_or_pain(ctx):
        return None
    event = ctx.get("event") or {}
    if str(event.get("kind") or "none") in ("business_trip", "overtime"):
        return None
    # 2026-12-06（Agent 10）：景区/玩水/长假计划不再让因果模拟整个让位——
    # 它们作为「世界锚点」进日程（白天锚/晚上锚），锚之外仍由她自己决定。
    # （以前这里 return None → 整日落回旧固定骨架，晚上全是写死的脚本。）

    meta = ctx.get("meta") or {}
    day_id = str(((ctx.get("day_type") or {}).get("id")) or "")
    rest_day = bool(meta.get("rest"))
    if not rest_day and day_id in ("restday", "outing", "homebody"):
        day_id = "workday"
    elif rest_day and day_id in ("workday", "overtime", "slacking"):
        day_id = "restday"
    is_workday = day_id == "workday" and not rest_day
    # 世界锚点（景区/玩水/长假计划=白天锚；朋友聚餐=晚上锚）：
    # 锚是「今天确实要发生的事」，锚之外仍由她自己决定（去固定化不变）。
    day_anchor, evening_anchor = build_anchors(ctx, day_id)

    day = str(ctx.get("day") or "")
    seed = str(ctx.get("seed") or day)
    rng = random.Random("%s|causal|%s" % (day, seed))

    home = str(ctx.get("home") or "家").strip() or "家"
    workplace = str(ctx.get("workplace") or "公司").strip() or "公司"
    city = str(ctx.get("city") or "").strip()
    feel = ctx.get("feel") or {}

    state = {key: float(feel.get(key, 34)) for key in _STATE_KEYS}
    state["energy"] = float(feel.get("energy", 65))
    state["hunger"] = float(feel.get("hunger", 35))
    yesterday = ctx.get("yesterday") or {}
    if yesterday.get("late_night"):
        state["energy"] = _clamp(state["energy"] - 15)

    items: list = []
    timeline: list = []
    decisions: list = []
    prev_node: Optional[dict] = None
    seq = 0

    def add_node(what: str, why: str, start: int, end: int, place: str,
                 gains: dict, gtext: str, source: str, mode: str = "",
                 travel_min: int = 0) -> dict:
        nonlocal seq, prev_node
        seq += 1
        node = {
            "id": "n%d" % seq, "seq": seq,
            "start": _fmt(start), "end": _fmt(end),
            "start_min": int(start), "end_min": int(end),
            "place": place, "what": what, "why": why,
            "gain": gains, "gain_text": gtext,
            "cause": cause_text(prev_node, {"label": what}),
            "prev_id": prev_node["id"] if prev_node else None,
            "source": source, "chain": "chain-%s" % (day or "today"),
            "mode": mode, "travel_min": int(travel_min or 0),
        }
        timeline.append(node)
        prev_node = node
        return node

    def add_item(seg: dict, node: dict):
        row = dict(seg)
        row["node_id"] = node.get("id") or ""
        row["chain"] = node.get("chain") or ""
        row["why"] = node.get("why") or ""
        row["gain_text"] = node.get("gain_text") or ""
        items.append(row)

    clock = WAKE_LATE if yesterday.get("late_night") else WAKE_DEFAULT
    if sickness_or_pain(ctx):
        clock = 9 * 60

    # --- 0:00 → 起床：睡觉（物理规律：夜里必须睡） ---
    segments: list = []
    sleep_start = 0
    wake_min = clock
    night_seg = _seg(sleep_start, wake_min, "睡觉", home, "home", "sleep",
                     role="睡眠")
    segments.append(night_seg)
    night_node = add_node("睡觉（夜里）", "一天的开始：夜里在睡觉，这是物理规律",
                          sleep_start, wake_min, home, {"energy": 20},
                          "睡到了自然醒", "physical:sleep", mode="", travel_min=0)
    add_item(night_seg, night_node)
    state = apply_gains(state, {"energy": 18, "joy": 2})

    # --- 起床洗漱 + 早餐 ---
    prep = rng.randint(15, 30)
    segments.append(_seg(wake_min, wake_min + prep, "起床洗漱", home, "home",
                         "life", role="准备", detail="洗了脸，整理了下头发"))
    wake_node = add_node("起床洗漱", "睡醒了，得起床了", wake_min, wake_min + prep,
                         home, {"energy": 3}, "清醒了一点", "physical:wake")
    for seg in segments[-1:]:
        add_item(seg, wake_node)
    clock = wake_min + prep

    # 早餐（饭点物理强制）
    breakfast_eaten = False
    lunch_eaten = False
    desires0 = build_desires(ctx, clock, state, cash_cents)
    if desires0["hunger"] >= 0.5:
        breakfast = _seg(clock, clock + rng.randint(20, 35), "吃了早饭", home,
                         "home", "meal", role="做", detail="家里准备了早饭")
        segments.append(breakfast)
        bnode = add_node("吃早饭", "到早饭时间了，身体需要能量", clock,
                         clock + 30, home, {"hunger": 25, "joy": 3},
                         "肚子饱了，一上午有着落", "physical:meal")
        add_item(breakfast, bnode)
        clock += 30
        state = apply_gains(state, {"hunger": 25, "joy": 3})
        breakfast_eaten = True

    # --- 工作日的上午通勤：9 点要到人，出发时间按真实车程排（起晚就迟到，不瞬移） ---
    if is_workday:
        out_base, out_km, out_src = travel_minutes(home, workplace, "drive", city,
                                                   drive_fn=drive_fn)
        mode = choose_mode(max(out_km, 0.5), bool(ctx.get("car")), rng,
                           energy=state.get("energy"), weather=_mode_weather(ctx))
        out_min = max(3, int(round(out_base * MODE_FACTORS.get(mode, 1.0)
                                   + MODE_WAIT.get(mode, 0))))
        settle = rng.randint(*SETTLE_RANGE)
        # 物理因果：几点出门 = 9 点 − 真实车程 − 安顿；起得晚就迟到，绝不瞬移
        # 出门准备
        prep2 = rng.randint(*PREP_RANGE)
        seg_prep = _seg(clock, clock + prep2, "收拾准备出门上班", home, "home",
                        "life", role="准备", detail="换了通勤的衣服，拿了包")
        segments.append(seg_prep)
        add_item(seg_prep, add_node("收拾准备上班", "得出门上班，9 点要到单位",
                                    clock, clock + prep2, home,
                                    {"energy": -2}, "出门了", "physical:work"))
        clock += prep2
        # 去程（车程与方式已在上面算好）
        seg_go = _seg(clock, clock + out_min, "去公司，路上", "路上", "road",
                      "commute", transit=mode,
                      vehicle=str(ctx.get("car") or "") if mode in ("drive", "taxi") else "",
                      detail="%s → %s，%s约 %d 分钟%s" % (
                          home, workplace, mode_label(mode), out_min,
                          "，约 %.0f 公里" % out_km if out_km else ""),
                      role="去程")
        segments.append(seg_go)
        gnode = add_node("通勤去公司", "要上班，得赶在 9 点前到单位", clock,
                         clock + out_min, "路上", {"energy": -3},
                         "到了，先缓口气", "physical:commute:" + out_src,
                         mode=mode, travel_min=out_min)
        add_item(seg_go, gnode)
        clock += out_min
        # 到达安顿
        seg_settle = _seg(clock, clock + settle, "到公司，坐下缓了缓", workplace,
                          "office", "work", role="到达", detail="泡了杯咖啡")
        segments.append(seg_settle)
        add_item(seg_settle, add_node("到公司安顿", "到了单位，先坐下进入状态",
                                      clock, clock + settle, workplace,
                                      {"energy": 2}, "进入工作状态",
                                      "physical:arrival"))
        clock += settle

        # --- 上午工作 9:00-12:00（人在单位是硬约束；做什么仍有波动） ---
        work_end_am = min(LUNCH_WINDOW[0], WORK_END)
        if clock < work_end_am:
            seg_work = _seg(clock, work_end_am, "在工位上忙上午的活", workplace,
                            "office", "work", role="做",
                            detail="手头的事一件接一件")
            segments.append(seg_work)
            wnode = add_node("上午上班", "工作日白天在单位，这是社会约束",
                             clock, work_end_am, workplace,
                             {"energy": -8, "joy": -1, "order_sense": 4},
                             "上午的事推进了一些", "physical:workday")
            add_item(seg_work, wnode)
            clock = work_end_am
            state = apply_gains(state, {"energy": -8, "joy": -1})

        # --- 午饭：她决定去哪吃（食堂 vs 附近小馆） ---
        lunch_opts = [
            {"id": "lunch_canteen", "label": "在公司食堂吃午饭", "place": workplace,
             "zone": "office", "category": "meal", "dur": (25, 40),
             "cost_cents": 0, "home": True, "meal": True,
             "serves": {"hunger": 1.0}, "outdoor": False,
             "why": ["中午在食堂随便吃点", "不想跑远，食堂快"],
             "gains": {"hunger": 28, "joy": 2},
             "gain_text": ["吃了午饭，下午有劲了"], "tags": ("餐食",)},
            {"id": "lunch_out", "label": "去公司附近小馆吃", "place": "公司附近的小馆",
             "zone": "restaurant", "category": "meal", "dur": (35, 55),
             "cost_cents": 2500, "home": False, "meal": True,
             "serves": {"hunger": 0.8, "comfort": 0.6}, "outdoor": False,
             "needs": {"cash_min": 2500},
             "why": ["想换换口味，去外面吃", "食堂吃腻了，想去小馆"],
             "gains": {"hunger": 30, "joy": 6, "energy": -2},
             "gain_text": ["外面吃着更好，心情好了点"], "tags": ("餐食", "享受")},
        ]
        lunch_desires = build_desires(ctx, clock, state, cash_cents)
        allowed_lunch, _ = hard_constraints(ctx, clock, lunch_desires, cash_cents)
        # 人在单位：午饭选项不受「在家」约束，但受钱约束
        pick = None
        if cash_cents is not None and cash_cents < 2500:
            pick = lunch_opts[0]
        else:
            pick = decide(lunch_opts, lunch_desires,
                          [o["id"] for o in lunch_opts], rng)
        if pick is None:
            pick = lunch_opts[0]
        lstart0 = clock
        lstart = clock
        walk_seg = None
        if pick["zone"] != "office":
            # 不在单位吃：先走去公司附近（短途也要有过程，不瞬移）
            walk = rng.randint(8, 15)
            walk_seg = _seg(lstart, lstart + walk, "走去公司附近吃饭", "路上",
                            "road", "commute", transit="walk", role="去程",
                            detail="就在公司附近，走几步就到")
            segments.append(walk_seg)
            lstart += walk
        ldur = rng.randint(*(pick.get("dur") or (30, 45)))
        lnode = add_node(pick["label"], "到午饭时间了，得吃饭；去哪吃由她自己定",
                         lstart0, lstart + ldur, pick["place"],
                         pick.get("gains") or {}, pick["gain_text"][0],
                         "desire:meal")
        if walk_seg is not None:
            add_item(walk_seg, lnode)
        seg_lunch = _seg(lstart, lstart + ldur, pick["label"], pick["place"],
                         pick["zone"], pick["category"], role="做",
                         detail="吃了午饭")
        segments.append(seg_lunch)
        add_item(seg_lunch, lnode)
        clock = lstart + ldur
        state = apply_gains(state, pick.get("gains") or {})
        lunch_eaten = True
        if pick["cost_cents"] and cash_cents is not None:
            cash_cents -= pick["cost_cents"]

        # --- 下午工作 13:30-18:00 ---
        pm_start = max(clock, LUNCH_WINDOW[1] - 60)
        if pm_start < WORK_END:
            seg_pm = _seg(pm_start, WORK_END, "在工位上忙下午的活", workplace,
                          "office", "work", role="做", detail="下午的事接着推")
            segments.append(seg_pm)
            add_item(seg_pm, add_node("下午上班", "班还没下，继续", pm_start,
                                      WORK_END, workplace,
                                      {"energy": -8, "joy": -1},
                                      "一天过去一半了", "physical:workday"))
            clock = WORK_END
            state = apply_gains(state, {"energy": -8, "joy": -1})

        # --- 下班通勤回家 ---
        back_base, back_km, back_src = travel_minutes(workplace, home, "drive",
                                                      city, drive_fn=drive_fn)
        back_mode = choose_mode(max(back_km, 0.5), bool(ctx.get("car")), rng,
                                energy=state.get("energy"), weather=_mode_weather(ctx))
        back_min = max(3, int(round(back_base * MODE_FACTORS.get(back_mode, 1.0)
                                    + MODE_WAIT.get(back_mode, 0))))
        seg_back = _seg(clock, clock + back_min, "下班回家，路上", "路上", "road",
                        "commute", transit=back_mode,
                        vehicle=str(ctx.get("car") or "") if back_mode in ("drive", "taxi") else "",
                        detail="%s → %s，%s约 %d 分钟" % (workplace, home,
                                                          mode_label(back_mode), back_min),
                        role="回程")
        segments.append(seg_back)
        add_item(seg_back, add_node("通勤回家", "下班了，回家", clock,
                                    clock + back_min, "路上", {"energy": -2, "joy": 3},
                                    "到家了，晚上的时间归自己", "physical:commute:" + back_src,
                                    mode=back_mode, travel_min=back_min))
        clock += back_min
        seg_home = _seg(clock, clock + 10, "到家，缓了一口气", home, "home",
                        "rest", role="到家缓冲", detail="换了鞋")
        segments.append(seg_home)
        add_item(seg_home, add_node("到家缓口气", "下班回来，先歇一下", clock,
                                    clock + 10, home, {"energy": 4}, "回血了一点",
                                    "physical:arrival"))
        clock += 10
        state = apply_gains(state, {"energy": 4, "joy": 3})

    # --- 自由时段：她自己决定去哪干什么（核心去固定化段） ---
    free_end = 22 * 60 + 30
    recent_ids: list = []
    unresolved: list = []  # 计划未发生（overflow/动机回退）：昨天→今天连续性的原料
    guard = 0
    last_clock = clock
    meals_eaten = (1 if breakfast_eaten else 0) + (1 if lunch_eaten else 0)
    evening_anchor_done = False

    # --- 白天锚：今天确实要出门的那一趟（景区/玩水/长假计划） ---
    # 物理账先算清楚：来回车程+缓冲塞得下、且至少留 1.5h 玩，才成行；
    # 塞不下就不硬排（她今天在家干什么，仍由她自己决定）。
    if rest_day and day_anchor and clock < 13 * 60:
        a_place = str(day_anchor.get("place") or "")
        a_base, _a_km, _a_src = travel_minutes(home, a_place, "drive", city,
                                               drive_fn=drive_fn)
        a_round = a_base * 2 + 40  # 来回车程＋安顿/收尾缓冲
        if a_place and clock + a_round + 90 <= free_end:
            a_opt = dict(day_anchor)
            a_gains = gain_for(a_opt, state, rng)
            a_gtext = rng.choice(day_anchor.get("gain_text")
                                 or ["玩了一天，累但满足"])
            a_node = add_node(day_anchor.get("label") or "出门玩",
                              (day_anchor.get("why") or [""])[0], clock,
                              clock + (day_anchor.get("dur") or (150, 240))[1],
                              a_place, a_gains, a_gtext,
                              day_anchor.get("source") or "anchor",
                              mode="", travel_min=0)
            a_proc = expand_process(a_opt, clock, home, ctx, rng,
                                    drive_fn=drive_fn, place_override=a_place)
            if a_proc["end_min"] > 23 * 60 + 45:
                # 赶不回来了：锚取消（宁可不去，不瞬移不熬夜），
                # 记一笔「计划未发生」，明天动机引擎可以承接
                unresolved.append({
                    "label": day_anchor.get("label"),
                    "reason": "来回太远/时间不够，今天没去成",
                    "at_min": clock,
                    "kind": "anchor_cancelled",
                })
            else:
                for seg in a_proc["segments"]:
                    if seg.get("role") == "做":
                        seg["cost_cents"] = int(day_anchor.get("cost_cents") or 0)
                    add_item(seg, a_node)
                a_node["start_min"] = a_proc["segments"][0]["start_min"]
                a_node["end_min"] = a_proc["end_min"]
                a_node["start"] = _fmt(a_node["start_min"])
                a_node["end"] = _fmt(a_node["end_min"])
                a_node["mode"] = a_proc.get("mode") or ""
                a_node["travel_min"] = a_proc.get("travel_min") or 0
                state = apply_gains(state, a_gains)
                clock = a_proc["end_min"]
                last_clock = clock
    while clock < free_end - 50 and guard < 8:
        guard += 1
        # 饱腹自然衰减：每过一小时掉一点（物理规律：不吃东西会饿）
        elapsed_h = max(0.0, (clock - last_clock) / 60.0)
        if elapsed_h >= 0.5:
            state["hunger"] = _clamp(state.get("hunger", 50) - 3.0 * elapsed_h, 5, 100)
        last_clock = clock
        desires = build_desires(ctx, clock, state, cash_cents)
        # 日类型意愿塑形（不是写死脚本，是 shaping 她今天的「想」）：
        # 宅家日不想出门（rest_home 加权、outdoor 压低）；外出日正相反。
        if day_id == "homebody":
            # 宅家日：户外意愿封顶压低、宅家意愿强加权——「几乎一整天窝在家」
            # 是今天抽到的日类型（她的状态/意愿），不是写死的脚本；
            # 在家具体干什么（收拾/做饭/看剧/护理…）仍由她按动机决定。
            desires["outdoor"] = min(float(desires.get("outdoor", 0) or 0), 0.15)
            desires["rest_home"] = min(1.0, float(desires.get("rest_home", 0) or 0) + 0.5)
            # 出门选项多靠 comfort/social 撑着：宅家日把这两维也往家里压
            # （home_selfcare/home_cook 同样服务 comfort，权重自然翻向在家）
            desires["comfort"] = min(1.0, float(desires.get("comfort", 0) or 0) + 0.2)
            desires["social"] = max(0.0, float(desires.get("social", 0) or 0) - 0.25)
        elif day_id == "outing":
            desires["outdoor"] = min(1.0, float(desires.get("outdoor", 0)) + 0.3)
        allowed, forced = hard_constraints(ctx, clock, desires, cash_cents)
        opt = None
        plan_change_reason = ""
        evidence = ""
        # 晚上锚最优先：朋友约的饭就是晚饭（世界给的承诺，不是写死的脚本）
        if evening_anchor and not evening_anchor_done \
                and clock >= DINNER_WINDOW[0] - 60:
            opt = dict(evening_anchor)
            evening_anchor_done = True
            forced = "anchor:friend_dinner"
        elif forced:
            opt = dict(OPTIONS_BY_ID[forced])
            plan_change_reason = "到饭点又饿，先吃饭再玩"
        else:
            # 物理规律：饭点快到了又没饱，先吃饭再出去玩（不会饿着肚子逛一下午）
            upcoming = next((win for win in (BREAKFAST_WINDOW, LUNCH_WINDOW,
                                             DINNER_WINDOW)
                             if win[0] - 60 <= clock <= win[1] + 30), None)
            if upcoming and state.get("hunger", 50) < 62:
                meal_opts = [OPTIONS_BY_ID[oid] for oid in allowed
                             if OPTIONS_BY_ID[oid].get("meal")
                             or OPTIONS_BY_ID[oid]["category"] == "meal"]
                if meal_opts:
                    opt = dict(meal_opts[rng.randrange(len(meal_opts))])
                    forced = forced or "meal_soon"
                    plan_change_reason = "饭点快到了又没饱，先吃饭再出去玩"
            if opt is None:
                # 动机引擎优先（兴趣+需求+情绪+精力+环境+过去 → 意愿排序），
                # client/路由不可达时 fail-open 回退随机加权
                mot = decide_by_motivation(ctx, clock, state, cash_cents,
                                           recent_ids, allowed,
                                           client_fn=motivation_client)
                if mot:
                    opt, evidence, plan_change_reason = mot
                if opt is None:
                    unresolved.append({
                        "label": None,
                        "reason": "动机意愿未映射到合法选项，回退随机加权",
                        "at_min": clock,
                        "kind": "motivation_fallback",
                    })
                    opt = decide(ACTIVITY_OPTIONS, desires, allowed, rng,
                                 recent_ids,
                                 home_boost=(2.5 if day_id == "homebody"
                                             else 1.0))
        if opt is None:
            # 没有合法选项（精力极低/钱极少）：在家歇着兜底
            opt = dict(OPTIONS_BY_ID["home_rest"])
            plan_change_reason = plan_change_reason or "没有合法选项，在家歇着"
        # 先展开物理过程（真实耗时 + 截止倒扣），再定节点文案
        overflow = False
        proc = expand_process(opt, clock, home, ctx, rng, drive_fn=drive_fn,
                              deadline=free_end,
                              place_override=str(opt.get("place") or ""))
        if proc["end_min"] > 23 * 60 + 45:
            # 这趟出去赶不回来了（路太远/时间太晚）：物理上只能改在家待着，
            # 不能硬排到半夜——宁可取消这一场，不瞬移也不熬夜
            overflow = True
            unresolved.append({
                "label": opt.get("label"),
                "reason": "这趟赶不回来/太晚，计划改在家待着",
                "at_min": clock,
                "kind": "overflow",
            })
            plan_change_reason = "这趟赶不回来/太晚，计划改在家待着"
            opt = dict(OPTIONS_BY_ID["home_rest"])
            proc = expand_process(opt, clock, home, ctx, rng, drive_fn=drive_fn,
                                  deadline=free_end)
        why = why_for(opt, desires, prev_node, ctx, rng)
        gains = gain_for(opt, state, rng)
        gtext = rng.choice(opt.get("gain_text") or ["还好"])
        source = "desire:" + ",".join(
            "%s=%.2f" % (dim, float(desires.get(dim, 0)))
            for dim in ("outdoor", "social", "comfort", "order", "rest_home", "hunger")
            if float(desires.get(dim, 0)) >= 0.5)
        if forced:
            source += ";forced:%s" % forced
        if overflow:
            source += ";overflow:home"
        if opt.get("source"):
            source = str(opt["source"])
        node = add_node(opt["label"], why, clock, clock + (opt.get("dur", (40, 80))[1]),
                        str(opt.get("place") or "") or place_for(opt, ctx, rng),
                        gains, gtext, source, mode="", travel_min=0)
        # 动机引擎/约束改计划的解释（有就带上，时间线和平台 payload 都看得到）
        node["plan_change_reason"] = plan_change_reason
        node["evidence"] = evidence
        decisions.append({"node": node["id"], "desires": {
            k: round(float(v), 3) for k, v in desires.items()
            if not k.startswith("_")}, "allowed": allowed, "forced": forced,
            "picked": opt.get("id") or str(opt.get("source") or "anchor"),
            "weight_note": source,
            "plan_change_reason": plan_change_reason, "evidence": evidence})

        for seg in proc["segments"]:
            if seg.get("role") == "做":
                seg["cost_cents"] = int(opt.get("cost_cents") or 0)
            add_item(seg, node)
        # 节点时间用真实过程起止
        node["start_min"] = proc["segments"][0]["start_min"]
        node["end_min"] = proc["end_min"]
        node["start"] = _fmt(node["start_min"])
        node["end"] = _fmt(node["end_min"])
        node["mode"] = proc.get("mode") or ""
        node["travel_min"] = proc.get("travel_min") or 0
        if (opt.get("meal") or opt["category"] == "meal"
                or (opt.get("gains") or {}).get("hunger", 0) >= 15):
            meals_eaten += 1
        state = apply_gains(state, gains)
        recent_ids.append(opt["id"])
        del recent_ids[:-2]
        clock = proc["end_min"]
        # 场与场之间留一点缓冲（可能发呆/喝水），不瞬移
        if clock < free_end - 50:
            gap = rng.randint(5, 25)
            gap_end = min(clock + gap, free_end)
            if gap_end > clock:
                seg_gap = _seg(clock, gap_end, "在家待着，发了会儿呆", home, "home",
                               "rest", role="空档")
                segments.append(seg_gap)
                add_item(seg_gap, node)
                clock = gap_end

    # --- 晚饭兜底（物理规律：一天没吃够三顿，必须补；不能饿着睡） ---
    if meals_eaten < 3 and state.get("hunger", 50) < 65 and clock < 23 * 60:
        dstart = max(clock, DINNER_WINDOW[0])
        if dstart < clock:
            dstart = clock
        ddur = rng.randint(25, 45)
        light = meals_eaten < 2
        label = "今天没怎么吃东西，做了点简单的吃" if light else "吃了晚饭"
        seg_dinner = _seg(dstart, dstart + ddur, label, home, "home", "meal",
                          role="做", detail="家里做了饭")
        segments.append(seg_dinner)
        add_item(seg_dinner, add_node(label, "到饭点了/今天吃得太少，身体需要能量",
                                      dstart, dstart + ddur, home,
                                      {"hunger": 28, "joy": 3}, "吃饱和满足",
                                      "physical:meal"))
        clock = dstart + ddur
        state = apply_gains(state, {"hunger": 28, "joy": 3})
        meals_eaten += 1

    # --- 睡前收拾 + 睡觉 ---
    wind_start = max(clock, 22 * 60 + 30)
    if wind_start > clock:
        seg_wind = _seg(clock, wind_start, "洗漱、收拾，准备睡", home, "home",
                        "life", role="准备", detail="刷了牙，定了明早的闹钟")
        segments.append(seg_wind)
        add_item(seg_wind, add_node("睡前收拾", "一天结束了，准备睡觉", clock,
                                    wind_start, home, {"energy": -2},
                                    "收拾干净了", "physical:windown"))
        clock = wind_start
    sleep_start = max(clock, SLEEP_DEFAULT - 30)
    if sleep_start > clock and sleep_start < 24 * 60:
        seg_idle = _seg(clock, sleep_start, "在家待着", home, "home", "rest",
                        role="空档")
        segments.append(seg_idle)
        add_item(seg_idle, prev_node or {"id": "n0"})
        clock = sleep_start
    if sleep_start < 24 * 60:
        seg_sleep = _seg(sleep_start, 24 * 60, "睡觉", home, "home", "sleep",
                         role="睡眠", detail="睡了")
        segments.append(seg_sleep)
        add_item(seg_sleep, add_node("睡觉", "一天结束，睡觉（物理规律）",
                                     sleep_start, 24 * 60, home,
                                     {"energy": 20}, "睡下了", "physical:sleep"))

    # --- 收口：时间必须连续（下一格 start = 上一格 end），不留瞬移缝 ---
    items.sort(key=lambda row: row.get("start_min", 0))
    for index in range(len(items) - 1):
        items[index]["end_min"] = items[index + 1]["start_min"]
        items[index]["end"] = _fmt(items[index]["end_min"])
    if items:
        items[-1]["end_min"] = 24 * 60
        items[-1]["end"] = "24:00"
    # 补齐下游消费方会读的字段（与旧骨架同构：cost_cents/effects/mood）
    for row in items:
        row.setdefault("cost_cents", 0)
        row.setdefault("effects", {})
        row.setdefault("mood", "平静")
        row.setdefault("mood_valence", 50.0)
        row.setdefault("transit", "")
        row.setdefault("vehicle", "")
        row.setdefault("detail", "")

    chains = [{
        "id": "chain-%s" % (day or "today"),
        "node_ids": [node["id"] for node in timeline],
        "summary": "从早到晚的因果链：每一场都由上一场的状态/收获和当前意愿决定",
    }]
    from datetime import datetime
    return {
        "day": day,
        "items": items,
        "timeline": timeline,
        "chains": chains,
        "state": {k: round(float(v), 1) for k, v in state.items()},
        "decisions": decisions,
        "unresolved_intentions": unresolved,
        "is_workday": is_workday,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


# ---------------------------------------------------------------------------
# 时间线输出：文本 / 平台 payload / 本地落地
# ---------------------------------------------------------------------------

def timeline_text(timeline: list) -> str:
    """把因果时间线渲染成人类可读的几行（提示词/面板用）。"""
    lines = []
    for node in timeline or []:
        lines.append("%s–%s %s｜%s" % (
            node.get("start"), node.get("end"), node.get("place") or "",
            node.get("what") or ""))
        lines.append("  为什么：%s" % (node.get("why") or ""))
        lines.append("  获得：%s" % (node.get("gain_text") or ""))
        if node.get("cause") and node.get("cause") != "一天开始，无前置":
            lines.append("  承接：%s" % node["cause"])
        if node.get("plan_change_reason"):
            lines.append("  计划变更：%s" % node["plan_change_reason"])
    return "\n".join(lines)


def current_node(timeline: list, minute: int):
    """此刻她处在时间线的哪一场（回答「你现在在哪、为什么在那」）。"""
    for node in timeline or []:
        if int(node.get("start_min", 0)) <= minute < int(node.get("end_min", 0)):
            return node
    return None


def to_platform_records(payload: dict, owner_entity_id: str = "") -> list:
    """转成 data 平台 timeline_events（POST /v1/timeline）的 payload。

    字段对齐平台约定（occurred_at ISO8601、event_category 用 DAILY_LIFE、
    source_ref、metadata 带因果字段）。插件侧先落本地，不直接写生产库。
    """
    day = str(payload.get("day") or "")
    records = []
    for node in payload.get("timeline") or []:
        start_iso = "%sT%s:00+08:00" % (day, node.get("start") or "00:00")
        end_iso = "%sT%s:00+08:00" % (day, node.get("end") or "00:00")
        metadata = {
            "domain": "daily_life",
            "memory_type": "causal_timeline",
            "what": node.get("what") or "",
            "why": node.get("why") or "",
            "gain": node.get("gain") or {},
            "gain_text": node.get("gain_text") or "",
            "cause": node.get("cause") or "",
            "prev_id": node.get("prev_id"),
            "chain": node.get("chain") or "",
            "source": node.get("source") or "",
            "place": node.get("place") or "",
            "mode": node.get("mode") or "",
            "travel_min": node.get("travel_min") or 0,
            "plan_change_reason": node.get("plan_change_reason") or "",
            "evidence": node.get("evidence") or "",
            "event_precision": "DATETIME",
        }
        if owner_entity_id:
            metadata["owner_entity_id"] = owner_entity_id
        records.append({
            "event_id": "amo-timeline-%s-%s" % (day, node.get("id")),
            "occurred_at": start_iso,
            "ended_at": end_iso,
            "event_category": "DAILY_LIFE",
            "title": node.get("what") or "日常",
            "description": "%s；获得：%s" % (node.get("why") or "",
                                            node.get("gain_text") or ""),
            "location": node.get("place") or "",
            "source_ref": "terminal:causal-timeline:%s" % day,
            "metadata": metadata,
        })
    return records


# --- 本地落地（kv，不碰生产库） ---

def save_local(db, day: str, payload: dict, keep: int = 7) -> None:
    """把一天的因果时间线落本地 kv；只保留最近 keep 天。"""
    if not db or not day:
        return
    try:
        db.kv_set("causal_timeline_%s" % day, {
            "day": day,
            "timeline": payload.get("timeline") or [],
            "chains": payload.get("chains") or [],
            "decisions": payload.get("decisions") or [],
            "state": payload.get("state") or {},
            # 未竟意愿承接：昨天「计划未发生」的清单要留住，明天才能承接
            # （carry_forward_unresolved / build_day_timeline(db=...) 读取）。
            "unresolved_intentions": payload.get("unresolved_intentions") or [],
            "generated_at": payload.get("generated_at") or "",
        })
        days = db.kv_get("causal_timeline_days", []) or []
        if not isinstance(days, list):
            days = []
        if day not in days:
            days.append(day)
        days = sorted(days)[-keep:]
        db.kv_set("causal_timeline_days", days)
    except Exception:
        pass


def load_local(db, day: str) -> dict:
    if not db or not day:
        return {}
    try:
        row = db.kv_get("causal_timeline_%s" % day, {}) or {}
        return row if isinstance(row, dict) else {}
    except Exception:
        return {}


def load_yesterday_unresolved(db, day: str, limit: int = 3) -> list:
    """读取「昨天」（``day`` 之前最近一天）的未竟意愿清单，供今天承接。

    从本地 kv ``causal_timeline_days`` 找 ``day`` 之前最近的一天，读其 payload
    的 ``unresolved_intentions`` 并过 ``carry_forward_unresolved``。供
    ``build_day_timeline(db=...)`` 自承接，或日程侧（schedule_engine）显式调用。
    读不到/异常一律返回 ``[]``（fail-open，不阻断日程）。
    """
    if not db or not day:
        return []
    try:
        days = db.kv_get("causal_timeline_days", []) or []
        if not isinstance(days, list):
            days = []
        # day 之前（不含 day 当天及以后）最近的一天；ISO 日期字符串可直接比较
        prior = [str(d) for d in days if str(d) < str(day)]
        if not prior:
            return []
        payload = load_local(db, prior[-1])
        return carry_forward_unresolved(payload, limit=limit)
    except Exception:
        return []