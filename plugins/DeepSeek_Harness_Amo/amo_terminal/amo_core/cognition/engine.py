# -*- coding: utf-8 -*-
"""认知系统 · 引擎（2026-12-07，蓝图 B1「01 认知」总装）。

把六个子能力串成 Amo 自己的认知过程（不是「调模型答问」）：

    ①感知 perceive → ②注意力 attend → ③理解 understand
      → ④推理 reason → ⑤元认知 judge（带来源/可信度/不确定性）
      → ⑥修正 correct（新证据改旧判断）

- ``process(perception)``  一路输入走完整条管线，产出 reasoning trace
  （question/decomposition/sources/claims/synthesis/gaps，对齐蓝图
  reasoning_traces 补表）；
- ``judge(...)``           单独落一个判断：发 ``JudgmentFormed`` 事件
  （带 source_refs+confidence），并同步给 psyche（判断→立场闭环）；
- ``correct(...)``         新证据修正旧判断：发 ``CognitionCorrected`` 事件；
- ``exit_guard(text)``     出口元认知检查（委托 fact_guard 两层）。

接线点（蓝图落点：接现有 fact_guard/psyche）：

- **fact_guard**：经历断言幻觉闸 + 一般判断断言检测都在
  ``metacognition.guard_reply`` 里委托，本引擎不复制逻辑；
- **psyche**：构造时传 ``psyche=PsycheEngine``，每次形成/修正判断
  自动 ``form_judgment``（fail-open：psyche 挂了不影响认知主流程）。

持久化：可选 ``loader``/``saver``（JSON 字符串，与 PsycheEngine 同款
契约）；判断与事件都是环形缓冲（有上限），重启后可恢复。
事件先落内存日志，宿主（T02 迁移后）可转投 memory_events。
"""

from __future__ import annotations

import json
import time

from . import attention as A
from . import association as ASSOC
from . import bias_model as BIAS
from . import correction as COR
from . import metacognition as M
from . import perception as P
from . import reasoning as R
from . import understanding as U
from . import uncertainty as UNC
from . import working_memory as WM
from .abstraction import generalize as _generalize, profile as _profile
from .creativity import recombine as _recombine, explore as _explore
from .decision import decide as _decide
from .learning import Learner as _Learner

MAX_JUDGMENTS = 200
MAX_EVENTS = 200
MAX_TRACES = 60
MAX_RECENT_TEXTS = 8

EVENT_JUDGMENT_FORMED = "JudgmentFormed"
EVENT_COGNITION_CORRECTED = "CognitionCorrected"
EVENT_BIAS_FLAGGED = "BiasFlagged"


