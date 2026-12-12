# -*- coding: utf-8 -*-
"""当日着装状态（outfit day state，2026-12-06 Agent 10）。

用户口径：「她应该知道当天穿什么衣服」——衣物＋发型每天可变，配合生图
锁脸不锁衣。本模块把散落的着装逻辑收成一个**当日状态**：

* ``build_day_outfit``：按 当天日程格子 × 天气 × 心情 × 场合 生成着装
  （复用 OutfitEngine 的衣柜/当日锁，不另造一套衣服）；
* 因果关联：下雨带伞、见重要的人穿正式点、在家穿家居服、心情闷穿舒服
  的……每条着装决定都带 cause + source（weather/mood/occasion/scene），
  她答「今天为什么穿这身」时有因果可讲；
* ``ensure_today`` / ``get_today_outfit``：落本地 kv（outfit_day_<day>，
  留 7 天）＋统一读取接口，供 agent9 生图与 webUI 使用；
* 发型每天可变：沿用 world_state.hairstyle_for 的「类别候选×日期定选择」，
  下雨天优先扎起来。

纯函数为主（因果规则可单测）；持久化只写插件本地 kv，不碰生产库。
"""

from __future__ import annotations

import zlib
from typing import Any, Optional

# ---------------------------------------------------------------------------
# 因果规则（纯函数）：天气 / 心情 / 场合 → 着装决定 + cause
# ---------------------------------------------------------------------------

#: 下雨/下雪/风暴天气词（和风 tag 或中文文本）
_RAIN_TAGS = ("rain", "drizzle", "thunderstorm", "snow", "sleet", "shower")
_RAIN_WORDS = ("雨", "雪", "雷")
#: 温度阈值（℃）：冷加外套 / 热穿轻薄
_COLD_TEMP = 8.0
_HOT_TEMP = 30.0

#: 「见重要的人/正式场合」词（场合因果用）
_FORMAL_WORDS = ("婚礼", "宴会", "年会", "正式", "面试", "约会", "见重要",
                 "重要的人", "见客户", "谈合作", "求婚", "纪念日")
_SOCIAL_WORDS = ("约会", "见朋友", "聚会", "聚餐", "见人", "赴约")

#: 扎起来/盘起来的发型词（下雨天优先，别淋湿）
_TIED_HAIR_WORDS = ("马尾", "丸子", "半扎", "盘", "编")


def weather_causes(weather: Optional[dict], good_weather: Optional[bool] = None
                   ) -> tuple:
    """天气 → (带伞?, [cause...])。每条 cause 是 (文本, source)。"""
    weather = weather or {}
    tag = str(weather.get("tag") or "").strip().lower()
    text = str(weather.get("text") or "")
    rainy = (tag in _RAIN_TAGS or any(word in text for word in _RAIN_WORDS))
    if good_weather is None:
        good_weather = not rainy
    causes = []
    umbrella = False
    if rainy:
        umbrella = True
        causes.append(("可能下雨/下雪，带伞，头发扎起来别淋湿", "weather:rain"))
    try:
        temp = float(weather.get("temp"))
    except (TypeError, ValueError):
        temp = None
    if temp is not None:
        if temp <= _COLD_TEMP:
            causes.append(("有点冷（%.0f℃），穿暖和点/加外套" % temp,
                           "weather:cold"))
        elif temp >= _HOT_TEMP:
            causes.append(("挺热（%.0f℃），穿轻薄透气的" % temp,
                           "weather:hot"))
    if not rainy and good_weather:
        causes.append(("天气不错，穿得清爽漂亮点出门", "weather:good"))
    return umbrella, causes


