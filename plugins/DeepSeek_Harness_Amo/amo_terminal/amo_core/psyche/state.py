# -*- coding: utf-8 -*-
"""人格内部状态树（2026-12-07，动态人格状态系统骨架）。

原则：**人格不是每轮从 prompt 重建的文本，而是一个持续运行的状态对象。**

这里只定义「状态长什么样、怎么存、怎么演进」；维度之间的影响关系在
``couplings.py``，驱动整个循环的引擎在 ``engine.py``。personhood /
life-narrative 等后续模块往这些槽位里填维度即可，不需要改骨架。

状态分六层（都可独立落盘、独立测试）：

- ``mood``        情绪（valence/arousal/dominant），向基线衰减
- ``drives``      动机（connection/novelty/order/rest），不满足则升
- ``judgments``   判断（对某话题的自有立场 stance + confidence）
- ``trust``       关系信任（按对象 umo 分开记）
- ``commitments`` 承诺追踪（open/kept/broken/overdue）
- ``self_model``  自我认知（观点史 opinions / 教训 lessons / 特质 traits）

外加 ``episodes``（近期经历环形缓冲）与 ``voice``（语气使用记录，
保证她不应每次用相同语气）。
"""

from __future__ import annotations

import time

SCHEMA = 1

MOOD_BASELINE = {"valence": 0.0, "arousal": 0.25}

DEFAULT_TRAITS = {
    "warmth": 0.60,
    "humor": 0.50,
    "stubbornness": 0.40,
    "expressiveness": 0.50,
    "caution": 0.50,
}

DEFAULT_DRIVES = {
    "connection": 0.45,
    "novelty": 0.30,
    "order": 0.30,
    "rest": 0.40,
}

# 每个动机每分钟自然上升的速率（不满足的代价）
DRIVE_RISE_PER_MIN = {
    "connection": 0.010,
    "novelty": 0.008,
    "order": 0.005,
    "rest": 0.006,
}

MAX_EPISODES = 40
MAX_LESSONS = 20
MAX_OPINIONS = 60
MAX_VOICE_STYLES = 12


def clamp(x, lo=-1.0, hi=1.0):
    try:
        v = float(x)
    except (TypeError, ValueError):
        v = 0.0
    return lo if v < lo else (hi if v > hi else v)