class CognitionEngine:
    def __init__(self, *, clock=None, psyche=None, db=None, loader=None,
                 saver=None, logger=None, known_names=()):
        self.clock = clock or time.time
        self.psyche = psyche
        self.db = db
        self.loader = loader
        self.saver = saver
        self.logger = logger
        self.known_names = [str(n) for n in (known_names or ()) if n]
        self._judgments = {}         # id → judgment dict
        self.judge_order = []        # id 顺序（环形缓冲用）
        self._events = []            # [{event, ...}]
        self._traces = []            # reasoning traces
        self.focus_topics = []       # 话题锚点（理解层回填，注意力层消费）
        self._recent_texts = []
        self._perception_log = []     # 近期感知（偏差检测 ref_times 用，环形）
        self._counter = 0
        # Mind Engine 十二子能力的常驻件（2026-12-07 扩展）
        self.working_memory = WM.WorkingMemory(clock=self.clock)
        self.associations = ASSOC.AssociationGraph(clock=self.clock)
        self.learner = _Learner(clock=self.clock)
        if loader is not None:
            self._load()

    # --- 持久化（与 PsycheEngine 同款的 loader/saver 契约） -----------------

    def _load(self) -> None:
        try:
            raw = self.loader()
        except Exception as exc:
            self._log("debug", "[cognition] 读取失败: %s" % exc)
            return
        if not raw:
            return
        try:
            data = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
            self._judgments = dict(data.get("judgments") or {})
            self.judge_order = list(data.get("judge_order") or self._judgments)
            self._events = list(data.get("events") or [])
            self.focus_topics = list(data.get("focus_topics") or [])
            self._counter = int(data.get("counter") or 0)
        except Exception as exc:
            self._log("debug", "[cognition] 状态解析失败: %s" % exc)

    def save(self, *, force: bool = True) -> bool:
        if self.saver is None:
            return False
        try:
            self.saver(json.dumps({
                "judgments": self._judgments,
                "judge_order": self.judge_order,
                "events": self._events[-MAX_EVENTS:],
                "focus_topics": self.focus_topics,
                "counter": self._counter,
            }, ensure_ascii=False))
            return True
        except Exception as exc:
            self._log("warning", "[cognition] 落盘失败: %s" % exc)
            return False

    def _log(self, level: str, msg: None):
        if not self.logger:
            return
        try:
            getattr(self.logger, level, self.logger.debug)(msg)
        except Exception:
            pass

    def _next_id(self, prefix: str) -> str:
        self._counter += 1
        return "%s%d" % (prefix, self._counter)

    # --- ① 感知 -------------------------------------------------------------

    def perceive(self, kind, *, source="", text="", payload=None, now=None,
                 umo="") -> dict:
        p = P.perceive(kind, source=source, text=text, payload=payload,
                       at=now if now else self.clock(), umo=umo)
        return p

    # --- ② 注意力 ------------------------------------------------------------

    def attend(self, perception) -> dict:
        return A.score(perception, focus_topics=self.focus_topics,
                       known_names=self.known_names,
                       recent_texts=self._recent_texts)

    # --- ③ 理解 ---------------------------------------------------------------

    def understand(self, perception) -> dict:
        return U.understand(perception, known_names=self.known_names)

    # --- ④⑤ 推理 + 元认知：完整管线 ------------------------------------------

    def process(self, perception) -> dict:
        """一路感知走完整管线，产出 reasoning trace。

        trace 六段（对齐蓝图 reasoning_traces）：question /
        decomposition / sources / claims / synthesis / gaps。
        注意力 IGNORE 的输入不进理解/推理（省算力，规则可决的不调模型）。
        """
        now = float(self.clock())
        p = perception if isinstance(perception, dict) else P.perceive(
            "system", text=str(perception or ""))
        att = self.attend(p)
        trace = {
            "question": str(p.get("text") or "")[:200],
            "decomposition": {},
            "sources": [str(p.get("source") or "")],
            "claims": [],
            "synthesis": "",
            "gaps": [],
            "attention": att,
            "perception_id": p.get("id", ""),
            "at": now,
        }
        if att["level"] == A.LEVEL_IGNORE:
            trace["gaps"].append("attention_ignore")
            self._remember_trace(trace)
            return trace
        und = {}
        try:
            und = self.understand(p)
            trace["decomposition"] = {
                "persons": und.get("persons"), "intent": und.get("intent"),
                "events": und.get("events"), "causes": und.get("causes"),
            }
            trace["claims"] = R.analyze(und)
            # 话题锚点回填（注意力层下一轮消费）
            for t in und.get("topics") or ():
                if t and t not in self.focus_topics:
                    self.focus_topics.append(t)
            self._trim(self.focus_topics, 12)
            # 证据：感知自带 evidence 才算有证据；没有 → 判断落 UNKNOWN
            ev = p.get("payload", {}).get("evidence") if isinstance(
                p.get("payload"), dict) else None
            judgment = self._judge_from_trace(p, und, ev, now=now)
            if judgment:
                trace["synthesis"] = judgment["text"]
                if M.is_speculative(judgment):
                    trace["synthesis"] = M.abstain_suggestion(judgment) or judgment["text"]
                    trace["gaps"].append("no_evidence:abstain")
                trace["sources"] = list(dict.fromkeys(
                    trace["sources"] + judgment.get("source_refs", [])))
            else:
                trace["gaps"].append("no_judgment_needed")
        except Exception as exc:
            trace["gaps"].append("understand_error:%s" % exc)
        self._remember_trace(trace)
        self._remember_text(p.get("text", ""))
        self._remember_perception(p)
        # 工作记忆：一路感知都进有限工作区（focus 由上层显式设置）
        try:
            self.working_memory.remember(
                p.get("text", ""), kind=str(p.get("kind") or "episode"),
                salience=0.6 if att.get("level") == A.LEVEL_FOCUS else 0.3)
        except Exception:
            pass
        # 联想图：理解出的人物/话题/事件两两连边（一起出现=联想线索）
        try:
            assoc_items = list(und.get("topics") or ())
            assoc_items += [per.get("name", "") for per in (und.get("persons") or ())]
            assoc_items += [ev.get("action", "") for ev in (und.get("events") or ())]
            self.associations.observe([x for x in assoc_items if x])
        except Exception:
            pass
        self.save()
        return trace

    def _remember_perception(self, p) -> None:
        self._perception_log.append(p)
        self._trim_list(self._perception_log, MAX_RECENT_TEXTS)

    def _judge_from_trace(self, p, und, evidence, *, now) -> dict | None:
        """从理解结果落一个判断（元认知规则强制）。

        只对「有明确意图/事件/因果」的感知落判断；纯寒暄不落。
        证据只认感知 payload 里自带的 evidence（hits=0 → UNKNOWN）。
        """
        intent = und.get("intent")
        if intent in (U.INTENT_GREETING, U.INTENT_UNKNOWN) \
                and not und.get("events") and not und.get("causes"):
            return None
        topic = (und.get("topics") or [""])[0] or str(p.get("source") or "general")
        text = str(p.get("text") or "")[:120]
        refs, kind = [], ""
        if isinstance(evidence, dict):
            hits = int(evidence.get("hits") or 0)
            if hits > 0:
                refs = [str(x) for x in (evidence.get("refs") or ()) if x]
                kind = str(evidence.get("kind") or "")
        j = R.draft(topic, text, source_refs=refs, evidence_kind=kind,
                    confidence=0.5 if refs else 0.2, at=now,
                    jid=self._next_id("j"))
        self._record_judgment(j, formed_event=True)
        return j

    # --- ⑤ 元认知：单独落判断（POST /v1/cognition/judge 的本地等价） ---------

    def judge(self, topic, text, *, source_refs=(), evidence_kind="",
              confidence=0.5, stance=None, now=None) -> dict:
        """落一个带来源/可信度/不确定性的判断，发 JudgmentFormed，同步 psyche。"""
        now = float(now) if now else self.clock()
        j = M.make_judgment(text, topic, source_refs=source_refs,
                            evidence_kind=evidence_kind, confidence=confidence,
                            stance=stance, at=now, jid=self._next_id("j"))
        self._record_judgment(j, formed_event=True)
        self.save()
        return j

    def _record_judgment(self, j, *, formed_event=True) -> None:
        jid = j.get("id") or self._next_id("j")
        j["id"] = jid
        # 认知偏差模型：落库前先扫一遍她可能犯的结构性错误（fail-open）
        try:
            flags = BIAS.screen(j, context=self._bias_context(j))
        except Exception:
            flags = []
        j["bias_flags"] = flags
        self._judgments[jid] = j
        self.judge_order.append(jid)
        self._trim_list(self.judge_order, MAX_JUDGMENTS)
        for old in list(self.judge_order[:-MAX_JUDGMENTS]):
            self._judgments.pop(old, None)
        if formed_event:
            self._emit({
                "event": EVENT_JUDGMENT_FORMED, "judgment_id": jid,
                "topic": j.get("topic", ""), "status": j.get("status", ""),
                "source_refs": list(j.get("source_refs") or []),
                "confidence": j.get("confidence"),
                "uncertainty": j.get("uncertainty"),
                "at": j.get("created_at"),
            })
            if flags:
                self._emit({
                    "event": EVENT_BIAS_FLAGGED, "judgment_id": jid,
                    "biases": [f.get("bias", "") for f in flags],
                    "at": j.get("created_at"),
                })
        self._sync_psyche(j)

    def _bias_context(self, j) -> dict:
        """偏差检测上下文：最近输入数/时间窗/来源时间（能拿多少给多少）。"""
        now = float(self.clock())
        ref_times = {}
        for p in self._perception_log:
            pid = str(p.get("id") or "")
            for r in (p.get("payload", {}) or {}).get("evidence", {}).get("refs", []) \
                    if isinstance(p.get("payload"), dict) else []:
                ref_times.setdefault(str(r), float(p.get("at") or 0.0))
        return {
            "now": now,
            "recent_input_count": len(self._recent_texts),
            "ref_times": ref_times,
            "counter_checked": False,   # 引擎暂无主动反证检索：坐实一律视为未查反证
        }

    def _sync_psyche(self, j) -> None:
        """接 psyche：判断 → 立场/可信度闭环（fail-open）。"""
        if self.psyche is None or j.get("stance") is None:
            return
        try:
            self.psyche.form_judgment(
                j.get("topic", ""), float(j["stance"]),
                confidence=float(j.get("confidence") or 0.5),
                basis=";".join(j.get("source_refs") or []) or j.get("evidence_kind", ""))
        except Exception as exc:
            self._log("debug", "[cognition] psyche 同步失败: %s" % exc)

    # --- ⑥ 认知修正 ------------------------------------------------------------

    def correct(self, judgment_id, evidence, *, counter=False, new_text="",
                now=None) -> dict:
        """新证据修正旧判断：confirm/revise + CognitionCorrected 事件。"""
        now = float(now) if now else self.clock()
        j = self._judgments.get(str(judgment_id))
        out = {"ok": False, "reason": "judgment_not_found", "judgment": None,
               "new_judgment": None, "record": None}
        if j is None:
            return out
        old_j, new_j, record = COR.apply_correction(
            j, evidence, counter=counter, new_text=new_text, now=now)
        out.update({"ok": True, "judgment": old_j, "new_judgment": new_j,
                    "record": record, "reason": record.get("reason", "")})
        if new_j is not None:
            self._record_judgment(new_j, formed_event=True)
        self._emit({
            "event": EVENT_COGNITION_CORRECTED,
            "judgment_id": old_j.get("id", ""),
            "op": record.get("op"),
            "accepted": bool(record.get("accepted")),
            "old_status": record.get("old_status", old_j.get("status")),
            "new_status": old_j.get("status") if not new_j else new_j.get("status"),
            "new_judgment_id": new_j.get("id", "") if new_j else "",
            "evidence_refs": list(record.get("evidence_refs") or []),
            "reason": record.get("reason", ""),
            "at": record.get("at", now),
        })
        self.save()
        return out

    # --- 出口元认知（接 fact_guard） ------------------------------------------

    def exit_guard(self, text, *, db=None, evidence=None, user_text="",
                   evidence_hits=None):
        """出口检查：经历幻觉闸 + 一般判断断言检测（委托 metacognition）。"""
        return M.guard_reply(text, db=db if db is not None else self.db,
                             evidence=evidence, user_text=user_text,
                             evidence_hits=evidence_hits)

    # --- 查询 ------------------------------------------------------------------

    def judgment(self, judgment_id):
        return self._judgments.get(str(judgment_id))

    def judgments(self, topic=None):
        rows = [self._judgments[i] for i in self.judge_order if i in self._judgments]
        if topic:
            rows = [j for j in rows if j.get("topic") == str(topic)]
        return rows

    def events(self, event=None):
        if event:
            return [e for e in self._events if e.get("event") == event]
        return list(self._events)

    def traces(self):
        return list(self._traces)

    # --- Mind Engine 十二子能力入口（2026-12-07 扩展，委托各子模块） ----------

    def associate(self, item, *, top_k=5) -> list:
        """联想：给定一项召回联想对象（线索，不是证据）。"""
        return self.associations.associates(item, top_k=top_k)

    def abstract(self, observations) -> list:
        """抽象：多次观察 → 一般化假设（永远假设口径）。"""
        return _generalize(observations)

    def profile(self, person, observations) -> dict:
        """人物画像假设（多次观察归纳，不坐实）。"""
        return _profile(person, observations)

    def learn(self, key, outcome, *, note="") -> dict:
        """学习：记一次经验结果，更新先验（样本少不装懂）。"""
        return self.learner.observe(key, outcome, note=note)

    def create(self, elements, *, from_item="") -> list:
        """创造：受控重组出创意假设（creative_hypothesis，不是事实）。"""
        if from_item:
            return _explore(self.associations, from_item,
                            top_k=3, max_ideas=len(elements) or 8)
        return _recombine(elements)

    def decide(self, options, **kw) -> dict:
        """决策：带解释的选择；证据分差不够 → defer（缓一缓）。"""
        return _decide(options, **kw)

    def uncertainty_action(self, judgment) -> str:
        """不确定性处置：查/问/说不好/盯着。"""
        return UNC.action(judgment)

    def bias_self_check(self, judgment) -> str:
        """让她识别自己可能犯的错误：返回「我可能犯了X偏差…」老实话。"""
        try:
            return BIAS.self_check(judgment, context=self._bias_context(judgment))
        except Exception:
            return ""

    # --- 内部 ------------------------------------------------------------------

    def _emit(self, ev: dict) -> None:
        self._events.append(ev)
        self._trim_list(self._events, MAX_EVENTS)

    def _remember_trace(self, trace: dict) -> None:
        self._traces.append(trace)
        self._trim_list(self._traces, MAX_TRACES)

    def _remember_text(self, text) -> None:
        t = str(text or "").strip()
        if not t:
            return
        self._recent_texts.append(t)
        self._trim_list(self._recent_texts, MAX_RECENT_TEXTS)

    @staticmethod
    def _trim(lst: list, n: int) -> None:
        while len(lst) > n:
            lst.pop(0)

    @staticmethod
    def _trim_list(lst: list, n: int) -> None:
        while len(lst) > n:
            lst.pop(0)


