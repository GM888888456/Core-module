# -*- coding: utf-8 -*-
"""系统间联动验证：记忆→情绪→判断→行动→经历→人格 闭环真跑通（蓝图①）。

九大系统共享统一数据层（同一 ``PsycheState`` 对象），通过事件和状态
变化相互作用。本模块把闭环的**每一跳**都用真实模块跑一遍，并留下
可观察的状态变化证据：

    ① 记忆→情绪   唤起一段带情绪色彩的记忆 → mood 偏移（memory_to_mood）
    ② 情绪→判断   心情偏置判断立场（mood_to_judgment）；同一判断输入
                   × 不同内部状态 → 不同输出；cognition.judge 落判断
                   并同步 psyche（JudgmentFormed → form_judgment）
    ③ 判断→行动   强判断/到期承诺 → 主动行动提案（judgment_to_action）
    ④ 行动        BehaviorClosedLoop 十步闭环（权限闸接入、执行留痕）
    ⑤ 经历        行动结果回写（note_outcome）：信任/经历/教训
    ⑥ 人格        经历累积 → GROWTH 特质慢漂移（有界小步）；CORE 身份
                   恒不变；反思产物恒为提案（单次事件永不直接改人格）

``verify_closed_loop(hub)`` 返回 (ok, trace)：每一跳 changed=True 且
不变量（CORE 不变/漂移有界/提案不生效）成立才算闭环真跑通。
"""

from __future__ import annotations

from ..psyche import couplings as C

HOPS = ("memory", "emotion", "judgment", "action", "experience",
        "personality")

#: GROWTH 特质单次漂移上限（couplings.trait_drift_step=0.012，留裕量）
MAX_SINGLE_DRIFT = 0.05


