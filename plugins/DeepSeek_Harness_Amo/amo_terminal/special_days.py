# -*- coding: utf-8 -*-
"""特殊日子引擎（移植自 astrbot_plugin_special_days 的 rules/builtin/prompt）。

现在 Terminal 只有 world/dates.py 里硬编码的几条个人纪念日；这个模块补上
通用的日子规则引擎，三类规则：

- ``annual``      公历每年：``{"type": "annual", "mmdd": "05-01"}``
- ``nth_weekday`` 每月第几个周几：``{"type": "nth_weekday", "month": 5,
  "weekday": 0, "n": 2}``（母亲节=5月第2个周日）
- ``one_time``    单次日期（农历节日换算成公历后灌进来，过期自动失效）

存储：内置公历节日（BUILTIN_DAYS）+ 用户增补（data/special_days_store.json，
路径可注入）。匹配口径与源插件一致：tone（festive/solemn/meme/neutral）
决定提示词里怎么用，solemn 在场时压掉 meme。

纯逻辑模块：不 import astrbot，单测直接打。
"""
from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any

WEEKDAY_NAMES = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
WEEKDAY_ALIASES = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
                   "六": 6, "日": 7, "天": 7,
                   "1": 1, "2": 2, "3": 3, "4": 4, "5": 5, "6": 6, "7": 7}
TONE_VALUES = ("festive", "solemn", "meme", "neutral")
TONE_ALIASES = {"节日": "festive", "庆祝": "festive", "纪念": "solemn",
                "庄重": "solemn", "玩梗": "meme", "梗": "meme",
                "普通": "neutral", "中性": "neutral"}

#: 内置公历节日（农历节日走 one_time 数据文件，过期即失效，不内置死日期）
BUILTIN_DAYS: list[dict[str, Any]] = [
    {"id": "cn_new_year", "name": "元旦", "tone": "festive", "priority": 70,
     "rule": {"type": "annual", "mmdd": "01-01"},
     "description": "新年第一天，可以说一句新年相关的。"},
    {"id": "cn_womens_day", "name": "妇女节", "tone": "festive", "priority": 55,
     "rule": {"type": "annual", "mmdd": "03-08"},
     "description": "妇女节，可以自然提一句，别刻意。"},
    {"id": "cn_labour_day", "name": "劳动节", "tone": "festive", "priority": 60,
     "rule": {"type": "annual", "mmdd": "05-01"},
     "description": "劳动节法定假期。"},
    {"id": "cn_youth_day", "name": "青年节", "tone": "neutral", "priority": 40,
     "rule": {"type": "annual", "mmdd": "05-04"},
     "description": "青年节，背景知道就行。"},
    {"id": "cn_children_day", "name": "儿童节", "tone": "meme", "priority": 45,
     "rule": {"type": "annual", "mmdd": "06-01"},
     "description": "儿童节，可以玩梗装嫩，别每条都提。"},
    {"id": "cn_party_day", "name": "建党节", "tone": "neutral", "priority": 35,
     "rule": {"type": "annual", "mmdd": "07-01"},
     "description": "背景资料，不必主动提。"},
    {"id": "cn_army_day", "name": "建军节", "tone": "neutral", "priority": 35,
     "rule": {"type": "annual", "mmdd": "08-01"},
     "description": "背景资料，不必主动提。"},
    {"id": "cn_teachers_day", "name": "教师节", "tone": "festive", "priority": 50,
     "rule": {"type": "annual", "mmdd": "09-10"},
     "description": "教师节，可以说一句感谢老师的话。"},
    {"id": "cn_national_day", "name": "国庆节", "tone": "festive", "priority": 70,
     "rule": {"type": "annual", "mmdd": "10-01"},
     "description": "国庆法定假期。"},
    {"id": "cn_double_ninth", "name": "光棍节", "tone": "meme", "priority": 40,
     "rule": {"type": "annual", "mmdd": "11-11"},
     "description": "光棍节，可以玩梗，别每条都提。"},
    {"id": "cn_christmas", "name": "平安夜", "tone": "festive", "priority": 55,
     "rule": {"type": "annual", "mmdd": "12-24"},
     "description": "平安夜，可以聊苹果和灯。"},
    {"id": "cn_christmas_day", "name": "圣诞节", "tone": "festive", "priority": 60,
     "rule": {"type": "annual", "mmdd": "12-25"},
     "description": "圣诞节。"},
    # nth_weekday：母亲节=5月第2个周日，父亲节=6月第3个周日（weekday 1=周日）
    {"id": "cn_mothers_day", "name": "母亲节", "tone": "festive", "priority": 60,
     "rule": {"type": "nth_weekday", "month": 5, "weekday": 7, "n": 2},
     "description": "母亲节，可以提一句，别送错词。"},
    {"id": "cn_fathers_day", "name": "父亲节", "tone": "festive", "priority": 55,
     "rule": {"type": "nth_weekday", "month": 6, "weekday": 7, "n": 3},
     "description": "父亲节。"},
]


