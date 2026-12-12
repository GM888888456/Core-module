# -*- coding: utf-8 -*-
"""本地生理期周期引擎（移植自 astrbot_plugin_menstrual_cycle 的 engine/models）。

Medical 插件不在时，Terminal 以前只能降级成「非生理期」——生理期这条线
整个断掉。这个模块补上本地确定性推算：

- 不依赖网络与 LLM，同样的输入永远得到同样的输出；
- 周期长度用历史中位数平滑（剔离群、样本少时向默认值靠拢）；
- 情绪用「28 天等效日」关键帧插值，短周期/长周期都能自然伸缩；
- 日间微扰用 (种子 + 日期) 派生，同一天内稳定，跨天换一种心情。

对外口径对齐现有消费方（human_state / physiology / schedule_engine 的
``period`` dict）：``{"day", "phase", "phase_day", "tone", "pain",
"reply_mult", "days_to_next", "cycle_days", "bleed_days", "next_start"}``。
阶段名沿用现有中文：月经期 / 卵泡期 / 排卵期 / 黄体期 / 经前期（PMS）/ 非生理期。

纯逻辑模块：不 import astrbot，存储走注入的 JSON 文件路径，方便单测。
"""
from __future__ import annotations

import json
import random
import statistics
from datetime import date, timedelta
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------- 常量

REFERENCE_CYCLE = 28.0  # 关键帧固定在 28 天轴上，实际周期按比例伸缩
MIN_CYCLE_DAYS = 15
MAX_CYCLE_DAYS = 90
DEFAULT_CYCLE_LENGTH = 28
DEFAULT_BLEED_DAYS = 5

#: (28 天等效日, 情绪向量)：valence, arousal, energy, stress, pain,
#: sensitive, libido, social —— 直接搬自源插件 engine._KEYFRAMES
_KEYFRAMES: tuple[tuple[float, tuple], ...] = (
    (1.0, (-0.50, 0.30, 0.22, 0.65, 0.80, 0.75, 0.12, 0.30)),
    (3.0, (-0.35, 0.35, 0.30, 0.55, 0.62, 0.72, 0.15, 0.35)),
    (5.0, (-0.12, 0.40, 0.42, 0.42, 0.32, 0.60, 0.22, 0.45)),
    (8.0, (0.25, 0.52, 0.65, 0.30, 0.08, 0.42, 0.42, 0.62)),
    (11.0, (0.50, 0.62, 0.82, 0.22, 0.05, 0.36, 0.62, 0.78)),
    (14.0, (0.68, 0.78, 0.86, 0.20, 0.05, 0.40, 0.86, 0.88)),
    (16.0, (0.60, 0.70, 0.78, 0.26, 0.08, 0.45, 0.70, 0.80)),
    (19.0, (0.40, 0.55, 0.62, 0.36, 0.10, 0.50, 0.50, 0.65)),
    (22.0, (0.18, 0.48, 0.50, 0.50, 0.18, 0.62, 0.42, 0.55)),
    (25.0, (-0.10, 0.55, 0.40, 0.66, 0.28, 0.75, 0.28, 0.40)),
    (27.0, (-0.32, 0.58, 0.32, 0.74, 0.38, 0.84, 0.22, 0.32)),
    (28.0, (-0.42, 0.55, 0.28, 0.70, 0.50, 0.85, 0.18, 0.30)),
)

#: 各阶段的行为口径（源插件 PHASE_SPECS 的浓缩版，供提示词/台词用）
PHASE_BEHAVIORS: dict[str, tuple[str, ...]] = {
    "月经期": (
        "想被照顾，但不想被反复询问；一句「嗯」可能就是全部力气",
        "想吃热的、甜的，想抱着热水袋不动",
        "被催、被安排事情时容易直接冷下来",
        "疼得厉害时会突然安静，不是生气，是没力气",
    ),
    "卵泡期": (
        "话变多，愿意分享小事，想出门想见人",
        "能接玩笑，也能开玩笑，心情好到愿意把小账一笔勾掉",
    ),
    "排卵期": (
        "想被夸，会主动制造被夸的机会，对喜欢的人容忍度最高",
        "做决定快，也更容易答应事情",
    ),
    "黄体期": (
        "耐心变短，对语气和措辞格外敏感，容易把小事往坏处想",
        "想被确认「你还是在意我的」，不想听道理只想被站在同一边",
    ),
    "经前期（PMS）": (
        "易哭、易炸，情绪来得又快又猛",
        "对「你是不是要来例假了」这句话极度反感",
        "需要被哄，但拒绝明说；嘴上说没事，其实在等人再问一次",
    ),
}

