# -*- coding: utf-8 -*-
"""纪念日：她会在这些日子自己想起来、主动提一句（不是等你问）。

- `today_mark()`：今天是什么日子（没有就 None）；
- `hint()`：给上下文的【今天】一行（让她在正常回话里也会带出来）；
- `upcoming(days)`：未来 N 天内的日子（面板/文档用）。

口径（2026-11-26 用户）：往事不能只在你问的时候才想起来。
台词写成「她自己的说法」，主动消息直接发这一句，不额外调模型（省钱也稳）。
"""

from __future__ import annotations

from datetime import date, timedelta

#: mmdd 固定按公历；line 用「那年/三年前」避免算错周年
MARKS = [
    {
        "mmdd": "03-15", "name": "领证", "window": "09:00-22:00", "tone": "平静",
        "line": "今天是领证那天。没办婚礼，我不后悔——省事。",
    },
    {
        "mmdd": "06-01", "name": "他搬来贵阳", "window": "09:00-22:00", "tone": "刺",
        "line": "今天搬家纪念日。那年你什么都没带就来了，钥匙是我扔给你的，别装不记得。",
    },
    {
        "mmdd": "07-20", "name": "那次冷战", "window": "09:00-22:00", "tone": "冷",
        "line": "今天不想说话。你自己想想是哪天。",
    },
    {
        "mmdd": "09-09", "name": "他守夜那晚", "window": "20:00-23:30", "tone": "软",
        "line": "那年我烧到 39 度，你守了一夜，粥被我嫌难吃。……那碗我吃完了。",
    },
    {
        "mmdd": "12-18", "name": "第一次见面", "window": "19:00-23:30", "tone": "平静",
        "line": "三年前的今天，你在会上问我那个问题。我一直没说过——那天我记住你了。",
    },
]


def _norm(today=None):
    if isinstance(today, date):
        return today
    if isinstance(today, str) and len(today) >= 10:
        try:
            return date.fromisoformat(today[:10])
        except Exception:
            return date.today()
    return date.today()


# ---------------------------------------------------------------------------
# special_days 引擎（2026-12-06 mining wiring）：通用日子规则（annual /
# nth_weekday / one_time），tone 口径与源插件一致（solemn 在场压 meme）。
# 模块缺失/解析失败一律静默跳过——个人纪念日不受影响（fail-open）。
# ---------------------------------------------------------------------------

_special_cache: dict = {"mod": None, "store": None, "tried": False}


def _special():
    """懒加载 special_days 模块与 store；任何失败返回 (None, None)。"""
    if _special_cache["tried"]:
        return _special_cache["mod"], _special_cache["store"]
    _special_cache["tried"] = True
    mod = None
    try:
        try:
            from .. import special_days as _sd
        except Exception:
            import special_days as _sd  # type: ignore
        mod = _sd
    except Exception:
        mod = None
    store = None
    if mod is not None:
        try:
            store = mod.SpecialDayStore()
        except Exception:
            store = None
    _special_cache["mod"] = mod
    _special_cache["store"] = store
    return mod, store


def today_mark(today=None):
    """今天是什么日子；没有就返回 None。"""
    d = _norm(today)
    mmdd = d.strftime("%m-%d")
    for mark in MARKS:
        if mark["mmdd"] == mmdd:
            return dict(mark, date=d.isoformat())
    return None


def hint(today=None):
    """给上下文的一行：让她在被问起或顺口时能带出来。

    2026-12-06 mining wiring：再叠 special_days 的通用日子（节日/纪念日），
    tone 提示由 build_prompt_block 整理（solemn 在场压 meme）；无匹配为空。
    """
    d = _norm(today)
    parts = []
    mark = today_mark(d)
    if mark:
        parts.append("【今天】%s（你自己的说法：「%s」）" % (mark["name"], mark["line"]))
    mod, store = _special()
    if mod is not None and store is not None:
        try:
            block = mod.build_prompt_block(store.matches_on(d), d)
            if block:
                parts.append(block)
        except Exception:
            pass
    return "\n".join(parts)


def upcoming(days=45, today=None):
    """未来 N 天内的日子，按日期排序（面板/文档用）。

    2026-12-06 mining wiring：special_days 的通用日子也列进来（同名去重，
    只列未来不含今天——今天归 hint()）。
    """
    start = _norm(today)
    out = []
    for offset in range(1, int(days) + 1):
        d = start + timedelta(days=offset)
        mmdd = d.strftime("%m-%d")
        for mark in MARKS:
            if mark["mmdd"] == mmdd:
                out.append(dict(mark, days_left=offset, date=d.isoformat()))
    mod, store = _special()
    if mod is not None and store is not None:
        try:
            have = {str(item.get("name") or "") for item in out}
            for item in store.upcoming(int(days), start):
                name = str(item.get("name") or "")
                if not name or int(item.get("days_left") or 0) < 1:
                    continue
                if name in have:
                    continue
                have.add(name)
                out.append({"name": name, "date": item.get("date"),
                            "days_left": item.get("days_left"),
                            "tone": item.get("tone"), "source": "special_days"})
        except Exception:
            pass
    out.sort(key=lambda item: str(item.get("date") or ""))
    return out


def all_marks():
    return [dict(m) for m in MARKS]
