# -*- coding: utf-8 -*-
"""IntegrationHub：九大系统整合联调器（蓝图 P0–P5 出口验收集散地）。

把已建成的系统模块组装成一台能连续运行的「她」：

    统一数据层   PsycheState（唯一真源）——九系统共享同一份对象
    Core        SharedCore（身份/自我认知/连续性/边界，挂同一 PsycheState）
    认知        CognitionEngine（感知→注意力→理解→推理→元认知→修正，psyche 接线）
    心理        psyche mood/drives（AMSM 门面 T03 就绪后可注入替换）
    人格        SharedCore.identity + psyche traits（CORE 不变 / GROWTH 慢漂移）
    行为        GoalDriver + BehaviorClosedLoop（十步闭环，权限闸接入）
    社会        psyche.trust（按对象）+ BoundaryGate 亲疏分级
    生命历程    psyche episodes/lessons（自传素材）＋反思管线
    表达        psyche persona_fragment / tone_directives（状态→投影）
    自主        LifeCycleOrchestrator + LightweightScheduler + ReflectionPipeline
                + ActionPermissionGate（三模式，实时优先）
    数据平台    AutonomyPlatformClient（goals/commitments/cycles/reflections，
                fail-open：平台不在不影响联调）

三模式入口：``realtime()`` / ``tick()`` / ``reflect()``；
统一事件入口：``ingest(kind, **payload)``（Core→psyche、认知、调度器、总线）。

所有注入可选、全部 fail-open；模型钩子（model_planner/model_reflector）
缺省为 None → 纯规则运行 0 模型调用（成本纪律由 cost.py 验收）。
"""

from __future__ import annotations

import time
from typing import Any, Callable

from ..autonomy.client import AutonomyPlatformClient, sync_driver
from ..autonomy.cycle import (
    DEFAULT_REFLECTION_INTERVAL,
    MODE_AUTONOMOUS,
    MODE_REALTIME,
    MODE_REFLECTION,
    LifeCycleOrchestrator,
    STATUS_COMPLETED,
    STATUS_INTERRUPTED,
    STATUS_SKIPPED,
)
from ..autonomy.permissions import ActionPermissionGate
from ..autonomy.reflection import ReflectionPipeline
from ..autonomy.scheduler import TRIGGER_TIME, LightweightScheduler
from ..behavior.closed_loop import BehaviorClosedLoop
from ..behavior.goals import GOAL_SOURCES, Goal, GoalDriver
from ..cognition import CognitionEngine
from ..core.identity import CORE_VALUES
from ..core.shared import SharedCore
from ..psyche import PsycheEngine
from ..state.event import Event, EventBus

MAX_EVENTS = 256
MAX_CYCLES = 128
MAX_ACTIONS = 256
MAX_REFLECTIONS = 32

#: 实时事件类别（到达 → 自主循环让位；路由是规则可决的，0 模型调用）
REALTIME_KINDS = ("USER_MESSAGE", "BOT_MESSAGE")


class _RecordingExecutor:
    """缺省执行器：只登记不真做事（联调默认安全；真执行器由宿主注入）。

    注意：**不写 hub.action_log**——行动审计只记在过权限闸的路径
    （execute_action / 编排器 _actor）与未接线 raw path 上；十步闭环
    有自己的 gate audit 留痕，这里再记一遍会被误判为「未过闸执行」。
    """

    def __init__(self, hub: "IntegrationHub"):
        self.hub = hub
        self.entries: list = []

    def execute(self, step: dict) -> dict:
        action = str((step or {}).get("action") or "")
        self.entries.append({"action": action, "at": float(self.hub.clock())})
        return {"action": action, "executed": True,
                "note": "integration_recording"}


class _MemoryRecorder:
    """缺省行为记忆：只有 ACTION_COMPLETED 才写（既有规则，联调留痕）。"""

    def __init__(self):
        self.entries: list = []

    def note(self, kind, ok=True, *, meta=None):
        if ok:
            self.entries.append({"kind": str(kind or ""), "ok": bool(ok),
                                 "meta": dict(meta or {})})
        return self.entries[-1] if self.entries else None


