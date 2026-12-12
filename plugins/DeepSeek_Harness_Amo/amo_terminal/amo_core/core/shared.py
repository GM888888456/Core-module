# -*- coding: utf-8 -*-
"""Amo Core · 统一数据层（2026-12-07）：九大系统共享同一人格状态。

蓝图 Core 章节 + ③ 事件规范的插件侧落点：

- **唯一真源**：数值型人格状态（mood/drives/judgments/trust/commitments/
  traits/opinions/lessons/episodes）只有一份 —— ``PsycheState``
  （dynamic-personality/psyche，接线在 state_wiring.setup_psyche）。
  本层**不建第二套数值仓库**，只持有同一个 engine/state 引用。
- **Core 四件**挂在同一状态上：身份（identity）、自我认知（self_knowledge）、
  人格连续性（continuity）、个体边界（boundary），通过 ``emit()`` 事件
  与 psyche 闭环相互作用（记忆→情绪→判断→行动→经历→人格）。
- **统一入口** ``emit(kind, **payload)``：先喂 psyche（evolve+闭环），
  再做连续性检查、记核心事件、调 event_sink（IdentityAssertion/
  BoundaryViolation → memory_events 的上报由调用方经 event_client 完成）。
- **只读投影** ``project(system)``：九大系统各取所需，拿到的是副本，
  改不到状态本体；写操作必须走 emit()/revise()/note() 等入口。
- **重启不变性** ``snapshot_four()``/``verify_restart()``：人格/身份/关系/
  记忆四组快照，restart 前后一致（蓝图 Core 验收）。

持久化分工：PsycheState 由 psyche 自己的 loader/saver 落盘
（kv: amo_psyche_state_v1）；本层只落 Core 增量（自我认知条目/越界记录/
身份修正审计/连续性账本），kv: amo_core_state_v1。两者都不进模型层。

纯逻辑：不读库、不联网、不调模型（loader/saver/event_sink 注入）；单测直接打。
"""
from __future__ import annotations

import json
import time

from .boundary import (BoundaryGate, DECISION_ALLOW, EVENT_BOUNDARY_VIOLATION,
                       TIER_ACQUAINTANCE, TIER_CLOSE, TIER_INTIMATE, TIER_STRANGER)
from .continuity import ContinuityGuard, EVENT_CONTINUITY_BREACH
from .identity import (CORE_VALUES, EVENT_IDENTITY_ASSERTION, IdentityCore)
from .self_knowledge import SelfKnowledge

CORE_SCHEMA = 1
MAX_CORE_EVENTS = 60

#: 初始自我认知（文本层种子，出自 persona_core.IDENTITY_CORE 的性格描写；
#: 数值 traits 不在这里——唯一真源是 PsycheState.traits）
SEED_SELF = (
    ("性格", "傲娇，越在乎越容易嘴硬", "TRAIT", 0.9),
    ("脾气", "大小姐脾气，受怠慢会直接表现不满", "TRAIT", 0.85),
    ("立场", "护短但不蔽于是非，有主见有时固执", "TRAIT", 0.85),
    ("记性", "对小事记性很好，可能翻旧账", "HABIT", 0.8),
    ("偏好", "对甜的没有抵抗力", "PREFERENCE", 0.8),
    ("底线", "不讨好不迎合，不为服务委屈自己", "TRAIT", 0.9),
)

#: 会触发连续性检查的事件（状态变化类）
STATE_KINDS = ("user_message", "bot_message", "memory_recalled",
               "action_outcome", "commitment")