def _num(x, default=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return float(default)


class PsycheState:
    """持续演化的内部人格状态。所有字段都是普通 dict/list，可 JSON 落盘。"""

    def __init__(self, data=None, *, now: float = 0.0):
        now = float(now or time.time())
        data = dict(data or {})
        self.schema = int(data.get("schema") or SCHEMA)
        self.created_at = _num(data.get("created_at"), now)
        self.tick_at = _num(data.get("tick_at"), now)
        self.revision = int(data.get("revision") or 0)

        mood = dict(MOOD_BASELINE)
        mood.update(data.get("mood") or {})
        self.mood = {
            "valence": clamp(mood.get("valence", 0.0)),
            "arousal": clamp(mood.get("arousal", 0.25), 0.0, 1.0),
            "dominant": str(mood.get("dominant") or ""),
            "updated_at": _num(mood.get("updated_at"), now),
        }

        drives = dict(DEFAULT_DRIVES)
        drives.update(data.get("drives") or {})
        self.drives = {k: clamp(_num(v, 0.3), 0.0, 1.0) for k, v in drives.items()}

        self.judgments = dict(data.get("judgments") or {})
        self.trust = dict(data.get("trust") or {})
        self.commitments = list(data.get("commitments") or [])
        self.opinions = list(data.get("opinions") or [])
        self.lessons = list(data.get("lessons") or [])
        self.episodes = list(data.get("episodes") or [])

        traits = dict(DEFAULT_TRAITS)
        traits.update(data.get("traits") or {})
        self.traits = {k: clamp(_num(v, 0.5), 0.0, 1.0) for k, v in traits.items()}

        voice = dict(data.get("voice") or {})
        self.voice = {"styles": list(voice.get("styles") or [])[-MAX_VOICE_STYLES:]}

    # --- 序列化 ------------------------------------------------------------

    def to_dict(self) -> dict:
        return {
            "schema": self.schema,
            "created_at": self.created_at,
            "tick_at": self.tick_at,
            "revision": self.revision,
            "mood": dict(self.mood),
            "drives": dict(self.drives),
            "judgments": {k: dict(v) for k, v in self.judgments.items()},
            "trust": {k: dict(v) for k, v in self.trust.items()},
            "commitments": [dict(c) for c in self.commitments],
            "opinions": [dict(o) for o in self.opinions],
            "lessons": [dict(x) for x in self.lessons],
            "episodes": [dict(e) for e in self.episodes],
            "traits": dict(self.traits),
            "voice": {"styles": list(self.voice.get("styles") or [])},
        }

    @classmethod
    def from_dict(cls, data) -> "PsycheState":
        return cls(data or {})

    def clone(self) -> "PsycheState":
        return PsycheState(self.to_dict())

    # --- 局部访问 -----------------------------------------------------------

    def touch(self, now: float) -> None:
        self.tick_at = float(now)
        self.revision += 1

    def trust_of(self, umo: str) -> dict:
        row = self.trust.get(str(umo or ""))
        return dict(row) if isinstance(row, dict) else {}

    def open_commitments(self):
        return [c for c in self.commitments if c.get("status") == "open"]

    def judgment(self, topic: str) -> dict:
        row = self.judgments.get(str(topic or ""))
        return dict(row) if isinstance(row, dict) else {}

    # --- 写入原语（供 couplings/engine 调用，也供测试直接驱动） -------------

    def shift_mood(self, d_valence: float, d_arousal: float = 0.0, *,
                   dominant: str = "", now: float = 0.0) -> None:
        self.mood["valence"] = clamp(self.mood["valence"] + float(d_valence))
        self.mood["arousal"] = clamp(self.mood["arousal"] + float(d_arousal), 0.0, 1.0)
        if dominant:
            self.mood["dominant"] = str(dominant)
        self.mood["updated_at"] = float(now or time.time())

    def add_episode(self, kind: str, summary: str, *, at: float = 0.0,
                    valence: float = 0.0, payload: dict | None = None) -> dict:
        ep = {
            "at": float(at or time.time()),
            "kind": str(kind or ""),
            "summary": str(summary or ""),
            "valence": clamp(valence),
        }
        if payload:
            ep["payload"] = dict(payload)
        self.episodes.append(ep)
        if len(self.episodes) > MAX_EPISODES:
            del self.episodes[: len(self.episodes) - MAX_EPISODES]
        return ep

    def add_lesson(self, error: str, lesson: str, *, at: float = 0.0,
                   topic: str = "", weight: float = 1.0) -> dict:
        item = {
            "at": float(at or time.time()),
            "error": str(error or ""),
            "lesson": str(lesson or ""),
            "topic": str(topic or ""),
            "weight": clamp(float(weight), 0.0, 3.0),
        }
        self.lessons.append(item)
        if len(self.lessons) > MAX_LESSONS:
            del self.lessons[: len(self.lessons) - MAX_LESSONS]
        return item

    def record_opinion(self, topic: str, stance: float, *, at: float = 0.0,
                       note: str = "") -> dict | None:
        """观点变化达到阈值才记一条史（用于「意识到自己前后观点变化」）。"""
        topic = str(topic or "")
        stance = clamp(stance)
        prev = None
        for o in reversed(self.opinions):
            if o.get("topic") == topic:
                prev = o
                break
        if prev is not None and abs(stance - _num(prev.get("stance"))) < 0.15:
            return None
        item = {"topic": topic, "stance": stance, "at": float(at or time.time()),
                "note": str(note or "")}
        self.opinions.append(item)
        if len(self.opinions) > MAX_OPINIONS:
            del self.opinions[: len(self.opinions) - MAX_OPINIONS]
        return item

    def add_commitment(self, text: str, *, to: str = "", due: float | None = None,
                       at: float = 0.0) -> dict:
        c = {
            "id": "c%d" % (len(self.commitments) + 1),
            "text": str(text or ""),
            "to": str(to or ""),
            "due": float(due) if due is not None else None,
            "status": "open",
            "created_at": float(at or time.time()),
            "resolved_at": None,
        }
        self.commitments.append(c)
        return c

    def note_style(self, style: str) -> None:
        styles = self.voice.setdefault("styles", [])
        styles.append(str(style or ""))
        if len(styles) > MAX_VOICE_STYLES:
            del styles[: len(styles) - MAX_VOICE_STYLES]


__all__ = ["PsycheState", "SCHEMA", "clamp"]