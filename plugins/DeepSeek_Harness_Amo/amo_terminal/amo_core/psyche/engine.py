# -*- coding: utf-8 -*-
"""人格状态引擎（2026-12-07）。

把 ``PsycheState``（状态长什么样）和 ``couplings``（模块怎么互相影响）
跑成一个**持续运行的状态机**：

- 每次外部事件（用户说话/她说话/行动结果/记忆唤起）先 ``evolve`` 把状态
  推到当前时刻，再走对应闭环（记忆→情绪→判断→行动→经历→人格）；
- ``tick`` 由宿主周期性调用（无事件时状态也在缓慢演化）；
- ``persona_fragment`` 输出当前状态的紧凑摘要，供 prompt 注入——
  prompt 只是状态的**投影**，不是状态的来源。

八项「像人」目标 → API 映射：

    ① 语气不重样        tone_directives() / note_style()
    ② 不每次赞同        stance_toward(topic, user_stance)
    ③ 自己的判断        form_judgment() / judgments
    ④ 承诺追踪          register_commitment() / check_commitments()
    ⑤ 自知观点变化      opinion_change_note(topic)
    ⑥ 关系差异化信任    trust_of(umo) / note_outcome()
    ⑦ 主动发起行动      initiative()
    ⑧ 犯错并学习        note_outcome(ok=False, lesson=...) / lessons

personhood / life-narrative 模块通过 ``absorb``/``form_judgment``/
``register_commitment`` 等入口填维度，不需要改本文件。
"""

from __future__ import annotations

import json
import time

from . import couplings as C
from .state import PsycheState, clamp

# 语气选项按心情分区，配合 voice.styles 去重 → 目标①
_TONE_BANK = {
    "positive": ["轻快", "撒娇", "调侃", "温热", "活泼"],
    "neutral": ["平叙", "懒散", "正经", "简短", "观察"],
    "negative": ["低落", "安静", "带刺", "敷衍一点点", "emo"],
}