def mood_causes(feel: Optional[dict]) -> list:
    """心情 → [(cause, source)]：闷穿舒服的，开心穿喜欢的。"""
    feel = feel or {}

    def value(key, default=34.0):
        try:
            return float(feel.get(key, default))
        except (TypeError, ValueError):
            return default

    causes = []
    low = max(value("sadness"), value("anger"), value("fear"))
    if low >= 55:
        causes.append(("心情有点闷，穿舒服放松的，不折腾自己", "mood:low"))
    if value("joy") >= 65:
        causes.append(("心情好，穿喜欢/漂亮的衣服", "mood:good"))
    if value("love") >= 65:
        causes.append(("心里甜甜的，想穿得好看点", "mood:love"))
    return causes


def occasion_causes(item: Optional[dict]) -> list:
    """场合 → [(cause, source)]：见重要的人穿正式点，在家穿家居服。"""
    item = item or {}
    text = str(item.get("activity") or "") + str(item.get("place") or "")
    category = str(item.get("category") or "")
    zone = str(item.get("zone") or "")
    causes = []
    if any(word in text for word in _FORMAL_WORDS) or (
            category == "social" and any(word in text for word in _SOCIAL_WORDS)):
        causes.append(("要见重要的人/正式场合，穿正式点", "occasion:formal"))
    if zone in ("home", "bedroom") or any(
            word in str(item.get("place") or "") for word in ("家", "小窝", "公寓")):
        causes.append(("在家，穿家居服舒服", "scene:home"))
    if category == "sleep" or "睡觉" in text or "睡衣" in text:
        causes.append(("要睡觉了，穿睡衣", "scene:sleep"))
    if category in ("sport", "exercise") or any(
            word in text for word in ("健身", "跑步", "运动", "瑜伽", "游泳")):
        causes.append(("要运动，穿运动装", "scene:sport"))
    return causes


def scene_preference(feel: Optional[dict], occasion_text: str = "") -> list:
    """心情/场合 → 场景优先级（决定「今天主穿哪一身」）。"""
    feel = feel or {}

    def value(key, default=34.0):
        try:
            return float(feel.get(key, default))
        except (TypeError, ValueError):
            return default

    pref = ["out", "formal", "casual", "commute", "home", "sleep", "sport", "beach"]
    low = max(value("sadness"), value("anger"), value("fear"))
    if low >= 55:
        # 心情闷：舒服优先，往家居/休闲靠
        pref = ["casual", "home", "out", "commute", "formal", "sleep", "sport", "beach"]
    if value("joy") >= 65 or value("love") >= 65:
        # 心情好/心里甜：穿得漂亮相往前提
        pref = ["formal", "out", "casual", "commute", "home", "sleep", "sport", "beach"]
    if any(word in str(occasion_text or "") for word in _FORMAL_WORDS):
        pref = ["formal"] + [s for s in pref if s != "formal"]
    return pref


def hairstyle_for_day(day: str, category: str, rainy: bool = False) -> str:
    """当天的发型：类别候选 × 日期定选择（每天可变、当天稳定）。

    优先复用 world_state.hairstyle_for（与生图/世界状态同源）；下雨天在
    候选里优先扎起来的发型。world_state 不可用时用本地同结构兜底。
    """
    pool = None
    try:
        try:
            from .world_state import _HAIR_POOL  # type: ignore
        except ImportError:
            from world_state import _HAIR_POOL  # type: ignore
        pool = _HAIR_POOL
    except Exception:
        pool = None
    if not isinstance(pool, dict) or not pool:
        pool = {
            "sleep": ("松松散着", "散着头发"),
            "exercise": ("扎成高马尾", "丸子头"),
            "work": ("低马尾", "自然披肩发"),
            "commute": ("自然披肩发", "低马尾"),
            "meal": ("自然披肩发", "半扎发"),
            "rest": ("自然披肩发", "慵懒丸子头"),
            "life": ("半扎发", "自然披肩发"),
            "play": ("自然披肩发", "半扎发"),
            "social": ("半扎发", "自然披肩发"),
            "other": ("自然披肩发",),
        }
    candidates = pool.get(category) or pool.get("other") or ("自然披肩发",)
    if rainy:
        tied = [h for h in candidates if any(word in h for word in _TIED_HAIR_WORDS)]
        if tied:
            candidates = tuple(tied)
    seed = "%s|outfit-day|%s" % (str(day or ""), category)
    return candidates[zlib.crc32(seed.encode("utf-8")) % len(candidates)]