def normalize_tone(value: Any, default: str = "neutral") -> str:
    text = str(value or "").strip().lower()
    if not text:
        return default
    if text in TONE_VALUES:
        return text
    return TONE_ALIASES.get(text, default)


def _to_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def parse_rule(value: Any) -> dict[str, Any]:
    """把命令输入或 JSON 规则规范化；非法抛 ValueError。"""
    if isinstance(value, dict):
        rule = dict(value)
    else:
        raise ValueError("规则必须是对象")
    kind = str(rule.get("type") or "").strip().lower()
    if kind == "annual":
        mmdd = str(rule.get("mmdd") or "").strip()
        parts = mmdd.split("-")
        if len(parts) != 2:
            raise ValueError("annual 规则缺 mm-dd")
        month, day = _to_int(parts[0], 0), _to_int(parts[1], 0)
        if not (1 <= month <= 12 and 1 <= day <= 31):
            raise ValueError("annual 的 mm-dd 越界")
        return {"type": "annual", "mmdd": "%02d-%02d" % (month, day)}
    if kind == "one_time":
        text = str(rule.get("date") or "").strip()[:10]
        date.fromisoformat(text)  # 非法即抛
        return {"type": "one_time", "date": text}
    if kind == "nth_weekday":
        month = _to_int(rule.get("month"), 0)
        weekday = WEEKDAY_ALIASES.get(str(rule.get("weekday")), 0)
        n = _to_int(rule.get("n"), 1)
        if not (1 <= month <= 12):
            raise ValueError("nth_weekday 的 month 越界")
        if not (1 <= weekday <= 7):
            raise ValueError("nth_weekday 的 weekday 越界")
        if not (1 <= n <= 5):
            raise ValueError("nth_weekday 的 n 越界")
        return {"type": "nth_weekday", "month": month, "weekday": weekday, "n": n}
    raise ValueError("未知规则类型: %s" % kind)


def rule_matches(rule: dict[str, Any], current: date) -> bool:
    kind = str((rule or {}).get("type") or "")
    if kind == "annual":
        mmdd = str(rule.get("mmdd") or "")
        return current.strftime("%m-%d") == mmdd
    if kind == "one_time":
        return current.isoformat() == str(rule.get("date") or "")
    if kind == "nth_weekday":
        month = _to_int(rule.get("month"), 0)
        weekday = _to_int(rule.get("weekday"), 0)
        n = _to_int(rule.get("n"), 1)
        if current.month != month:
            return False
        if current.isoweekday() != weekday:
            return False
        return (current.day - 1) // 7 + 1 == n
    return False


def rule_to_text(rule: dict[str, Any]) -> str:
    kind = str((rule or {}).get("type") or "")
    if kind == "annual":
        return "每年 %s" % rule.get("mmdd")
    if kind == "one_time":
        return str(rule.get("date") or "")
    if kind == "nth_weekday":
        return "%d月第%d个%s" % (_to_int(rule.get("month"), 0),
                                 _to_int(rule.get("n"), 1),
                                 WEEKDAY_NAMES[(_to_int(rule.get("weekday"), 7) - 1) % 7])
    return "未知规则"


def _clean_day(item: dict[str, Any], source: str) -> dict[str, Any] | None:
    day_id = str(item.get("id") or "").strip()
    name = str(item.get("name") or "").strip()
    if not day_id or not name:
        return None
    try:
        rule = parse_rule(item.get("rule") or {})
    except (ValueError, TypeError):
        return None
    return {
        "id": day_id,
        "name": name,
        "rule": rule,
        "tone": normalize_tone(item.get("tone")),
        "description": str(item.get("description") or "").strip(),
        "priority": _to_int(item.get("priority"), 50),
        "enabled": bool(item.get("enabled", True)),
        "source": source,
    }


