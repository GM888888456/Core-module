# -*- coding: utf-8 -*-
"""深度反思管线（系统 09 / T32）2026-12-07。

    重放经历 → 提炼教训 → 调整目标 → 人格输入（提案）

纪律（蓝图⑦同源）：
- **单次事件永不直接改人格**：persona_inputs 一律是提案（带 evidence_count），
  确认/授权才落地（那是演化引擎的事，不在这里）；
- 反思产物喂给目标系统：失败目标 → REVIEW 来源的新目标（goal_adjustments）；
- 规则先行：没有模型钩子时做规则化提炼（失败计数/重复教训聚合），
  模型（REFLECT 档）只在深度反思模式按预算调用。

产物对齐 reflections 表：replayed_episodes / lessons / goal_adjustments /
persona_inputs / model_used。
"""

from __future__ import annotations

import time
import uuid
from typing import Any, Callable

#: 人格输入的最小证据数（单次事件永不直接改人格）。
MIN_PERSONA_EVIDENCE = 3


class ReflectionPipeline:
    """深度反思管线。

    - ``episode_provider()`` → list[dict]：近期经历（episodic 重放入口）；
    - ``goal_driver``：失败/到期目标从这里读（REVIEW 来源）；
    - ``model_reflect``：可选模型钩子（REFLECT 档，预算内由编排器消费）；
    - ``on_reflection``：产物落库回调（fail-open）。
    """

    def __init__(self, *, episode_provider=None, goal_driver=None,
                 model_reflect=None, on_reflection=None, clock=None,
                 min_interval: float = 86400.0):
        self._clock = clock or time.time
        self.episode_provider = episode_provider or (lambda: [])
        self.goal_driver = goal_driver
        self.model_reflect = model_reflect
        self.on_reflection = on_reflection
        self.min_interval = float(min_interval)
        self.last_run_at: float = 0.0

    def can_run(self, now: float | None = None) -> tuple[bool, str]:
        now = float(now if now is not None else self._clock())
        if now - self.last_run_at < self.min_interval:
            return False, "reflection_too_soon"
        return True, ""

    def run(self, *, episodes: list | None = None,
            force: bool = False) -> dict | None:
        """跑一次反思；低频闸未到且非 force → None。"""
        ok, reason = self.can_run()
        if not ok and not force:
            return None
        now = float(self._clock())

        # ① 重放经历
        if episodes is None:
            try:
                episodes = list(self.episode_provider() or [])
            except Exception:
                episodes = []
        replayed = [self._compact_episode(e) for e in episodes[:32]]

        # ② 提炼教训（规则：失败聚合 + 重复模式；模型钩子可覆盖/追加）
        lessons = self._rule_lessons(replayed)
        if self.model_reflect is not None:
            try:
                extra = self.model_reflect({"episodes": replayed,
                                            "lessons": lessons})
                if isinstance(extra, list):
                    lessons = (lessons + [x for x in extra if x])[:16]
            except Exception:
                pass  # fail-open：模型反思失败不阻断规则产物

        # ③ 目标调整（失败目标 → REVIEW 来源的复查目标）
        goal_adjustments = self._goal_adjustments()

        # ④ 人格输入（恒为提案：带证据计数，永不直接生效）
        persona_inputs = self._persona_inputs(replayed, lessons)

        reflection = {
            "reflection_id": "refl_%s" % uuid.uuid4().hex[:12],
            "replayed_episodes": replayed,
            "lessons": lessons,
            "goal_adjustments": goal_adjustments,
            "persona_inputs": persona_inputs,
            "model_used": self.model_reflect is not None,
            "created_at": now,
        }
        self.last_run_at = now
        if self.on_reflection is not None:
            try:
                self.on_reflection(dict(reflection))
            except Exception:
                pass  # fail-open
        return reflection

    # --- 规则提炼 ---------------------------------------------------------------

    def _compact_episode(self, episode: dict) -> dict:
        episode = dict(episode or {})
        return {
            "id": episode.get("id") or episode.get("episode_id") or "",
            "kind": episode.get("kind") or "",
            "ok": bool(episode.get("ok")),
            "at": episode.get("at") or episode.get("created_at") or 0,
            "note": str(episode.get("note") or episode.get("summary") or "")[:200],
        }

    def _rule_lessons(self, episodes: list) -> list:
        lessons: list = []
        failed = [e for e in episodes if e.get("ok") is False]
        succeeded = [e for e in episodes if e.get("ok") is True]
        if failed:
            kinds: dict = {}
            for e in failed:
                kinds[e.get("kind") or "?"] = kinds.get(e.get("kind") or "?", 0) + 1
            worst = max(kinds.items(), key=lambda kv: kv[1])
            lessons.append({
                "lesson": "失败集中在 %s（%d 次）：下次先检查可行性再行动"
                          % (worst[0], worst[1]),
                "evidence_count": len(failed),
                "origin": "failure_aggregation",
            })
        if succeeded and len(succeeded) >= MIN_PERSONA_EVIDENCE:
            lessons.append({
                "lesson": "连续 %d 次完成同类行动：该行为模式可以保持"
                          % len(succeeded),
                "evidence_count": len(succeeded),
                "origin": "success_streak",
            })
        return lessons

    def _goal_adjustments(self) -> list:
        """失败/被放弃的目标 → 复查建议（REVIEW 来源的输入）。"""
        driver = self.goal_driver
        if driver is None:
            return []
        adjustments = []
        try:
            goals = getattr(driver, "goals", {}) or {}
            for goal in list(goals.values()):
                status = getattr(goal, "status", "")
                if status in ("FAILED", "ABANDONED", "CANCELLED"):
                    adjustments.append({
                        "goal_id": getattr(goal, "id", ""),
                        "title": getattr(goal, "title", ""),
                        "adjustment": "review_and_re_form",
                        "reason": getattr(goal, "failure_reason", ""),
                        "suggested_source": "REVIEW",
                    })
        except Exception:
            return []
        return adjustments[:16]

    def _persona_inputs(self, episodes: list, lessons: list) -> list:
        """人格输入提案：evidence_count < MIN_PERSONA_EVIDENCE 的一律标记
        insufficient_evidence（演化引擎的门槛，这里只准备弹药）。"""
        inputs = []
        for lesson in lessons:
            count = int(lesson.get("evidence_count") or 0)
            inputs.append({
                "input": lesson.get("lesson"),
                "evidence_count": count,
                "sufficient": count >= MIN_PERSONA_EVIDENCE,
                "apply": "proposal_only",   # 单次/少数证据永不直接改人格
            })
        return inputs


__all__ = ["ReflectionPipeline", "MIN_PERSONA_EVIDENCE"]