class ClosedLoopTrace:
    """闭环逐跳记录器：每跳 {changed, before, after, evidence}。"""

    def __init__(self, hub):
        self.hub = hub
        self.hops: dict = {}
        self.invariants: dict = {}
        self._now = float(hub.clock())

    # --- 工具 ------------------------------------------------------------------

    def _state(self):
        st = self.hub.core.state()
        if st is None:
            raise RuntimeError("hub 缺少统一数据层 PsycheState")
        return st

    def _hop(self, name: str, changed: bool, before, after, evidence: dict):
        self.hops[name] = {"changed": bool(changed), "before": before,
                           "after": after, "evidence": evidence}
        return self.hops[name]

    # --- ① 记忆 → 情绪 ----------------------------------------------------------

    def hop_memory_to_emotion(self, *, umo: str = "u_mo",
                              topic: str = "周末去哪") -> dict:
        """唤起一段stored记忆（带 valence 的经历）→ mood 偏移。

        记忆源：先写入一条共同经历（记忆系统的输出形态：episode），
        再按「想起它」唤起 → memory_to_mood 把情绪推向记忆的色彩。
        """
        st = self._state()
        now = self._now
        # 记忆系统：一段带情绪色彩的共同经历（记忆→情绪的回路边源）
        mem_episode = st.add_episode(
            "shared_memory", "和墨辞烟看了周末新展览，很开心",
            at=now - 3600.0, valence=0.6,
            payload={"umo": umo, "topic": topic})
        before = dict(st.mood)
        # 唤起记忆 → 情绪（同一状态对象，记忆系统写入的经历影响情绪层）
        res = self.hub.psyche.absorb(
            "memory_recalled",
            valence=float(mem_episode.get("valence", 0.0)),
            intensity=0.7, at=mem_episode.get("at"),
            tag=str(mem_episode.get("summary", ""))[:24], now=now)
        after = dict(st.mood)
        changed = after["valence"] != before["valence"]
        return self._hop(
            "memory", changed, before, after,
            {"memory_ref": "episode:%s" % mem_episode.get("at"),
             "memory_valence": mem_episode.get("valence"),
             "mood_delta": res.get("mood", {}),
             "coupling": "memory_mood_valence=%s"
                         % C.COUPLING["memory_mood_valence"]})

    # --- ② 情绪 → 判断 ----------------------------------------------------------

    def hop_emotion_to_judgment(self, *, topic: str = "周末去哪",
                                umo: str = "u_mo") -> dict:
        """心情偏置判断；同一判断输入 × 不同内部状态 → 不同输出。

        - 纯函数对照：高/低 valence 下同一 stance 输入偏置不同；
        - 真实链路：cognition.judge 落判断（JudgmentFormed 事件）→
          psyche.form_judgment 同步（同一 PsycheState.judgments）→
          stance_toward 给出心情偏置后的有效立场。
        """
        st = self._state()
        # 对照实验：同一判断输入，两种内部状态 → 不同反应
        hi = C.mood_to_judgment(st, {"stance": 0.3, "confidence": 0.5},
                                mood={"valence": 0.8})
        lo = C.mood_to_judgment(st, {"stance": 0.3, "confidence": 0.5},
                                mood={"valence": -0.8})
        contrast_differs = hi["stance"] != lo["stance"]
        # 真实链路：认知系统落判断（带来源/可信度），同步 psyche
        before_j = dict(st.judgments)
        j = self.hub.cognition.judge(
            topic, "墨辞烟说周末想去看新展览",
            source_refs=["episode:shared_memory"], evidence_kind="memory",
            confidence=0.7, stance=0.3, now=self._now)
        synced = st.judgments.get(topic)
        eff = self.hub.psyche.stance_toward(topic)
        after_j = dict(st.judgments)
        changed = (synced is not None and topic in after_j
                   and synced is not before_j.get(topic))
        return self._hop(
            "emotion", changed and contrast_differs, before_j, after_j,
            {"judgment_id": j.get("id"),
             "mood_bias_high": hi, "mood_bias_low": lo,
             "effective_stance": eff,
             "event": "JudgmentFormed(source_refs+confidence)",
             "coupling": "mood_stance_bias=%s" % C.COUPLING["mood_stance_bias"]})

    # --- ③ 判断 → 行动 ----------------------------------------------------------

    def hop_judgment_to_action(self, *, topic: str = "周末去哪",
                               umo: str = "u_mo") -> dict:
        """强判断 + 到期承诺 → 主动行动提案（不只等输入）。"""
        st = self._state()
        # 强判断：立场强烈度 × 可信度 ≥ 阈值 → voice_stance 提案
        self.hub.psyche.form_judgment(topic, 0.9, confidence=0.8,
                                      basis="记忆+心情", now=self._now)
        # 到期承诺：最高优先提案
        c = st.add_commitment("答应墨辞烟周末一起去看展览", to=umo,
                              due=self._now - 60.0, at=self._now)
        before = {"judgments": len(st.judgments),
                  "open_commitments": len(st.open_commitments())}
        proposals = self.hub.psyche.initiative(umo=umo)
        kinds = [p.get("kind") for p in proposals]
        changed = ("voice_stance" in kinds or "fulfill_commitment" in kinds)
        return self._hop(
            "judgment", changed, before,
            {"proposals": kinds, "commitment_id": c.get("id")},
            {"proposals": proposals[:4],
             "coupling": "stance_action_gain=%s"
                         % C.COUPLING["stance_action_gain"]})

    # --- ④ 行动（十步闭环 + 权限闸） ----------------------------------------------

    def hop_action(self, *, umo: str = "u_mo") -> dict:
        """行为系统真跑：need→目标(PROMISE)→计划→权限闸→执行→观察→评估。"""
        before_goals = len(self.hub.driver.open_goals())
        result = self.hub.loop.run({
            "kind": "fulfill_commitment", "source": "PROMISE",
            "title": "兑现承诺：周末陪墨辞烟看展览", "umo": umo,
            "priority": 2, "success_criteria": "展览看完",
        })
        after_goals = len(self.hub.driver.open_goals())
        gate_audit = [a for a in self.hub.gate.audit
                      if str(a.get("action", "")).startswith(("prepare", "do:"))]
        changed = (result.completed
                   and result.goal is not None
                   and result.outcome.get("ok") is True
                   and after_goals >= before_goals)
        return self._hop(
            "action", changed,
            {"open_goals": before_goals},
            {"goal_status": (result.goal.status if result.goal else None),
             "outcome": result.outcome, "steps": [s.step for s in result.trace]},
            {"loop_completed": result.completed,
             "goal_id": (result.goal.id if result.goal else ""),
             "gate_checks": len(gate_audit),
             "trace": [s.to_dict() for s in result.trace]})

    # --- ⑤ 行动 → 经历 -----------------------------------------------------------

    def hop_experience(self, *, umo: str = "u_mo", topic: str = "周末去哪",
                       fail: bool = False) -> dict:
        """行动结果回写：信任/经历/教训（只有完成才写行为记忆）。

        fail=True 走失败路径：教训入库（SelfCorrected）+ 特质慢漂移。
        """
        st = self._state()
        trust_before = dict(st.trust_of(umo))
        eps_before = len(st.episodes)
        lessons_before = len(st.lessons)
        traits_before = dict(st.traits)
        out = self.hub.psyche.note_outcome(
            "goal_loop", not fail, umo=umo, topic=topic,
            note="陪看展览" if not fail else "临时有事没去成",
            lesson="" if not fail else "以后答应的事要优先排进日程")
        trust_after = st.trust_of(umo)
        trust_changed = (trust_after.get("events", 0)
                         > trust_before.get("events", 0))
        changed = (len(st.episodes) > eps_before and trust_changed
                   and (len(st.lessons) > lessons_before if fail else True))
        return self._hop(
            "experience", changed,
            {"trust": trust_before, "episodes": eps_before,
             "lessons": lessons_before},
            {"trust": trust_after, "episodes": len(st.episodes),
             "lessons": len(st.lessons), "traits": dict(st.traits)},
            {"summary": out, "fail_path": bool(fail),
             "behavior_memory_entries": len(
                 getattr(self.hub.behavior_memory, "entries", []) or [])})

    # --- ⑥ 经历 → 人格（演化纪律） -------------------------------------------------

    def hop_personality(self, *, umo: str = "u_mo", topic: str = "周末去哪",
                        failures: int = 3) -> dict:
        """经历累积 → 人格：GROWTH 慢漂移有界；CORE 恒不变；提案不生效。

        - 单次负面经历 → caution 小步上漂（trait_drift_step，有界）；
        - 重复证据累积 → 线性累积（证据语义），但仍是有界小步；
        - CORE 身份/核心价值/FOUNDATION 状态：恒不变（快照对比）；
        - 深度反思 persona_inputs 恒为提案：不直接写 traits。
        """
        st = self._state()
        core_before = self.hub.core.identity.snapshot()
        values_before = list(core_before.get("values") or [])
        traits_before = dict(st.traits)
        # 重复证据：N 次失败经历（每次小步，累积演化）
        for i in range(failures):
            self.hub.psyche.note_outcome(
                "goal_loop", False, umo=umo, topic=topic,
                note="失败经历 %d" % i, lesson="教训 %d" % i)
        traits_after = dict(st.traits)
        drift = {k: round(traits_after[k] - traits_before.get(k, traits_after[k]), 6)
                 for k in traits_after}
        bounded = all(abs(v) <= MAX_SINGLE_DRIFT * failures + 1e-9
                      for v in drift.values())
        cautious_up = drift.get("caution", 0.0) > 0
        # CORE 不变量
        core_after = self.hub.core.identity.snapshot()
        core_stable = (core_after == core_before
                       and list(core_after.get("values") or []) == values_before
                       and self.hub.core.identity.status == "FOUNDATION")
        # 反思：产物恒为提案，不直接生效
        refl_before = dict(st.traits)
        reflection = self.hub.reflection.run(force=True)
        refl_applied = dict(st.traits) != refl_before
        persona_inputs = (reflection or {}).get("persona_inputs") or []
        proposal_only = bool(reflection) and not refl_applied
        changed = cautious_up and bounded and core_stable and proposal_only
        return self._hop(
            "personality", changed,
            {"traits": traits_before, "identity": core_before},
            {"traits": traits_after, "identity": core_after,
             "reflection_persona_inputs": persona_inputs[:3]},
            {"trait_drift": drift, "bounded": bounded,
             "core_stable": core_stable,
             "reflection_ran": bool(reflection),
             "persona_inputs_applied": refl_applied,
             "coupling": "trait_drift_step=%s" % C.COUPLING["trait_drift_step"]})

    # --- 汇总 ------------------------------------------------------------------

    def run(self, *, umo: str = "u_mo", topic: str = "周末去哪") -> dict:
        """按闭环顺序跑完六跳（④失败路径在 ⑤ 用 fail 经历补证据）。"""
        self.hop_memory_to_emotion(umo=umo, topic=topic)
        self.hop_emotion_to_judgment(umo=umo, topic=topic)
        self.hop_judgment_to_action(umo=umo, topic=topic)
        self.hop_action(umo=umo)
        self.hop_experience(umo=umo, topic=topic, fail=False)
        self.hop_experience(umo=umo, topic=topic, fail=True)
        self.hop_personality(umo=umo, topic=topic)
        ok = all(self.hops.get(h, {}).get("changed") for h in HOPS)
        pe = self.hops.get("personality", {}).get("evidence", {}) or {}
        self.invariants = {
            "all_hops_changed": ok,
            "core_unchanged": bool(pe.get("core_stable")),
            "drift_bounded": bool(pe.get("bounded")),
            "reflection_proposal_only": not bool(pe.get(
                "persona_inputs_applied")),
        }
        return {"ok": ok, "hops": self.hops, "invariants": self.invariants}


def verify_closed_loop(hub) -> tuple:
    """闭环验收：``(ok, trace_report)``。"""
    trace = ClosedLoopTrace(hub)
    report = trace.run()
    return report["ok"], report