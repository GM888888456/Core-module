# -*- coding: utf-8 -*-
"""睡眠账本与困意档（移植自 astrbot_plugin_dafeiyu_sleep 的 v0.7~v0.8 逻辑）。

现有 sleep_cycle.py 只管「现在是不是在睡」的状态机；这个模块补上它没有的
**量化账本**，常量与公式原样搬自源插件：

- 熬夜账本：只留最近 7 天，亏空 = 各晚睡超出分钟之和（午睡按 40% 抵扣、
  单次封顶 240 分钟）；
- 陪聊宽限阶梯：7 天亏空 <3h→4h / 3~6h→90m / 6~10h→30m / ≥10h→不陪；
  亏空 ≥3h 时困意爬坡加速（起点 +1 档、升档间隔减半）；
- 困意爬坡：起点档 + 经过时长 ÷ 升档间隔；硬顶前 25% ≥2 档、最后 30 分钟
  =3 档——保证溜走/截断时她一定困得说不出整句；
- 次日熬夜档：≥45 分钟轻 / ≥60 很困 / ≥240 通宵；
- 困类状态行节流：当日最多注入 3 次，防「每条都喊困」。

存储走注入的 JSON 文件路径（默认 data/sleep_ledger.json），纯逻辑、
不 import astrbot，单测直接打。
"""
from __future__ import annotations

import json
import random
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

# 统一时区：账本的「今天」按配置时区算，不吃服务器本地时区（容器常跑 UTC，
# datetime.now() 会把北京 10 点算成凌晨 2 点，跨天/账本就错位）。拿不到时钟
# 就退回 date.today()，与旧行为一致。
try:
    from clock import today as _clock_today
except Exception:
    def _clock_today():
        return date.today()

# ---- 常量（与源插件一致）----
GRACE_ACT_WIN_MIN = 10        # 到点"正在聊"判定窗口（分钟）
GRACE_STEP_CHOICES = (30, 45, 60)   # 困意爬坡升档间隔（分钟，每夜随机抽）
GRACE_HARD_CAP_MIN = 240      # 宽限 4 小时硬顶
GRACE_LADDER = ((180, 240), (360, 90), (600, 30))  # 7天亏空(min)→陪聊上限(min)
DEFICIT_FAST_MIN = 180        # 亏空≥3h → 爬坡加速
STAYUP_TIER_MIN = (45, 60, 240)  # 次日事实行分级阈值
NAP_RELIEVE_RATIO = 0.4       # 午睡缓解账本亏空的比例
NAP_RELIEVE_CAP = 240         # 单次午睡最多抵扣的分钟数
EARLY_BED_CAP = 90            # 次日早睡前移上限（分钟）
SILENT_TIER_MAP = {"轻": 1, "中": 2, "重": 3, "从不": 99}
DROWSY_SAY_MAX = 3            # 困类状态行每日最多注入次数

#: 次日熬夜档 → 事实行说法
STAYUP_TIER_TEXT = {
    0: "",
    1: "昨晚睡得晚，今天有点没睡醒。",
    2: "昨晚睡得太晚，今天很困，反应慢半拍。",
    3: "昨晚几乎通宵，今天整个人是飘的。",
}


def _m2s(minutes: float) -> float:
    return float(minutes) * 60.0


def fmt_hm(ts: float) -> str:
    try:
        dt = datetime.fromtimestamp(float(ts))
        return "%02d:%02d" % (dt.hour, dt.minute)
    except Exception:
        return "--:--"