# ---------------------------------------------------------------------------
# 生成：日程格子 × 天气 × 心情 × 场合 → 当日着装状态
# ---------------------------------------------------------------------------

def _scene_of(item: dict, engine=None) -> str:
    """格子 → 场景：优先 OutfitEngine.scene_of（与生图同源），否则简版。"""
    if engine is not None:
        try:
            scene = engine.scene_of(item)
            if scene:
                return str(scene)
        except Exception:
            pass
    category = str(item.get("category") or "")
    text = str(item.get("activity") or "") + str(item.get("place") or "")
    if item.get("swim") is True or any(w in text for w in ("海边", "泳池", "游泳")):
        return "beach"
    if category == "sleep" or "睡" in text:
        return "sleep"
    if category in ("work",) or any(w in text for w in ("上班", "公司", "开会")):
        return "work"
    if any(w in text for w in _FORMAL_WORDS):
        return "formal"
    if category in ("play", "social") or any(w in text for w in ("逛街", "咖啡", "公园", "约会")):
        return "out"
    if category == "commute" or "通勤" in text:
        return "commute"
    if str(item.get("zone") or "") in ("home", "bedroom") or "家" in str(item.get("place") or ""):
        return "home"
    return "casual"


def _catalog_outfit(scene: str, season_pref: str, day: str) -> str:
    """本地软萌目录兜底（记忆库衣柜读不到/该场景没衣服时用）。"""
    try:
        from .wardrobe_seed import catalog_for_scene  # type: ignore
    except ImportError:
        try:
            from wardrobe_seed import catalog_for_scene  # type: ignore
        except Exception:
            return ""
    try:
        return str(catalog_for_scene(scene, season_pref=season_pref, day=day) or "")
    except Exception:
        return ""


def _wardrobe_has_items(engine) -> bool:
    """记忆库衣柜里到底有没有衣服（有快照才算，空快照=没有）。"""
    if engine is None:
        return False
    store = None
    try:
        store = engine.wardrobe()
    except Exception:
        store = None
    if store is None:
        return False
    try:
        return bool(store.count())
    except Exception:
        return False


def _outfit_for_scene(engine, gender: str, scene: str, day: str,
                      locked: str = "", season_pref: str = "") -> str:
    """场景 → 一套衣服：当日锁优先（用户换装/主场景锁定不被覆盖），
    其次真衣柜池，衣柜空/读不到 → 软萌本地目录（按季节冷热挑），
    最后内置兜底。绝不编衣柜里不存在的衣服。"""
    if locked:
        return locked
    if _wardrobe_has_items(engine):
        if engine is not None:
            try:
                pick = engine._pick(gender, scene, day)  # 同日同场景固定，不一小时一换
                if pick:
                    return str(pick)
            except Exception:
                pass
    # 真衣柜没有这一场景（或衣柜整体读不到）：本地目录按场景×季节兜底
    got = _catalog_outfit(scene, season_pref, day)
    if got:
        return got
    if engine is not None:
        try:
            pick = engine._pick(gender, scene, day)
            if pick:
                return str(pick)
        except Exception:
            pass
    try:
        from .outfit_engine import FALLBACK_SETS  # type: ignore
    except ImportError:
        try:
            from outfit_engine import FALLBACK_SETS  # type: ignore
        except Exception:
            FALLBACK_SETS = {}
    return str(FALLBACK_SETS.get(scene) or FALLBACK_SETS.get("casual") or "休闲服一套")


def _gender_of(engine, persona: str = "") -> str:
    if engine is not None:
        try:
            gender = engine.gender(persona)
            if gender in ("男", "女"):
                return gender
        except Exception:
            pass
    return "女"