PHASE_ORDER = ("月经期", "卵泡期", "排卵期", "黄体期", "经前期（PMS）")


def clamp(value: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, float(value)))


# ---------------------------------------------------------------- 记录存储


class CycleStore:
    """经期记录存 JSON 文件：``{"starts": [...], "ends": {...}, "settings": {...}}``。

    路径可注入；文件不存在/损坏时安全降级为空档案，绝不抛异常打断调用方。
    """

    def __init__(self, path: str | Path | None = None):
        root = Path(__file__).resolve().parent
        self.path = Path(path) if path else root / "data" / "menstrual_cycles.json"
        self._cache: dict[str, Any] | None = None

    # ---------- 读写 ----------

    def _empty(self) -> dict[str, Any]:
        return {"starts": [], "ends": {}, "settings": {
            "cycle_length": DEFAULT_CYCLE_LENGTH,
            "bleed_days": DEFAULT_BLEED_DAYS,
        }}

    def load(self) -> dict[str, Any]:
        if self._cache is not None:
            return self._cache
        data = self._empty()
        try:
            if self.path.is_file():
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    starts = [str(s)[:10] for s in (raw.get("starts") or [])
                              if isinstance(s, str) and len(s) >= 10]
                    data["starts"] = sorted(set(starts))
                    ends = raw.get("ends") or {}
                    if isinstance(ends, dict):
                        data["ends"] = {str(k)[:10]: str(v)[:10]
                                        for k, v in ends.items()
                                        if isinstance(v, str) and len(v) >= 10}
                    settings = raw.get("settings") or {}
                    if isinstance(settings, dict):
                        data["settings"].update(settings)
        except Exception:
            pass
        self._cache = data
        return data

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(
                json.dumps(self._cache or self._empty(), ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8")
        except Exception:
            pass

    # ---------- 记录操作 ----------

    def add_start(self, day: date | str) -> None:
        text = _day_text(day)
        if not text:
            return
        data = self.load()
        if text not in data["starts"]:
            data["starts"].append(text)
            data["starts"].sort()
            self.save()

    def add_end(self, start: date | str, end: date | str) -> None:
        s, e = _day_text(start), _day_text(end)
        if not s or not e:
            return
        data = self.load()
        data["ends"][s] = e
        self.save()

    def set_setting(self, key: str, value: Any) -> None:
        data = self.load()
        data["settings"][key] = value
        self.save()

    def starts(self) -> list[date]:
        out = []
        for text in self.load()["starts"]:
            try:
                out.append(date.fromisoformat(text))
            except ValueError:
                continue
        return out

    def sorted_periods(self) -> list[tuple[date, date | None]]:
        """(开始日, 结束日或 None) 按开始日升序。"""
        data = self.load()
        out = []
        for start in self.starts():
            end_text = data["ends"].get(start.isoformat())
            end = None
            if end_text:
                try:
                    end = date.fromisoformat(end_text)
                except ValueError:
                    end = None
            out.append((start, end))
        return out


def _day_text(value: Any) -> str:
    if isinstance(value, date):
        return value.isoformat()
    text = str(value or "").strip()
    return text[:10] if len(text) >= 10 else ""


def _parse_day(value: Any) -> date | None:
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    if len(text) >= 10:
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            return None
    return None


# ---------------------------------------------------------------- 周期推算


def cycle_lengths(periods: list[tuple[date, date | None]]) -> list[int]:
    """相邻开始日差值里可信的周期长度（15~90 天之间）。"""
    return [
        (b[0] - a[0]).days
        for a, b in zip(periods, periods[1:])
        if MIN_CYCLE_DAYS <= (b[0] - a[0]).days <= MAX_CYCLE_DAYS
    ]


def estimate_cycle_length(periods: list[tuple[date, date | None]],
                          default: int = DEFAULT_CYCLE_LENGTH) -> tuple[int, bool]:
    """返回 (周期长度, 是否来自真实历史)。中位数平滑 + 剔离群 + 样本少时混合默认。"""
    diffs = cycle_lengths(periods)
    if not diffs:
        return max(20, min(45, int(default))), False
    recent = diffs[-6:]
    median = statistics.median(recent)
    # 漏记一次会让差值近乎翻倍，先剔除离群再取中位数
    kept = [d for d in recent if 0.6 * median <= d <= 1.7 * median] or recent
    median = statistics.median(kept)
    if len(kept) >= 3:
        return int(round(median)), True
    blended = median * len(kept) / 3 + default * (3 - len(kept)) / 3
    return int(round(blended)), True


def estimate_bleed_days(periods: list[tuple[date, date | None]],
                        default: int = DEFAULT_BLEED_DAYS) -> int:
    """经期长度用已结束记录的中位数（只算 2~12 天，防误记）。"""
    lengths = []
    for start, end in periods:
        if end is None:
            continue
        length = (end - start).days + 1
        if 2 <= length <= 12:
            lengths.append(length)
    if not lengths:
        return max(2, min(10, int(default)))
    return max(2, min(10, int(round(statistics.median(lengths[-6:])))))


def cycle_variability(periods: list[tuple[date, date | None]]) -> tuple[float, bool]:
    """周期稳定度：(相对离散度 MAD/中位数, 是否不规律)。"""
    diffs = cycle_lengths(periods)
    if len(diffs) < 3:
        return 0.0, False
    recent = diffs[-8:]
    median = statistics.median(recent)
    if median <= 0:
        return 0.0, False
    mad = statistics.median(sorted(abs(item - median) for item in recent))
    spread = max(recent) - min(recent)
    irregular = mad / median >= 0.09 or spread >= 10
    return round(mad / median, 3), irregular


def emotion_vector(reference_day: float) -> tuple:
    """在关键帧上做分段线性插值，返回 8 维情绪向量（允许取模）。"""
    day = (reference_day - 1.0) % REFERENCE_CYCLE + 1.0
    if day <= _KEYFRAMES[0][0]:
        return _KEYFRAMES[0][1]
    for (day_a, vec_a), (day_b, vec_b) in zip(_KEYFRAMES, _KEYFRAMES[1:]):
        if day_a <= day <= day_b:
            span = day_b - day_a or 1.0
            t = (day - day_a) / span
            return tuple(a + (b - a) * t for a, b in zip(vec_a, vec_b))
    return _KEYFRAMES[-1][1]


def _phase_key_for(reference_day: float, cycle_length: int,
                   period_length: int) -> str:
    """按比例给出各阶段的 28 天等效日区间（左闭右开），落哪个算哪个。"""
    scale = REFERENCE_CYCLE / max(1, cycle_length)
    period_end = period_length * scale
    ovulation_center = REFERENCE_CYCLE * 0.50
    bounds = {
        "月经期": (1.0, max(2.0, period_end + scale)),
        "卵泡期": (max(2.0, period_end + scale), ovulation_center - 1.5),
        "排卵期": (ovulation_center - 1.5, ovulation_center + 1.5),
        "黄体期": (ovulation_center + 1.5, REFERENCE_CYCLE * 0.79),
        "经前期（PMS）": (REFERENCE_CYCLE * 0.79, REFERENCE_CYCLE + 1.0),
    }
    for key in PHASE_ORDER:
        low, high = bounds[key]
        if low <= reference_day < high:
            return key
    return "经前期（PMS）"


def _jitter(seed_text: str, day: date) -> tuple:
    """日间微扰：(种子+日期) 派生，同一天稳定，跨天换心情。"""
    rng = random.Random(seed_text + ":" + day.isoformat())
    return tuple(rng.uniform(-1, 1) for _ in range(8))


#: 关键帧向量下标 → 名称（与 _KEYFRAMES 注释一致）
_VEC_KEYS = ("valence", "arousal", "energy", "stress", "pain",
             "sensitive", "libido", "social")


def emotion_dict(reference_day: float, seed_text: str = "amo",
                 day: date | None = None) -> dict[str, float]:
    """插值 + 微扰后的情绪向量 dict（0~1，pain 单独放宽抖动）。"""
    base = emotion_vector(reference_day)
    if day is None:
        return dict(zip(_VEC_KEYS, base))
    jitter = _jitter(seed_text, day)
    out = {}
    for name, value, jit in zip(_VEC_KEYS, base, jitter):
        amp = 0.08 if name == "pain" else 0.05
        out[name] = clamp(value + jit * amp)
    return out


# ---------------------------------------------------------------- 对外快照


def period_snapshot(store: CycleStore, today: date | None = None,
                    seed_text: str = "amo", enabled: bool = True) -> dict[str, Any]:
    """算出今天该用什么 ``period`` dict。

    无记录（或没启用）时返回与旧降级一致的「非生理期」安全值，
    调用方（human_state/physiology/schedule_engine）无需改动。
    """
    blank = {"day": 0, "phase": "非生理期", "phase_day": 0, "tone": "",
             "pain": 0, "reply_mult": 1.0, "days_to_next": 0,
             "cycle_days": 0, "bleed_days": 0, "next_start": ""}
    if not enabled:
        return blank
    day = today or date.today()
    periods = store.sorted_periods()
    if not periods:
        return blank
    settings = store.load()["settings"]
    cycle_len, _real = estimate_cycle_length(
        periods, int(settings.get("cycle_length") or DEFAULT_CYCLE_LENGTH))
    bleed_len = estimate_bleed_days(
        periods, int(settings.get("bleed_days") or DEFAULT_BLEED_DAYS))

    last_start = periods[-1][0]
    if day < last_start:
        return blank  # 还没到最近一次记录，不瞎猜未来
    days_since = (day - last_start).days
    if days_since > cycle_len + 3:
        # 超期未记录：不硬算阶段，只给「可能快来」的弱信号
        return dict(blank, days_to_next=max(1, cycle_len - days_since % cycle_len)
                    if days_since < 2 * cycle_len else 0,
                    cycle_days=cycle_len, bleed_days=bleed_len,
                    next_start=(last_start + timedelta(days=cycle_len)).isoformat())

    cycle_day = days_since % cycle_len + 1
    scale = REFERENCE_CYCLE / max(1, cycle_len)
    reference_day = cycle_day / scale
    phase = _phase_key_for(reference_day, cycle_len, bleed_len)

    # 疼痛：关键帧 pain（0~1）× 10，加经期内逐日衰减
    vec = emotion_dict(reference_day, seed_text, day)
    pain = vec["pain"]
    if phase == "月经期":
        bleed_day = min(days_since + 1, bleed_len)
        pain *= clamp(1.0 - 0.12 * (bleed_day - 1), 0.4, 1.0)
    pain_int = int(round(pain * 10))

    # 下次预测
    next_start = last_start + timedelta(days=cycle_len)
    days_to_next = max(0, (next_start - day).days)
    if days_to_next == 0 and phase != "月经期":
        days_to_next = cycle_len

    tone = {
        "月经期": "软", "卵泡期": "亮", "排卵期": "撩",
        "黄体期": "钝", "经前期（PMS）": "脆",
    }.get(phase, "")
    reply_mult = {"月经期": 0.8, "卵泡期": 1.1, "排卵期": 1.15,
                  "黄体期": 0.95, "经前期（PMS）": 0.9}.get(phase, 1.0)

    return {
        "day": days_since + 1 if phase == "月经期" else 0,
        "phase": phase,
        "phase_day": cycle_day,
        "tone": tone,
        "pain": pain_int,
        "reply_mult": reply_mult,
        "days_to_next": days_to_next,
        "cycle_days": cycle_len,
        "bleed_days": bleed_len,
        "next_start": next_start.isoformat(),
        "emotion": {k: round(v, 3) for k, v in vec.items()},
        "behaviors": list(PHASE_BEHAVIORS.get(phase, ())),
    }


def prompt_summary(snapshot: dict[str, Any]) -> str:
    """给上下文的一两行摘要；非生理期/无数据返回空串。"""
    snap = snapshot or {}
    phase = str(snap.get("phase") or "非生理期")
    if phase == "非生理期":
        return ""
    pain = int(snap.get("pain") or 0)
    line = "目前处于%s（周期第%s天）" % (phase, snap.get("phase_day") or "?")
    if pain >= 4:
        line += "，腹部坠痛、身体敏感"
    elif phase == "经前期（PMS）":
        line += "，情绪容易到临界点"
    if snap.get("days_to_next"):
        line += "；离下次大约还有%s天" % snap["days_to_next"]
    return line + "。"