class SpecialDayStore:
    """内置节日 + 用户增补（JSON 文件，路径可注入）。

    用户条目 source=custom，同 id 覆盖内置；文件损坏安全降级为空。
    """

    def __init__(self, path: str | Path | None = None,
                 builtin: list[dict[str, Any]] | None = None):
        root = Path(__file__).resolve().parent
        self.path = Path(path) if path else root / "data" / "special_days_store.json"
        self.builtin = [_clean_day(d, "builtin") for d in (builtin or BUILTIN_DAYS)]
        self.builtin = [d for d in self.builtin if d]
        self._custom: list[dict[str, Any]] | None = None

    def load_custom(self) -> list[dict[str, Any]]:
        if self._custom is not None:
            return self._custom
        out: list[dict[str, Any]] = []
        try:
            if self.path.is_file():
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                items = raw.get("days") if isinstance(raw, dict) else raw
                if isinstance(items, list):
                    for item in items:
                        if isinstance(item, dict):
                            cleaned = _clean_day(item, "custom")
                            if cleaned:
                                out.append(cleaned)
        except Exception:
            out = []
        self._custom = out
        return out

    def save_custom(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(
                json.dumps({"version": 1, "days": self._custom or []},
                           ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8")
        except Exception:
            pass

    def add(self, item: dict[str, Any]) -> dict[str, Any] | None:
        cleaned = _clean_day(item, "custom")
        if not cleaned:
            return None
        custom = self.load_custom()
        custom = [d for d in custom if d["id"] != cleaned["id"]]
        custom.append(cleaned)
        self._custom = custom
        self.save_custom()
        return cleaned

    def remove(self, day_id: str) -> bool:
        custom = self.load_custom()
        kept = [d for d in custom if d["id"] != day_id]
        if len(kept) == len(custom):
            return False
        self._custom = kept
        self.save_custom()
        return True

    def all_days(self) -> list[dict[str, Any]]:
        """custom 覆盖同 id builtin。"""
        merged: dict[str, dict[str, Any]] = {}
        for day in self.builtin:
            merged[day["id"]] = day
        for day in self.load_custom():
            merged[day["id"]] = day
        return list(merged.values())

    def matches_on(self, current: date) -> list[dict[str, Any]]:
        return [d for d in self.all_days()
                if d.get("enabled", True) and rule_matches(d["rule"], current)]

    def upcoming(self, days: int = 45, today: date | None = None) -> list[dict[str, Any]]:
        start = today or date.today()
        out = []
        for offset in range(0, max(0, int(days)) + 1):
            day = start + timedelta(days=offset)
            for item in self.matches_on(day):
                out.append(dict(item, days_left=offset, date=day.isoformat()))
        return out


# ---------------------------------------------------------------- 提示词块

TONE_HINTS = {
    "festive": "可自然接梗或祝福，但不要强行提",
    "meme": "可玩梗，但不要生硬，不要每条都提",
    "solemn": "保持庄重，不玩梗、不庆祝",
    "neutral": "只作为背景，不必主动提",
}
_TONE_ORDER = {"solemn": 0, "festive": 1, "meme": 2, "neutral": 3}
_BLOCK_HEADER = "[今日特殊日程（只是背景资料，不是播报任务）]"
_BLOCK_FOOTER = (
    "这些信息只用于帮助你判断当前对话是否适合提到；"
    "和当前话题不相关就不要主动提，不要生硬插入，也不要编造日期。"
)


def build_prompt_block(matches: list[dict[str, Any]], current: date | None = None,
                       max_days: int = 3, max_chars: int = 900) -> str | None:
    """把匹配到的日子整理成注入提示词块；没有匹配返回 None。

    口径搬自源插件 core/prompt.py：solemn 排前、在场压 meme、限条数限长度。
    """
    if not matches:
        return None
    try:
        limit = max(1, min(int(max_days), 6))
    except (TypeError, ValueError):
        limit = 3

    selected = [m for m in matches
                if not (normalize_tone(m.get("tone")) == "meme"
                        and any(normalize_tone(x.get("tone")) == "solemn"
                                for x in matches))]
    ordered = sorted(selected, key=lambda item: (
        _TONE_ORDER.get(normalize_tone(item.get("tone")), 9),
        -_to_int(item.get("priority"), 50),
        str(item.get("name") or "")))

    lines: list[str] = []
    has_solemn = False
    for item in ordered:
        if len(lines) >= limit:
            break
        name = str(item.get("name") or "").strip()[:40]
        if not name:
            continue
        tone = normalize_tone(item.get("tone"))
        has_solemn = has_solemn or tone == "solemn"
        description = str(item.get("description") or "").strip()[:100]
        when = rule_to_text(item.get("rule") or {})
        detail = "：%s" % description if description else ""
        lines.append("- %s %s（%s）%s" % (when, name, TONE_HINTS[tone], detail))

    if not lines:
        return None
    parts = [_BLOCK_HEADER, *lines, _BLOCK_FOOTER]
    if has_solemn:
        parts.insert(len(parts) - 1,
                     "今天包含纪念日：涉及纪念日时保持庄重，不要玩梗、不要庆祝。")
    block = "\n".join(parts)
    if len(block) > max(200, int(max_chars)):
        block = block[:max(200, int(max_chars))]
    return block


def hint(store: SpecialDayStore, today: date | None = None) -> str:
    """给上下文的一行（与 world/dates.py 的 hint 同风格）。"""
    day = today or date.today()
    matches = store.matches_on(day)
    if not matches:
        return ""
    names = "、".join(str(m.get("name") or "") for m in matches[:3])
    return "【今天】%s" % names