class MindEngine(CognitionEngine):
    """Mind Engine：认知与智能系统总视图（蓝图 B1「03 认知与智能」）。

    不只是 LLM 推理——十二子能力 + 认知偏差模型全部落在
    ``amo_core/cognition/`` 包内，规则层确定性、不调模型；
    模型只是可选注入层。能力 → 模块映射：

    ==========  ============================  ==========================
    子能力       模块                           说明
    ==========  ============================  ==========================
    ① 感知       perception.py                 四类来源归一，来源留痕
    ② 注意力     attention.py                  硬信号打分 focus/background/ignore
    ③ 工作记忆   working_memory.py             有限容量/衰减/focus 保护
    ④ 推理       reasoning.py                  演绎/归纳/因果/分析/比较/预测
    ⑤ 联想       association.py                共现图+相似度兜底（线索非证据）
    ⑥ 抽象       abstraction.py                多次观察→一般化假设（不坐实）
    ⑦ 预测       reasoning.predict             频率口径，confidence 封顶
    ⑧ 元认知     metacognition.py              来源/可信度/不确定性；推测不升事实
    ⑨ 学习       learning.py                   Beta 先验+ prediction error 触发器
    ⑩ 创造       creativity.py                 受控重组→creative_hypothesis
    ⑪ 决策       decision.py                   带解释选择；分差不够→defer
    ⑫ 不确定性   uncertainty.py                类型/区间/传播/处置
    ==========  ============================  ==========================

    认知偏差模型 ``bias_model.py``：确认/过度自信/锚定/可得性/归因/
    近期事件六检测器，落判断时自动扫（``bias_flags`` + BiasFlagged
    事件）——让她识别自己可能犯的**结构性**错误，不是故意犯错。
    """

    #: 十二子能力 → 模块名（宿主可枚举/自检）
    CAPABILITIES = {
        "perception": "perception", "attention": "attention",
        "working_memory": "working_memory", "reasoning": "reasoning",
        "association": "association", "abstraction": "abstraction",
        "prediction": "reasoning.predict", "metacognition": "metacognition",
        "learning": "learning", "creativity": "creativity",
        "decision": "decision", "uncertainty": "uncertainty",
    }
    BIAS_MODEL = "bias_model"

    @classmethod
    def capability_map(cls) -> dict:
        return dict(cls.CAPABILITIES)


__all__ = [
    "CognitionEngine", "MindEngine", "MAX_JUDGMENTS", "MAX_EVENTS",
    "EVENT_JUDGMENT_FORMED", "EVENT_COGNITION_CORRECTED", "EVENT_BIAS_FLAGGED",
]