class SleepLedger:
    """熬夜/午睡账本 + 宽限与困意档计算。

    state 结构（落盘 JSON）::

        {
          "nights": [{"date": "...", "bed_ts": f, "wake_ts": f,
                      "insomnia": bool, "stayup_min": f}],
          "naps":   [{"date": "...", "minutes": f}],
          "drowsy_said": {"date": "...", "n": int}
        }
    """

    def __init__(self, path: str | Path | None = None,
                 sleep_hours_base: float = 7.5):
        root = Path(__file__).resolve().parent
        self.path = Path(path) if path else root / "data" / "sleep_ledger.json"
        self.sleep_hours_base = max(4.0, float(sleep_hours_base))
        self._cache: dict[str, Any] | None = None

    # ---------- 读写 ----------

    def _empty(self) -> dict[str, Any]:
        return {"nights": [], "naps": [], "drowsy_said": {}}

    def load(self) -> dict[str, Any]:
        if self._cache is not None:
            return self._cache
        data = self._empty()
        try:
            if self.path.is_file():
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    for key in ("nights", "naps"):
                        items = raw.get(key)
                        if isinstance(items, list):
                            data[key] = [i for i in items if isinstance(i, dict)]
                    said = raw.get("drowsy_said")
                    if isinstance(said, dict):
                        data["drowsy_said"] = said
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

    # ---------- 记账 ----------

    def _prune(self, today: date | None = None) -> None:
        """账本只留最近 7 天（负数条目=午睡抵扣，随窗口一起淡出）。"""
        cut = ((today or _clock_today()) - timedelta(days=7)).isoformat()
        data = self.load()
        data["nights"] = [e for e in data["nights"] if str(e.get("date", "")) > cut]
        data["naps"] = [e for e in data["naps"] if str(e.get("date", "")) > cut]

    def record_night(self, bed_ts: float, wake_ts: float,
                     insomnia: bool = False,
                     today: date | None = None) -> dict[str, Any]:
        """记一夜：算实际睡眠时长与「晚睡超出分钟」（stayup_min）。

        stayup_min = 相对「基准入睡应睡醒时刻」的超出——简化口径：
        实际睡眠不足 sleep_hours_base 的部分 + 入睡晚于 01:00 的偏移，
        取较大者作为熬夜亏空（与源插件 _night_debt_reason 的口径一致：
        失眠 / 01:00~06:00 间才睡 / 不足 6h 才算欠觉）。
        """
        day = (today or datetime.fromtimestamp(float(bed_ts)).date()).isoformat()
        bed = float(bed_ts)
        wake = float(wake_ts)
        dur_h = max(0.0, (wake - bed) / 3600.0)
        wall = datetime.fromtimestamp(bed)
        minutes_of_day = wall.hour * 60 + wall.minute
        late = bool(insomnia) or (60 <= minutes_of_day < 360)  # 01:00~06:00
        short = max(0.0, (self.sleep_hours_base - dur_h) * 60.0)
        late_min = 0.0
        if 60 <= minutes_of_day < 1440:
            late_min = float(minutes_of_day - 60)  # 晚于 01:00 的部分
        elif minutes_of_day < 60:
            late_min = float(minutes_of_day + 1440 - 60)
        stayup = max(0.0, max(short, late_min) if (late or dur_h < 6.0) else 0.0)
        entry = {"date": day, "bed_ts": bed, "wake_ts": wake,
                 "insomnia": bool(insomnia), "dur_h": round(dur_h, 2),
                 "stayup_min": round(stayup, 1)}
        data = self.load()
        data["nights"] = [e for e in data["nights"] if e.get("date") != day]
        data["nights"].append(entry)
        data["nights"].sort(key=lambda e: str(e.get("date", "")))
        self._prune()
        self.save()
        return entry

    def record_nap(self, minutes: float, today: date | None = None) -> float:
        """记午睡：返回本次实际抵扣的亏空分钟（40%、单次封顶 240）。"""
        day = (today or _clock_today()).isoformat()
        minutes = max(0.0, float(minutes))
        relieved = min(NAP_RELIEVE_CAP, minutes * NAP_RELIEVE_RATIO)
        data = self.load()
        data["naps"].append({"date": day, "minutes": round(minutes, 1),
                             "relieved": round(relieved, 1)})
        self._prune()
        self.save()
        return relieved

    # ---------- 亏空与宽限 ----------

    def deficit(self, today: date | None = None) -> float:
        """7 天净亏空（分钟）：熬夜之和 − 午睡抵扣。"""
        self._prune(today)
        data = self.load()
        gross = sum(float(e.get("stayup_min") or 0) for e in data["nights"])
        relieved = sum(float(e.get("relieved") or 0) for e in data["naps"])
        return round(gross - relieved, 1)

    def grace_allowance_min(self, today: date | None = None) -> float:
        """7 天亏空 → 今晚陪聊上限阶梯：<3h→240 / 3~6h→90 / 6~10h→30 / ≥10h→0。"""
        d = self.deficit(today)
        for thr, cap in GRACE_LADDER:
            if d < thr:
                return float(cap)
        return 0.0

    def grace_start(self, now_ts: float, allow_min: float,
                    insomnia_last: bool = False,
                    rng: random.Random | None = None) -> dict[str, Any]:
        """到点还在聊 → 开一段陪聊宽限：硬顶、升档间隔、起始档。

        亏空 ≥3h → 起始档 +1、升档间隔减半（源插件 DEFICIT_FAST_MIN 口径）。
        """
        chooser = rng or random.Random()
        step = float(chooser.choice(GRACE_STEP_CHOICES))
        start_level = 2 if insomnia_last else 1  # 失眠夜中档起
        if self.deficit() >= DEFICIT_FAST_MIN:
            start_level = min(3, start_level + 1)
            step = step / 2.0
        return {
            "bed_ts": float(now_ts),
            "hard_cap": float(now_ts) + _m2s(allow_min),
            "step_min": step,
            "start_level": start_level,
            "allow_min": float(allow_min),
        }

    def grace_level(self, now_ts: float, grace: dict[str, Any]) -> int:
        """困意爬坡档位 1~3：起点 + 经过时长÷间隔；硬顶前必到重档。"""
        if not grace:
            return 0
        bed_ts = float(grace.get("bed_ts") or now_ts)
        hard_cap = float(grace.get("hard_cap") or now_ts)
        step = max(10.0, float(grace.get("step_min") or 45.0))
        start_level = max(1, int(grace.get("start_level") or 1))
        level = start_level + int((now_ts - bed_ts) / (step * 60.0))
        level = max(1, min(3, level))
        if hard_cap - now_ts <= 30 * 60:
            level = 3
        elif hard_cap - now_ts <= (hard_cap - bed_ts) * 0.25:
            level = max(level, 2)
        return level

    # ---------- 次日状态 ----------

    @staticmethod
    def stayup_tier_of(stayup_min: float) -> int:
        """熬夜分钟 → 次日档：0 无 / 1 轻 / 2 很困 / 3 通宵。"""
        value = float(stayup_min or 0)
        if value >= STAYUP_TIER_MIN[2]:
            return 3
        if value >= STAYUP_TIER_MIN[1]:
            return 2
        if value >= STAYUP_TIER_MIN[0]:
            return 1
        return 0

    def last_night(self) -> dict[str, Any] | None:
        data = self.load()
        nights = data["nights"]
        return dict(nights[-1]) if nights else None

    def night_debt_reason(self) -> tuple[str, str] | None:
        """昨晚欠觉事实：失眠 / 晚于 01:00 / 不足 6h 才有原因可提。

        返回 (入睡时刻, 时长串) 或 None；睡够 7.5h 时长串为空。
        """
        night = self.last_night()
        if not night:
            return None
        bed = float(night.get("bed_ts") or 0)
        wake = float(night.get("wake_ts") or 0)
        if not bed or wake <= bed:
            return None
        dur_h = (wake - bed) / 3600.0
        late = bool(night.get("insomnia")) or int(night.get("stayup_min") or 0) > 0
        if not (late or dur_h < 6.0):
            return None
        dur = "、只睡了 %.1f 小时" % dur_h if dur_h < 7.5 else ""
        return fmt_hm(bed), dur

    def morning_fact(self) -> str:
        """晨间事实行：昨晚作息自己知道就行，别主动念叨（源插件模板口径）。"""
        night = self.last_night()
        if not night:
            return ""
        return ("[系统信息-昨晚作息] 你昨晚 %s 入睡、%s 醒来，睡眠 %.1f 小时。"
                "这份作息自己知道就行，别主动汇报念叨；被问起或真觉得没睡醒，"
                "再自然提一句。"
                % (fmt_hm(float(night.get("bed_ts") or 0)),
                   fmt_hm(float(night.get("wake_ts") or 0)),
                   float(night.get("dur_h") or 0)))

    def tier_line(self, today: date | None = None) -> str:
        """次日事实行：按昨晚熬夜档给一句（档 0 返回空串）。"""
        night = self.last_night()
        if not night:
            return ""
        tier = self.stayup_tier_of(float(night.get("stayup_min") or 0))
        return STAYUP_TIER_TEXT.get(tier, "")

    # ---------- 节流 ----------

    def drowsy_gate(self, today: date | None = None) -> bool:
        """困类状态行节流：当日第 1~3 次放行，之后不再注入。"""
        day = (today or _clock_today()).isoformat()
        data = self.load()
        said = data.get("drowsy_said") or {}
        if str(said.get("date") or "") != day:
            said = {"date": day, "n": 0}
        if int(said.get("n") or 0) >= DROWSY_SAY_MAX:
            data["drowsy_said"] = said
            self.save()
            return False
        said["n"] = int(said.get("n") or 0) + 1
        data["drowsy_said"] = said
        self.save()
        return True