class SharedCore:
    """Amo Core 统一数据层：一份人格状态 + 身份/自我/连续性/边界。"""

    def __init__(self, *, engine=None, loader=None, saver=None,
                 event_sink=None, logger=None, clock=None,
                 identity_name: str = "", identity_aliases=None):
        self.clock = clock or time.time
        self.engine = engine
        self.loader = loader
        self.saver = saver
        self.logger = logger
        self._event_sink = event_sink
        self.events = []  # 核心事件环形缓冲（IdentityAssertion/BoundaryViolation/...）

        facts_name = str(identity_name or "").strip()
        self.identity = IdentityCore(name=facts_name, aliases=identity_aliases,
                                     clock=self.clock)
        self.self_knowledge = SelfKnowledge(clock=self.clock)
        self.continuity = ContinuityGuard(self.identity, clock=self.clock)
        self.boundary = BoundaryGate(
            tier_resolver=self.intimacy_of,
            event_sink=self._on_boundary_event,
            spouse_names=self.identity.spouse_names(),
            clock=self.clock)

        self._loaded = False
        if self.loader is not None:
            self._load()
        self._seed_self()
        # 启动断言：她知道她是谁（IdentityAssertion，幂等语义由上报方 dedup）
        ev = self.identity.assertion(now=self.clock())
        self._record(ev)
        self._dispatch(ev["event_type"], ev)

    # --- 状态访问（唯一真源 = PsycheState） --------------------------------------

    def state(self):
        """共享的 PsycheState（九大系统同一份）；无 engine 时为 None。"""
        return getattr(self.engine, "state", None) if self.engine is not None else None

    def intimacy_of(self, actor: str) -> str:
        """actor 亲疏：恋人恒 intimate；其余按 PsycheState.trust 解析。

        trust 是 psyche 按对象记的信任（0–1 + 互动次数）：
        ≥0.85 且≥5 次互动 → close；≥0.65 → acquaintance；其余 stranger。
        """
        a = str(actor or "").strip()
        if not a:
            return TIER_STRANGER
        spouse_names = self.identity.spouse_names()
        if any(n and n in a for n in spouse_names):
            return TIER_INTIMATE
        st = self.state()
        if st is None:
            return TIER_STRANGER
        try:
            row = st.trust_of(a)
        except Exception:
            return TIER_STRANGER
        level = row.get("level")
        events = int(row.get("events") or 0)
        if level is None:
            return TIER_STRANGER
        try:
            level = float(level)
        except (TypeError, ValueError):
            return TIER_STRANGER
        if level >= 0.85 and events >= 5:
            return TIER_CLOSE
        if level >= 0.65:
            return TIER_ACQUAINTANCE
        return TIER_STRANGER

    # --- 统一事件入口 ----------------------------------------------------------------

    def emit(self, kind, /, **payload) -> dict:
        """九大系统 → Core 的统一事件入口（失败静默降级，不阻断主流程）。

        1. 喂 psyche（evolve 到当前时刻 + 对应闭环，同一状态对象）；
        2. 状态变化类事件做连续性检查（越界发 ContinuityBreach）；
        3. 记核心事件 + 调 event_sink。
        """
        kind = str(kind or "")
        now = float(payload.pop("now", None) or self.clock())
        result = {"kind": kind, "ok": True}
        if self.engine is not None:
            try:
                result["psyche"] = self.engine.absorb(kind, now=now, **payload) or {}
            except Exception as exc:
                result["psyche_error"] = str(exc)
                self._log("debug", "[core] psyche 吸收 %s 失败: %s" % (kind, exc))
        if kind in STATE_KINDS:
            report = self.continuity.observe(self.state(), now=now)
            result["continuity_ok"] = report["ok"]
            breach = report.get("breach_event")
            if breach:
                self._record(breach)
                self._dispatch(breach["event_type"], breach)
        return result

    def assert_identity(self) -> dict:
        """显式再断言一次身份（一般启动时已发；此处供测试/外部复用）。"""
        ev = self.identity.assertion(now=self.clock())
        self._record(ev)
        self._dispatch(ev["event_type"], ev)
        return ev

    def revise_identity(self, changes: dict, *, evidence: str, actor: str = "") -> dict:
        """身份修正唯一通道（带证据 + 审计；成功后发 IdentityRevised）。"""
        out = self.identity.revise(changes, evidence=evidence, actor=actor,
                                   now=self.clock())
        if out.get("ok") and out.get("event"):
            self._record(out["event"])
            self._dispatch(out["event"]["event_type"], out["event"])
            self.save(force=True)
        return out

    def note_self(self, topic: str, claim: str, **kw) -> dict:
        """记一条自我认知（成功后发 SelfUpdated 事件）。"""
        out = self.self_knowledge.note(topic, claim, now=self.clock(), **kw)
        if out.get("ok"):
            ev = {"event_type": "SelfUpdated", "topic": topic,
                  "kind": out["entry"].get("kind"), "at": out["entry"].get("at")}
            self._record(ev)
            self._dispatch(ev["event_type"], ev)
        return out

    # --- 只读投影（九大系统各取所需） --------------------------------------------------

    def project(self, system: str = "all") -> dict:
        """按系统名取只读投影；返回值都是副本，改不到本体。"""
        system = str(system or "all").strip().lower()
        st = self.state()
        projections = {
            "identity": {"facts": self.identity.get_facts(),
                         "version": self.identity.version,
                         "values": list(CORE_VALUES)},
            "self": {"statement": self.self_knowledge.self_statement(
                self.identity.get_facts()),
                "topics": self.self_knowledge.topics(),
                "entries": self.self_knowledge.snapshot()},
            "continuity": {"checks": self.continuity.checks,
                           "issues": self.continuity.issues,
                           "snapshot": self.continuity.snapshot()},
            "boundary": {"violations": self.boundary.recent_violations(10)},
            "psyche": (self.engine.persona_fragment()
                       if (self.engine is not None and st is not None) else {}),
            "relations": ({"trust": {k: dict(v) for k, v in st.trust.items()}}
                          if st is not None else {}),
            "memory": ({"episodes": len(st.episodes), "lessons": len(st.lessons),
                        "commitments": len(st.commitments)}
                       if st is not None else {}),
        }
        if system == "all":
            return {k: projections[k] for k in projections}
        return projections.get(system, {})

    # --- 重启不变性（蓝图 Core 验收：四组快照） ----------------------------------------

    def snapshot_four(self) -> dict:
        """人格/身份/关系/记忆四组快照。

        注意：**不含 mood**——情绪是瞬态（向基线衰减），重启前后本就允许不同；
        不变的是身份、核心价值、特质基线、信任关系、记忆条目。
        """
        st = self.state()
        traits = dict(st.traits) if st is not None else {}
        trust = ({k: round(float(v.get("level", 0.5)), 3)
                  for k, v in st.trust.items()} if st is not None else {})
        return {
            "identity": self.identity.snapshot(),
            "persona": {"values": list(CORE_VALUES), "traits": traits},
            "relations": {"trust": trust},
            "memory": {"episodes": len(st.episodes) if st is not None else 0,
                       "lessons": len(st.lessons) if st is not None else 0,
                       "self_entries": len(self.self_knowledge.entries),
                       "commitments": len(st.commitments) if st is not None else 0},
        }

    def verify_restart(self, before: dict) -> tuple:
        """重启前后四组快照对比 → (ok, 差异列表)。"""
        after = self.snapshot_four()
        diff = []
        before = before or {}
        ok_id, id_diff = IdentityCore.verify(before.get("identity") or {},
                                             after.get("identity") or {})
        if not ok_id:
            diff.extend(id_diff)
        bp, ap = before.get("persona") or {}, after.get("persona")
        if bp.get("values") != ap.get("values"):
            diff.append("core_values 不一致")
        if bp.get("traits") != ap.get("traits"):
            diff.append("persona_traits 不一致")
        if (before.get("relations") or {}).get("trust") != after["relations"]["trust"]:
            diff.append("relations/trust 不一致")
        bm = before.get("memory") or {}
        am = after.get("memory")
        for key in ("episodes", "lessons", "self_entries", "commitments"):
            if bm.get(key) != am.get(key):
                diff.append("memory/%s 不一致" % key)
        return (not diff), diff

    # --- 持久化（只落 Core 增量；PsycheState 归 psyche 自己管） --------------------------

    def save(self, *, force: bool = False) -> bool:
        if self.saver is None:
            return False
        if not force:
            return False  # 越界/修正/自我认知都是低频事件，只在显式 force 时落盘
        payload = {
            "schema": CORE_SCHEMA,
            "identity": {"version": self.identity.version,
                         "facts": self.identity.get_facts(),
                         "revisions": self.identity.revisions},
            "self_entries": self.self_knowledge.snapshot(),
            "violations": self.boundary.violations,
            "continuity": {"checks": self.continuity.checks,
                           "issues": self.continuity.issues},
        }
        try:
            self.saver(json.dumps(payload, ensure_ascii=False))
            return True
        except Exception as exc:
            self._log("warning", "[core] 落盘失败: %s" % exc)
            return False

    def _load(self) -> None:
        try:
            raw = self.loader()
        except Exception as exc:
            self._log("debug", "[core] 读取失败: %s" % exc)
            return
        if not raw:
            return
        try:
            data = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
            if not isinstance(data, dict):
                return
            ident = data.get("identity") or {}
            facts = ident.get("facts")
            if isinstance(facts, dict) and facts:
                # 身份修正回放：版本+事实+审计都来自落盘（revise 是唯一来源）
                self.identity.version = int(ident.get("version") or 0)
                self.identity.facts = dict(facts)
                self.identity.revisions = list(ident.get("revisions") or [])
                # 连续性基准跟进到落盘版本（修正回放不算越界）
                self.continuity._core = self.identity.snapshot()
            self.self_knowledge.restore(data.get("self_entries"))
            v = data.get("violations")
            if isinstance(v, list):
                self.boundary.violations = [dict(x) for x in v if isinstance(x, dict)][-30:]
            cont = data.get("continuity") or {}
            self.continuity._checks = int(cont.get("checks") or 0)
            iss = cont.get("issues")
            if isinstance(iss, list):
                self.continuity._issues = [dict(x) for x in iss if isinstance(x, dict)][-20:]
            self._loaded = True
        except Exception as exc:
            self._log("debug", "[core] 状态解析失败: %s" % exc)

    def _seed_self(self) -> None:
        """首启播种自我认知（已有落盘数据则不重复播种）。"""
        if self._loaded and self.self_knowledge.entries:
            return
        if self.self_knowledge.entries:
            return
        now = self.clock()
        for topic, claim, kind, conf in SEED_SELF:
            self.self_knowledge.note(topic, claim, kind=kind, confidence=conf,
                                     source="SELF_OBSERVED", now=now)

    # --- 内部 ----------------------------------------------------------------------

    def _on_boundary_event(self, event: dict) -> None:
        """BoundaryGate 的越界事件 → 核心事件环 + sink（并落盘）。"""
        self._record(event)
        self._dispatch(event.get("event_type", EVENT_BOUNDARY_VIOLATION), event)
        self.save(force=True)

    def _record(self, event: dict) -> None:
        self.events.append(dict(event))
        if len(self.events) > MAX_CORE_EVENTS:
            del self.events[: len(self.events) - MAX_CORE_EVENTS]

    def _dispatch(self, event_type: str, payload) -> None:
        sink = self._event_sink
        if sink is None:
            return
        try:
            sink(str(event_type), payload)
        except Exception:
            pass  # fail-open：上报失败不影响 Core 本体

    def _log(self, level: str, msg: str) -> None:
        if not self.logger:
            return
        try:
            getattr(self.logger, level, self.logger.debug)(msg)
        except Exception:
            pass


__all__ = [
    "CORE_SCHEMA", "MAX_CORE_EVENTS", "SEED_SELF", "STATE_KINDS", "SharedCore",
    "DECISION_ALLOW", "TIER_INTIMATE", "TIER_CLOSE", "TIER_ACQUAINTANCE",
    "TIER_STRANGER", "EVENT_IDENTITY_ASSERTION", "EVENT_BOUNDARY_VIOLATION",
    "EVENT_CONTINUITY_BREACH",
]