def build_day_outfit(day: str, items=None, weather=None, feel=None,
                     engine=None, persona: str = "") -> dict:
    """生成当日着装状态（纯组装，可单测）。

    返回 {"day", "scenes": {场景: 一套衣服}, "hairstyles": {类别: 发型},
          "umbrella", "causes": [{"cause","source"}...],
          "scene_pref", "weather", "mood", "generated_at"}
    """
    day = str(day or "")
    items = [x for x in (items or []) if isinstance(x, dict)]
    feel = feel or {}
    weather = weather or {}

    # 场合线索：今天有没有「见重要的人」
    occasion_text = " ".join(
        str(x.get("activity") or "") + str(x.get("place") or "") for x in items)

    # 天气因果
    umbrella, weather_pairs = weather_causes(weather)
    causes = [{"cause": c, "source": s} for c, s in weather_pairs]
    good_weather = weather.get("good_weather")
    if good_weather is None:
        good_weather = not umbrella
    # 心情因果
    causes.extend({"cause": c, "source": s} for c, s in mood_causes(feel))
    # 场合因果：按今天出现的场景/活动逐条给
    seen_scenes = []
    for item in items:
        scene = _scene_of(item, engine)
        if scene not in seen_scenes:
            seen_scenes.append(scene)
    for item in items:
        for cause, source in occasion_causes(item):
            if not any(c["cause"] == cause for c in causes):
                causes.append({"cause": cause, "source": source})
    if not items:
        # 日程还没生成：至少给居家/出门两个基本盘
        seen_scenes = ["home", "out"]

    # 场景优先级（心情/场合影响「今天主穿哪一身」）
    scene_pref = scene_preference(feel, occasion_text)

    # 每个出现过的场景配一套衣服（当日锁只保护主场景那套）
    gender = _gender_of(engine, persona)
    locked = ""
    if engine is not None:
        try:
            locked = str(engine.locked_look(day) or "")
        except Exception:
            locked = ""
    main_scene = next((s for s in scene_pref if s in seen_scenes),
                      seen_scenes[0] if seen_scenes else "casual")
    # 冷热因果：温度决定季节偏好（冷→冬装优先，热→夏装优先），
    # 与 weather_causes 的「穿暖和点/穿轻薄」同源
    season_pref = ""
    try:
        temp_value = float(weather.get("temp"))
        if temp_value <= 10:
            season_pref = "冬"
        elif temp_value >= 28:
            season_pref = "夏"
    except (TypeError, ValueError):
        season_pref = ""
    scenes = {}
    for scene in seen_scenes:
        scenes[scene] = _outfit_for_scene(
            engine, gender, scene, day,
            locked=locked if scene == main_scene else "",
            season_pref=season_pref)

    # 发型：按今天出现的活动类别 + 是否下雨
    categories = sorted({str(x.get("category") or "") for x in items if x.get("category")})
    hairstyles = {cat: hairstyle_for_day(day, cat or "other", rainy=umbrella)
                  for cat in (categories or ["other"])}

    from datetime import datetime
    return {
        "day": day,
        "scenes": scenes,
        "main_scene": main_scene,
        "hairstyles": hairstyles,
        "umbrella": umbrella,
        "causes": causes,
        "scene_pref": scene_pref,
        "weather": {"tag": weather.get("tag") or "", "text": weather.get("text") or "",
                    "temp": weather.get("temp")},
        "mood": {key: feel.get(key) for key in ("joy", "sadness", "anger", "fear", "love")
                 if feel.get(key) is not None},
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


# ---------------------------------------------------------------------------
# 持久化（本地 kv，留 7 天）＋统一读取接口
# ---------------------------------------------------------------------------

def _key(day: str) -> str:
    return "outfit_day_%s" % day


def ensure_today(db, day: str, items=None, weather=None, feel=None,
                 engine=None, persona: str = "") -> dict:
    """确保当天着装状态已生成并落盘；已有就不重算（一天一套，不抖）。"""
    day = str(day or "")
    if not day or db is None:
        return {}
    try:
        existing = db.kv_get(_key(day), None)
        if isinstance(existing, dict) and existing.get("scenes"):
            return existing
    except Exception:
        existing = None
    state = build_day_outfit(day, items=items, weather=weather, feel=feel,
                             engine=engine, persona=persona)
    try:
        db.kv_set(_key(day), state)
        days = db.kv_get("outfit_day_index", []) or []
        if not isinstance(days, list):
            days = []
        if day not in days:
            days.append(day)
        days = sorted(days)[-7:]
        db.kv_set("outfit_day_index", days)
        # index 只留 7 天；旧 outfit_day_<day> kv 交给现有 fade/purge 机制过期
    except Exception:
        pass
    return state


def get_today_outfit(db, day: str = "", items=None, weather=None, feel=None,
                     engine=None, persona: str = "") -> dict:
    """统一读取接口：当天着装状态（没有就现生成）。

    供 agent9 生图（锁脸不锁衣：读 outfit/hairstyle）与 webUI 展示。
    返回 build_day_outfit 的同构 dict，另附 ``current``（此刻穿的那一身＋因果）。
    """
    day = str(day or "")
    state = ensure_today(db, day, items=items, weather=weather, feel=feel,
                         engine=engine, persona=persona) if db is not None else {}
    if not state:
        state = build_day_outfit(day, items=items, weather=weather, feel=feel,
                                 engine=engine, persona=persona)
    try:
        state["current"] = current_view(state, items=items)
    except Exception:
        state["current"] = {}
    return state


def current_view(state: dict, items=None, minute: Optional[int] = None) -> dict:
    """此刻她穿的那一身＋为什么（生图/聊天答「今天穿什么」用）。"""
    state = state or {}
    items = [x for x in (items or []) if isinstance(x, dict)]
    current_item = None
    if items and minute is not None:
        for item in items:
            try:
                start = int(str(item.get("start") or "0:00").split(":")[0]) * 60 + \
                    int(str(item.get("start") or "0:00").split(":")[1])
                end = int(str(item.get("end") or "0:00").split(":")[0]) * 60 + \
                    int(str(item.get("end") or "0:00").split(":")[1])
            except Exception:
                continue
            if start <= minute < end:
                current_item = item
                break
    if current_item is None and items:
        current_item = items[-1]
    scene = _scene_of(current_item) if current_item else \
        str(state.get("main_scene") or "casual")
    scenes = state.get("scenes") or {}
    outfit = scenes.get(scene) or scenes.get(str(state.get("main_scene") or "")) or ""
    category = str((current_item or {}).get("category") or "other")
    hairstyles = state.get("hairstyles") or {}
    hairstyle = hairstyles.get(category) or hairstyles.get("other") or ""
    causes = [c.get("cause") for c in (state.get("causes") or [])
              if isinstance(c, dict) and c.get("cause")]
    # 此刻这一格的场合因果也带上（见重要的人/在家…）
    if current_item:
        for cause, _source in occasion_causes(current_item):
            if cause not in causes:
                causes.append(cause)
    return {
        "scene": scene,
        "outfit": outfit,
        "hairstyle": hairstyle,
        "umbrella": bool(state.get("umbrella")),
        "causes": causes,
        "day": state.get("day") or "",
    }


def outfit_prompt_line(state: dict) -> str:
    """给生图提示词的一行事实（agent9 可直接拼进 prompt）。"""
    current = (state or {}).get("current") or {}
    parts = []
    if current.get("outfit"):
        parts.append("穿着：%s" % current["outfit"])
    if current.get("hairstyle"):
        parts.append("发型：%s" % current["hairstyle"])
    if current.get("umbrella"):
        parts.append("带伞")
    return "；".join(parts)