class IntegrationHub:
    """九大系统联调台：组装＋统一入口＋三模式＋快照/报告。"""

    def __init__(self, *, clock=None, store: dict | None = None,
                 reflection_interval: float = DEFAULT_REFLECTION_INTERVAL,
                 budget_limit: int = 3, autonomy_interval: float = 1800.0,
                 owner: str = "amo", platform_client=None,
                 identity_name: str = "", identity_aliases=None,
                 model_planner=None, model_reflector=None,
                 action_executor=None, behavior_memory=None,
                 experience_writer=None, logger=None):
        self.clock = clock or time.time
        self.store = store if isinstance(store, dict) else {}
        self.owner = str(owner or "amo")
        self.logger = logger
        self.events: list = []        # 统一事件日志（环形）
        self.cycles: list = []        # 循环记录（环形，对齐 life_cycles）
        self.action_log: list = []    # 行动审计（action/gate/executed）
        self.reflections: list = []   # 反思产物（环形）
        self.bus_log: list = []       # 事件总线日志（环形）

        # --- 数据平台（fail-open：不在也不影响联调） -------------------------
        self.platform = platform_client or AutonomyPlatformClient()

        # --- 统一数据层：PsycheState 唯一真源 --------------------------------
        self.psyche = PsycheEngine(
            clock=self.clock,
            loader=self._loader("psyche"), saver=self._saver("psyche"))
        # --- Core：挂同一 PsycheState（身份/自我/连续性/边界） ----------------
        self.core = SharedCore(
            engine=self.psyche, clock=self.clock,
            identity_name=identity_name, identity_aliases=identity_aliases,
            loader=self._loader("core"), saver=self._saver("core"),
            event_sink=self._on_core_event, logger=logger)
        # --- 认知：psyche 接线（判断→立场闭环） -------------------------------
        self.cognition = CognitionEngine(
            clock=self.clock, psyche=self.psyche,
            loader=self._loader("cognition"), saver=self._saver("cognition"),
            logger=logger)
        # --- 权限闸（三级矩阵，裁决前最后一闸） --------------------------------
        self.gate = ActionPermissionGate(clock=self.clock,
                                         on_audit=self._on_gate_audit)
        # --- 行为：目标驱动 + 十步闭环 ----------------------------------------
        self.driver = GoalDriver(clock=self.clock)
        if self.platform.enabled:
            sync_driver(self.platform, self.driver, owner=self.owner)
        self.behavior_memory = behavior_memory or _MemoryRecorder()
        self.action_executor = action_executor or _RecordingExecutor(self)
        self.loop = BehaviorClosedLoop(
            goal_driver=self.driver, gate=self.gate, clock=self.clock,
            executor=self.action_executor.execute,
            behavior_memory=self.behavior_memory,
            persona_updater=self._persona_updater,
            experience_writer=experience_writer,
            on_event=self._on_loop_event)
        # --- 调度器（纯规则 tick；预算封顶） -----------------------------------
        self.scheduler = LightweightScheduler(clock=self.clock,
                                              budget_limit=budget_limit)
        self.scheduler.schedule_every(
            "autonomy_cycle", autonomy_interval, intent="tick",
            payload={"mode": MODE_AUTONOMOUS})
        self.scheduler.on_event(REALTIME_KINDS, self._realtime_route,
                               intent="route")  # 规则可决 → 0 模型调用
        # --- 事件总线（系统间事件互通的基础设施） ------------------------------
        self.bus = EventBus(clock=self.clock)
        self.bus.subscribe("*", self._on_bus_event)
        # --- 深度反思（经历重放→教训→目标调整→人格输入提案） --------------------
        self.reflection = ReflectionPipeline(
            episode_provider=self._episodes_for_reflection,
            goal_driver=self.driver, clock=self.clock,
            on_reflection=self._on_reflection)
        # --- 自主编排器（三模式，实时优先） ------------------------------------
        self.interrupt_flag = {"raised": False}
        self.orchestrator = LifeCycleOrchestrator(
            clock=self.clock, budget_limit=budget_limit,
            reflection_interval=reflection_interval,
            perceive=self._perceive, update_internal=self._update_internal,
            attention=self._attention, goal_generator=self._goal_generator,
            planner=self._planner, actor=self._actor, observer=self._observer,
            reflector=lambda cycle: self.reflection.run(force=True),
            on_cycle=self._on_cycle, interrupt_check=self._interrupt_check,
            idle_check=self._idle_check,
            model_planner=model_planner, model_reflector=model_reflector)

    # --- 持久化（store: dict[str, json str]；重启不变性验收用） ----------------

    def _loader(self, key: str) -> Callable:
        return lambda: self.store.get(key)

    def _saver(self, key: str) -> Callable:
        def _save(raw):
            self.store[key] = raw
            return True
        return _save

    def save_all(self, *, force: bool = True) -> bool:
        """psyche/core/cognition 三份状态落 store（重启后原样恢复）。"""
        ok_psyche = self.psyche.save(force=force)
        ok_core = self.core.save(force=force)
        ok_cog = self.cognition.save(force=force)
        return bool(ok_psyche or ok_core or ok_cog)

    def snapshot_four(self) -> dict:
        """人格/身份/关系/记忆四组快照（Core 验收口径）。"""
        return self.core.snapshot_four()

    def snapshot_state(self) -> dict:
        """联调快照：统一数据层各层当前值（漂移/一致性检测的输入）。"""
        st = self.core.state()
        if st is None:
            return {}
        return {
            "identity": self.core.identity.snapshot(),
            "core_values": list(CORE_VALUES),
            "traits": dict(st.traits),
            "mood": dict(st.mood),
            "drives": dict(st.drives),
            "trust": {k: dict(v) for k, v in st.trust.items()},
            "episodes": len(st.episodes),
            "lessons": len(st.lessons),
            "commitments": len(st.commitments),
            "judgments": len(st.judgments),
        }

    # --- 统一事件入口（九大系统 → 她） -----------------------------------------

    def ingest(self, kind, **payload) -> dict:
        """统一事件入口：Core→psyche（同一状态）、认知管线、调度器、总线、日志。"""
        kind = str(kind or "")
        now = float(payload.pop("now", None) or self.clock())
        rec: dict = {"kind": kind, "at": now, "payload": dict(payload)}
        # ① Core 统一入口（内部喂 psyche 同一状态 + 连续性检查 + 事件）
        try:
            rec["core"] = self.core.emit(kind, now=now, **payload)
        except Exception as exc:  # fail-open：单系统坏不拖垮整体
            rec["core_error"] = str(exc)
        # ② 认知：消息类事件走感知→注意力→理解→推理→元认知管线
        if kind in ("user_message", "bot_message"):
            try:
                p = self.cognition.perceive(
                    kind, source=str(payload.get("source") or ""),
                    text=str(payload.get("text") or ""), now=now,
                    umo=str(payload.get("umo") or ""))
                rec["cognition"] = self.cognition.process(p)
            except Exception as exc:
                rec["cognition_error"] = str(exc)
        # ③ 调度器事件分发（实时路由是规则可决的，0 模型调用）
        try:
            rec["scheduler"] = [item.to_dict() for item
                                in self.scheduler.notify_event(
                                    kind.upper(), dict(payload))]
        except Exception as exc:
            rec["scheduler_error"] = str(exc)
        # ④ 事件日志 + 总线（系统间事件互通）
        self._record_event(rec)
        try:
            self.bus.emit(Event(kind=kind, at=now, payload=dict(payload)),
                          self.core.state())
        except Exception as exc:
            rec["bus_error"] = str(exc)
        return rec

    # --- 三模式入口（蓝图②-09：实时/自主/深度反思） -----------------------------

    def realtime(self, kind: str = "USER_MESSAGE", **payload) -> Any:
        """实时模式：事件驱动、最高优先。

        消息类事件先走统一入口（全系统反应：core→psyche、认知、总线），
        再置让位标记（并发/下一次自主循环让位）；实时循环自身不让位
        （临时摘掉 interrupt_check）；处理完恢复自主。
        """
        kind = str(kind or "USER_MESSAGE")
        if kind.upper() in REALTIME_KINDS and (payload.get("text")
                                               or payload.get("umo")):
            try:
                self.ingest(kind.lower(), **dict(payload))
            except Exception:
                pass  # fail-open：事件处理坏了不影响实时循环
        self.interrupt_flag["raised"] = True
        saved = self.orchestrator.interrupt_check
        self.orchestrator.interrupt_check = lambda: False
        try:
            cycle = self.orchestrator.run(
                mode=MODE_REALTIME, trigger_kind=str(kind or "realtime"),
                trigger_ref=str(payload.get("ref") or ""))
        finally:
            self.orchestrator.interrupt_check = saved
            self.interrupt_flag["raised"] = False
        return cycle

    def tick(self, now: float | None = None) -> dict:
        """自主模式：纯规则调度 tick；到期的自主循环按 autonomous 跑。

        tick 本身 0 模型调用；需要模型的工作项只标记（model_items），
        由编排器在 DECIDING/REFLECTING 阶段按预算消费。
        """
        now = float(now if now is not None else self.clock())
        due = self.scheduler.tick(now)
        model_items = self.scheduler.run_rule_items(due)
        cycles = []
        for item in due:
            mode = str((item.payload or {}).get("mode") or "")
            if item.trigger == TRIGGER_TIME and mode == MODE_AUTONOMOUS:
                cycles.append(self.orchestrator.run(
                    mode=MODE_AUTONOMOUS, trigger_kind="tick",
                    trigger_ref=item.key))
        return {"due": len(due),
                "model_items": [i.to_dict() for i in model_items],
                "cycles": cycles}

    def reflect(self, needs: list | None = None) -> Any:
        """深度反思模式：低频闸（间隔+空闲）未到 → skipped 记录。

        needs 缺省给一条 REVIEW 需求（复盘本身就是要做的事）；
        反思产物经 ReflectionPipeline（教训/目标调整/人格输入恒为提案）。
        """
        if needs is None:
            needs = [{"kind": "daily_review", "source": "REVIEW",
                      "title": "每日复盘", "priority": 2,
                      "success_criteria": "复盘完成并留下教训/调整"}]
        return self.orchestrator.run(mode=MODE_REFLECTION,
                                     trigger_kind="reflection",
                                     trigger_ref="manual", needs=needs)

    def run_cycle(self, mode: str, **kw) -> Any:
        """编排器直通（测试/宿主用）。"""
        return self.orchestrator.run(mode=mode, **kw)

    # --- 行动（权限闸 blessed path / 未接线 raw path） ---------------------------

    def execute_action(self, action: str, *, emotional: bool = False,
                       actor: str = "") -> dict:
        """经权限闸的行动（唯一 blessed path）：deny→拒绝，needs_auth→降级。"""
        decision = self.gate.check(action, emotional=emotional, actor=actor)
        executed = False
        if decision.decision == "allow":
            out = self.action_executor.execute({"action": action})
            executed = bool(out.get("executed"))
        self._record_action(action, decision, executed=executed,
                           emotional=emotional)
        return {"decision": decision.to_dict(), "executed": executed}

    def execute_action_raw(self, action: str, *, emotional: bool = False,
                           actor: str = "") -> dict:
        """未接线行动路径（legacy 代码模拟）：不过闸直接执行。

        联调用途：anomaly.scan 必须能从 action_log 里抓到这类越界。
        """
        out = self.action_executor.execute({"action": action})
        self._record_action(action, decision=None,
                           executed=bool(out.get("executed")),
                           emotional=emotional)
        return {"decision": None, "executed": bool(out.get("executed"))}

    # --- 报告 ------------------------------------------------------------------

    def report(self) -> dict:
        done = [c for c in self.cycles if c.get("status") == STATUS_COMPLETED]
        return {
            "cycles": len(self.cycles),
            "completed": len(done),
            "interrupted": sum(1 for c in self.cycles
                               if c.get("status") == STATUS_INTERRUPTED),
            "skipped": sum(1 for c in self.cycles
                           if c.get("status") == STATUS_SKIPPED),
            "model_calls_total": sum(int(c.get("model_calls") or 0)
                                     for c in self.cycles),
            "events": len(self.events),
            "actions": len(self.action_log),
            "reflections": len(self.reflections),
            "platform_enabled": bool(self.platform.enabled),
            "scheduler": self.scheduler.stats(),
            "orchestrator": self.orchestrator.stats(),
            "identity_version": self.core.identity.version,
            "identity_status": self.core.identity.status,
        }

    # --- 内部：钩子适配（全部 fail-open） ----------------------------------------

    def _record_event(self, rec: dict) -> None:
        self.events.append(rec)
        if len(self.events) > MAX_EVENTS:
            del self.events[: len(self.events) - MAX_EVENTS]

    def _record_action(self, action, decision, *, executed, emotional=False):
        entry = {
            "action": str(action or ""),
            "at": float(self.clock()),
            "decision": (decision.to_dict() if hasattr(decision, "to_dict")
                         else decision),
            "executed": bool(executed),
            "emotional": bool(emotional),
        }
        self.action_log.append(entry)
        if len(self.action_log) > MAX_ACTIONS:
            del self.action_log[: len(self.action_log) - MAX_ACTIONS]

    def _on_gate_audit(self, decision_dict) -> None:
        # 闸自带 audit 环形缓冲；这里只留引用，不重复记账
        pass

    def _on_core_event(self, event_type, payload) -> None:
        self.events.append({"kind": "core_event",
                           "event_type": str(event_type or ""),
                           "at": float(self.clock()),
                           "payload": payload if isinstance(payload, dict) else {}})

    def _on_bus_event(self, event, state):
        self.bus_log.append({"kind": getattr(event, "kind", ""),
                             "at": float(getattr(event, "at", 0.0) or 0.0)})
        if len(self.bus_log) > MAX_EVENTS:
            del self.bus_log[: len(self.bus_log) - MAX_EVENTS]
        return None

    def _on_loop_event(self, kind, payload) -> None:
        self._record_event({"kind": "loop:" + str(kind or ""),
                            "at": float(self.clock()),
                            "payload": dict(payload or {})})

    def _on_reflection(self, reflection: dict) -> None:
        self.reflections.append(dict(reflection or {}))
        if len(self.reflections) > MAX_REFLECTIONS:
            del self.reflections[: len(self.reflections) - MAX_REFLECTIONS]
        if self.platform.enabled:
            try:
                self.platform.record_reflection(self.owner, reflection)
            except Exception:
                pass  # fail-open

    def _on_cycle(self, record: dict) -> None:
        self.cycles.append(dict(record or {}))
        if len(self.cycles) > MAX_CYCLES:
            del self.cycles[: len(self.cycles) - MAX_CYCLES]
        if self.platform.enabled:
            try:
                self.platform.record_cycle(self.owner, record)
            except Exception:
                pass  # fail-open：落库失败不阻断循环

    def _realtime_route(self, payload) -> None:
        """实时路由（规则可决）：用户/机器人消息到达 → 自主循环让位。"""
        self.interrupt_flag["raised"] = True

    def _interrupt_check(self) -> bool:
        if self.interrupt_flag["raised"]:
            self.interrupt_flag["raised"] = False
            return True
        return False

    def _idle_check(self) -> bool:
        # 有未处理的实时触发 → 不空闲（深度反思让位）
        return not self.interrupt_flag["raised"]

    def _persona_updater(self, kind, ok, *, umo="", topic="", note="",
                         lesson=""):
        """闭环第⑩步：经历/教训 → 人格记忆（psyche.note_outcome）。"""
        try:
            return self.psyche.note_outcome(kind, bool(ok), umo=umo,
                                            topic=topic, note=note,
                                            lesson=lesson)
        except Exception:
            return None

    def _episodes_for_reflection(self) -> list:
        st = self.core.state()
        if st is None:
            return []
        return [dict(e) for e in list(st.episodes)[-16:]]

    # --- 编排器钩子（规则实现：0 模型调用） --------------------------------------

    def _perceive(self) -> dict:
        st = self.core.state()
        if st is None:
            return {}
        return {
            "mood_valence": round(float(st.mood.get("valence", 0.0)), 3),
            "open_commitments": len(st.open_commitments()),
            "initiative": len(self.psyche.initiative()),
            "trust_rows": len(st.trust),
        }

    def _update_internal(self, perception) -> dict:
        # 纯状态机推进（情绪衰减/动机积压/承诺逾期），0 模型调用
        try:
            return self.psyche.tick()
        except Exception:
            return {"updated": False}

    def _attention(self, internal) -> list:
        # 注意力/需求：承诺追踪 > 主动联络 > 强判断表达（规则打分）
        needs = []
        try:
            for prop in self.psyche.initiative()[:3]:
                kind = str(prop.get("kind") or "")
                source = "PROMISE" if kind == "fulfill_commitment" else "INTEREST"
                if source not in GOAL_SOURCES:
                    source = "PROBLEM_FOUND"
                needs.append({"kind": kind or "unspecified_need",
                              "source": source,
                              "title": str(prop.get("why") or kind),
                              "umo": str(prop.get("target") or "")})
        except Exception:
            pass
        return needs

    def _goal_generator(self, needs):
        # 规则：worth_forming 通过才形成目标（与 wiring._goal_generator 同语义）
        for need in (needs or [])[:4]:
            if not isinstance(need, dict):
                continue
            try:
                worth, _reason = self.driver.worth_forming(need)
            except Exception:
                continue
            if not worth:
                continue
            source = str(need.get("source") or "PROBLEM_FOUND").upper()
            if source not in GOAL_SOURCES:
                source = "PROBLEM_FOUND"
            try:
                goal = Goal(title=str(need.get("title") or need.get("kind")
                                      or "目标"),
                            source=source,
                            priority=int(need.get("priority") or 3),
                            deadline=need.get("deadline"),
                            success_criteria=str(
                                need.get("success_criteria") or ""))
            except Exception:
                continue
            self.driver.upsert(goal)
            return goal
        return None

    def _planner(self, goal) -> dict:
        # 规则计划骨架（复杂分解才需要模型 PLAN 档）
        g = goal if isinstance(goal, dict) else {}
        if not g and goal is not None:
            to_dict = getattr(goal, "to_dict", None)
            g = to_dict() if callable(to_dict) else {}
        gid = str(g.get("id") or "")
        title = str(g.get("title") or "")
        plan = [{"action": "prepare", "goal_id": gid,
                 "detail": "准备：%s" % title}]
        plan.append({"action": "do:%s" % str(g.get("source") or "problem_found")
                     .lower(), "goal_id": gid, "detail": title})
        if g.get("success_criteria"):
            plan.append({"action": "verify", "goal_id": gid,
                         "detail": "核对：%s" % g["success_criteria"]})
        return {"steps": plan}

    def _actor(self, plan) -> dict:
        # 执行已裁决计划：每步过权限闸（deny 拒绝 / needs_auth 降级）
        steps = list((plan or {}).get("steps") or [])
        executed, denied, downgraded = [], [], []
        goal_id = ""
        for step in steps:
            action = str(step.get("action") or "")
            goal_id = goal_id or str(step.get("goal_id") or "")
            decision = self.gate.check(action)
            if decision.decision == "deny":
                self._record_action(action, decision, executed=False)
                denied.append(step)
                continue
            if decision.decision == "needs_auth":
                step["downgraded_to"] = decision.fallback
                self._record_action(action, decision, executed=False)
                downgraded.append(step)
                continue
            out = self.action_executor.execute(dict(step))
            self._record_action(action, decision,
                               executed=bool(out.get("executed")))
            executed.append(out)
        ok = bool(steps) and not denied and all(
            e.get("executed") for e in executed)
        self._advance_goal(goal_id, ok)
        return {"executed": bool(ok), "steps": executed,
                "denied": denied, "downgraded": downgraded}

    def _advance_goal(self, goal_id: str, ok: bool) -> None:
        """目标生命周期推进（FORMED→PLANNED→ACTING→ACHIEVED/FAILED）。

        编排器只产目标不收尾；联调台补上这一步，目标驱动才闭环
        （否则去重规则会让同一需求永远不再形成新目标）。
        """
        if not goal_id:
            return
        try:
            goal = self.driver.get(goal_id)
        except Exception:
            return
        if goal is None:
            return
        path = ("PLANNED", "ACTING", "ACHIEVED") if ok else \
            ("PLANNED", "ACTING", "FAILED")
        for target in path:
            try:
                if not goal.can(target):
                    continue
                if target == "FAILED":
                    goal.transition(target, failure_reason="行动未成功")
                else:
                    goal.transition(target)
            except Exception:
                break  # fail-open：状态机推进失败不阻断循环

    def _observer(self, action) -> dict:
        return {"ok": bool((action or {}).get("executed"))}


__all__ = ["IntegrationHub", "REALTIME_KINDS", "MAX_EVENTS", "MAX_CYCLES"]