class PsycheEngine:
    def __init__(self, state: PsycheState | None = None, *,
                 clock=None, loader=None, saver=None, logger=None,
                 tick_interval: float = 300.0):
        self.state = state or PsycheState(now=float((clock or time.time)()))
        self.clock = clock or time.time
        self.loader = loader
        self.saver = saver
        self.logger = logger
        self.tick_interval = max(10.0, float(tick_interval or 300.0))
        self._last_tick = float(self.clock())
        if self.loader is not None:
            self._load()

    # --- 持久化 -------------------------------------------------------------

    def _load(self) -> None:
        try:
            raw = self.loader()
        except Exception as exc:
            self._log("debug", "[psyche] 读取失败: %s" % exc)
            return
        if not raw:
            return
        try:
            data = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
            self.state = PsycheState.from_dict(data)
            self._last_tick = float(self.state.tick_at or self.clock())
        except Exception as exc:
            self._log("debug", "[psyche] 状态解析失败: %s" % exc)

    def save(self, *, force: bool = False) -> bool:
        if self.saver is None:
            return False
        now = float(self.clock())
        if not force and now - self._last_tick < self.tick_interval:
            return False
        try:
            self.saver(json.dumps(self.state.to_dict(), ensure_ascii=False))
            self._last_tick = now
            return True
        except Exception as exc:
            self._log("warning", "[psyche] 落盘失败: %s" % exc)
            return False

    def _log(self, level: str, msg: str) -> None:
        if not self.logger:
            return
        try:
            getattr(self.logger, level, self.logger.debug)(msg)
        except Exception:
            pass

    # --- 演化驱动 -------------------------------------------------------------

    def tick(self, *, now: float | None = None) -> dict:
        """推进状态机（情绪衰减/动机积压/承诺逾期）并落盘。宿主周期调用。"""
        now = float(now if now is not None else self.clock())
        out = C.evolve(self.state, now=now)
        overdue = self._mark_overdue(now)
        out["overdue"] = overdue
        self.save(force=True)
        return out

    def _mark_overdue(self, now: float) -> list:
        out = []
        for c in self.state.commitments:
            if c.get("status") == "open" and c.get("due") is not None \
                    and float(c["due"]) <= now:
                c["status"] = "overdue"
                out.append(c)
        return out

    # --- 事件入口（闭环的进水管） ---------------------------------------------

    def absorb(self, kind, /, **payload) -> dict:
        """统一事件入口：先 evolve 到当前时刻，再按类型走闭环。"""
        now = float(payload.pop("now", None) or self.clock())
        C.evolve(self.state, now=now)
        kind = str(kind or "")
        if kind == "memory_recalled":
            return {"mood": C.memory_to_mood(self.state, payload, now=now)}
        if kind == "user_message":
            return self._on_user_message(now=now, **payload)
        if kind == "bot_message":
            return self._on_bot_message(now=now, **payload)
        if kind == "action_outcome":
            return {"outcome": C.outcome_to_experience(self.state, payload, now=now)}
        if kind == "commitment":
            if payload.get("kept") is not None:
                self.resolve_commitment(payload.get("id"), bool(payload["kept"]), now=now)
                return {"resolved": True}
            c = self.state.add_commitment(payload.get("text", ""),
                                          to=payload.get("to", ""),
                                          due=payload.get("due"), at=now)
            return {"commitment": c}
        self.state.add_episode(kind, payload.get("summary", ""), at=now)
        return {"episode": True}

    def _on_user_message(self, *, now: float, umo: str = "", text: str = "",
                         valence: float = 0.0) -> dict:
        """用户说话：轻微情绪涟漪 + 信任微增（持续互动本身就是经历）。"""
        if valence:
            C.memory_to_mood(self.state, {"valence": clamp(valence),
                                          "intensity": 0.35, "at": now,
                                          "tag": "user"}, now=now)
        if umo:
            row = self.state.trust.setdefault(umo, {"level": 0.5, "events": 0})
            row["level"] = clamp(float(row.get("level", 0.5))
                                 + C.COUPLING["trust_interaction"] * 0.5, 0.0, 1.0)
            row["events"] = int(row.get("events") or 0) + 1
            row["updated_at"] = now
        C.satisfy_drive(self.state, "connection", 0.10)
        self.state.add_episode("user_message", str(text or "")[:60], at=now,
                               valence=clamp(valence))
        self.save()
        return {"mood": dict(self.state.mood)}

    def _on_bot_message(self, *, now: float, umo: str = "", text: str = "",
                        style: str = "") -> dict:
        if style:
            self.state.note_style(style)
        C.satisfy_drive(self.state, "expression" if "expression" in self.state.drives
                        else "novelty", 0.08)
        self.save()
        return {"ok": True}

    # --- 判断（目标②③⑤） ------------------------------------------------------

    def form_judgment(self, topic: str, stance: float, *,
                      confidence: float = 0.5, basis: str = "",
                      note: str = "", now: float | None = None) -> dict:
        """形成一个自己的判断（与用户立场无关）。"""
        now = float(now if now is not None else self.clock())
        topic = str(topic or "")
        j = {"stance": clamp(stance),
             "confidence": clamp(confidence, 0.0, 1.0),
             "basis": str(basis or ""), "formed_at": now}
        self.state.judgments[topic] = j
        self.state.record_opinion(topic, j["stance"], at=now,
                                  note=str(note or basis))
        self.save()
        return j

    def stance_toward(self, topic: str, user_stance: float | None = None) -> dict:
        """对某话题的当前立场（含心情偏置与教训折损）。

        user_stance 给定时返回 agree 字段 → 目标②「不应每次都赞同」。
        """
        j = self.state.judgment(topic)
        eff = C.mood_to_judgment(self.state, j)
        conf = clamp(eff["confidence"] - C.lesson_effect(self.state, topic), 0.0, 1.0)
        out = {"stance": eff["stance"], "confidence": conf,
               "has_judgment": bool(j)}
        if user_stance is not None:
            us = clamp(float(user_stance))
            out["agree"] = abs(eff["stance"] - us) < 0.35 and conf >= 0.3
        return out

    def opinion_change_note(self, topic: str) -> dict | None:
        """目标⑤：她能否意识到自己在这个话题上前后观点变了。"""
        hist = [o for o in self.state.opinions if o.get("topic") == str(topic)]
        if len(hist) < 2:
            return None
        first, last = hist[0], hist[-1]
        d = float(last.get("stance", 0)) - float(first.get("stance", 0))
        if abs(d) < 0.15:
            return None
        return {"topic": topic, "from": first.get("stance"), "to": last.get("stance"),
                "delta": round(d, 3)}

    # --- 信任（目标⑥） ----------------------------------------------------------

    def trust_of(self, umo: str) -> dict:
        row = self.state.trust_of(umo)
        if not row:
            return {"level": 0.5, "events": 0, "default": True}
        return row

    def note_outcome(self, kind: str, ok: bool, *, umo: str = "", topic: str = "",
                     note: str = "", lesson: str = "",
                     now: float | None = None) -> dict:
        """行动结果回写（闭环回边：行动→经历→认知/人格）。目标⑥⑧。"""
        now = float(now if now is not None else self.clock())
        out = C.outcome_to_experience(
            self.state,
            {"kind": kind, "ok": ok, "umo": umo, "topic": topic,
             "note": note, "lesson": lesson},
            now=now)
        self.save()
        return out

    # --- 承诺（目标④） ----------------------------------------------------------

    def register_commitment(self, text: str, *, to: str = "", due: float | None = None,
                            now: float | None = None) -> dict:
        now = float(now if now is not None else self.clock())
        c = self.state.add_commitment(text, to=to, due=due, at=now)
        self.save()
        return c

    def check_commitments(self, *, now: float | None = None) -> list:
        now = float(now if now is not None else self.clock())
        self._mark_overdue(now)
        return [c for c in self.state.commitments
                if c.get("status") in ("open", "overdue")]

    def resolve_commitment(self, cid: str, kept: bool, *,
                           now: float | None = None) -> bool:
        now = float(now if now is not None else self.clock())
        for c in self.state.commitments:
            if c.get("id") == str(cid):
                c["status"] = "kept" if kept else "broken"
                c["resolved_at"] = now
                if c.get("to"):
                    C.outcome_to_experience(
                        self.state,
                        {"kind": "commitment", "ok": bool(kept), "umo": c["to"],
                         "note": c.get("text", "")},
                        now=now)
                self.save()
                return True
        return False

    # --- 主动性（目标⑦） ---------------------------------------------------------

    def initiative(self, *, umo: str = "") -> list:
        """不需要用户输入就能发起的行动提案（按 urgency 排序）。"""
        now = float(self.clock())
        return C.judgment_to_action(self.state, now=now, umo=umo)

    # --- 语气（目标①） -----------------------------------------------------------

    def tone_directives(self) -> list:
        """按当前心情给语气选项，并避开最近用过的 → 不每次同一语气。"""
        v = float(self.state.mood.get("valence", 0.0))
        zone = "positive" if v > 0.25 else ("negative" if v < -0.25 else "neutral")
        bank = _TONE_BANK[zone]
        recent = set(self.state.voice.get("styles") or [])
        fresh = [t for t in bank if t not in recent]
        return (fresh or bank)[:3]

    # --- prompt 投影（状态 → 文本，单向） ------------------------------------------

    def persona_fragment(self) -> dict:
        """当前内部状态的紧凑投影，供 context 注入（状态是源，prompt 是投影）。"""
        s = self.state
        top_drives = sorted(s.drives.items(), key=lambda kv: -kv[1])[:2]
        overdue = [c for c in s.commitments if c.get("status") == "overdue"]
        return {
            "mood": {"valence": round(s.mood["valence"], 3),
                     "arousal": round(s.mood["arousal"], 3),
                     "dominant": s.mood.get("dominant", "")},
            "drives": {k: round(v, 3) for k, v in top_drives},
            "judgment_count": len(s.judgments),
            "trust_sample": {k: round(float(v.get("level", 0.5)), 2)
                             for k, v in list(s.trust.items())[:5]},
            "open_commitments": len([c for c in s.commitments
                                     if c.get("status") in ("open", "overdue")]),
            "overdue_commitments": len(overdue),
            "lesson_count": len(s.lessons),
            "revision": s.revision,
        }


__all__ = ["PsycheEngine"]