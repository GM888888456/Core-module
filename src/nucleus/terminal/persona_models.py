# -*- coding: utf-8 -*-
"""人格/行为模型分离（方案 5.1 ②）。

Terminal 里 PersonaProfile、短时状态、情绪、回复策略全部混在 ContextMixin/
human_state 里。这里拆成五个显式对象：

- ``PersonaProfile``    ：人格事实（姓名/别名/身份/关系定义）——**来自 data
  平台**（PersonaFactSource 注入），不可被运行时覆盖；
- ``PersonaState``      ：短时状态（心情/精力/场景）——由 Runtime 缓存，
  通过 EventSink 持久化事件，重启可回放；
- ``EmotionState``      ：情绪向量（含衰减/混合）；
- ``ReplyPolicy``       ：回复决策参数（概率、门槛）——参数化，不写死；
- ``ConversationPolicy``：会话策略（群/私聊、称呼规则、召回范围）。

``PersonaRuntime`` 是五者的装配点：profile 只读、state 可写、policy 可换。
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Dict, List, Mapping, Optional

# ---------------------------------------------------------------------------
# 人格事实（data 平台来源，只读）
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class PersonaProfile:
    """稳定身份定义。字段来自 data 平台 persona 接口；Terminal 不再自造一份。"""

    name: str = ""
    aliases: tuple = ()
    identity_line: str = ""          # 「【你是谁」正文（平台渲染好的块）
    relations: Mapping = field(default_factory=dict)   # 关系定义（如 spouse）
    fixed_facts: Mapping = field(default_factory=dict)  # 生日/身高等固定设定
    source: str = "amo_data"          # 事实来源标记（审计用）

    @classmethod
    def from_facts(cls, facts: Optional[Mapping[str, Any]]) -> "PersonaProfile":
        facts = dict(facts or {})
        aliases = facts.get("aliases") or facts.get("alias_names") or ()
        if isinstance(aliases, str):
            aliases = tuple(a.strip() for a in aliases.replace("、", ",").split(",") if a.strip())
        return cls(
            name=str(facts.get("name") or ""),
            aliases=tuple(str(a) for a in aliases),
            identity_line=str(facts.get("identity_line") or facts.get("persona_text") or ""),
            relations=dict(facts.get("relations") or {}),
            fixed_facts=dict(facts.get("fixed_facts") or {}),
            source=str(facts.get("source") or "amo_data"),
        )

    def to_block(self) -> str:
        """渲染成注入块；空事实返回空串（fail-open，不注入假身份）。"""
        if not self.name and not self.identity_line:
            return ""
        head = "姓名：%s" % self.name if self.name else ""
        if self.aliases:
            head += ("（也叫 %s）" % "、".join(self.aliases)) if head else "姓名别名：%s" % "、".join(self.aliases)
        return "\n".join(x for x in (head, self.identity_line) if x)


# ---------------------------------------------------------------------------
# 短时状态（Runtime 缓存 + 事件持久化）
# ---------------------------------------------------------------------------
@dataclass
class EmotionState:
    """情绪向量。valence/arousal/dominance ∈ [0,1]；decay 每轮向基线回落。"""

    valence: float = 0.5
    arousal: float = 0.5
    dominance: float = 0.5
    baseline: tuple = (0.5, 0.5, 0.5)

    def decay(self, rate: float = 0.1) -> "EmotionState":
        b = self.baseline
        return EmotionState(
            valence=self.valence + (b[0] - self.valence) * rate,
            arousal=self.arousal + (b[1] - self.arousal) * rate,
            dominance=self.dominance + (b[2] - self.dominance) * rate,
            baseline=self.baseline,
        )

    def blend(self, other: "EmotionState", weight: float = 0.5) -> "EmotionState":
        w = max(0.0, min(1.0, weight))
        return EmotionState(
            valence=self.valence * (1 - w) + other.valence * w,
            arousal=self.arousal * (1 - w) + other.arousal * w,
            dominance=self.dominance * (1 - w) + other.dominance * w,
            baseline=self.baseline,
        )

    def dominant_label(self) -> str:
        if self.arousal >= 0.7:
            return "激动" if self.valence >= 0.5 else "上头"
        if self.valence <= 0.3:
            return "低落"
        if self.dominance >= 0.7:
            return "强势"
        return "平稳"

    def to_dict(self) -> Dict[str, Any]:
        return {"valence": self.valence, "arousal": self.arousal,
                "dominance": self.dominance, "label": self.dominant_label()}


@dataclass
class PersonaState:
    """短时状态：Runtime 缓存持有；落盘走事件（events.emit），不是数据库真源。

    与 PersonaProfile 的分界：这里任何字段都**不能**改写固定身份
    （对应 Terminal 的 IDENTITY_PRIORITY 口径：动态状态只补充，不重定义）。
    """

    scene: str = "private"            # private/group
    activity: str = ""                # sleep/work/meal/...
    health: str = ""                  # 感冒/疲惫/...
    mood_note: str = ""
    emotion: EmotionState = field(default_factory=EmotionState)
    extra: Dict[str, Any] = field(default_factory=dict)
    updated_at: float = 0.0

    def apply_event(self, event: Mapping[str, Any]) -> None:
        """回放/应用一条状态事件（事件持久化的读侧）。"""
        etype = str(event.get("type") or "")
        payload = dict(event.get("payload") or {})
        if etype == "persona.state":
            for key in ("scene", "activity", "health", "mood_note"):
                if key in payload:
                    setattr(self, key, str(payload[key]))
            emo = payload.get("emotion")
            if isinstance(emo, Mapping):
                self.emotion = replace(
                    self.emotion,
                    valence=float(emo.get("valence", self.emotion.valence)),
                    arousal=float(emo.get("arousal", self.emotion.arousal)),
                    dominance=float(emo.get("dominance", self.emotion.dominance)),
                )
            self.extra.update(dict(payload.get("extra") or {}))
            try:
                self.updated_at = float(payload.get("updated_at") or self.updated_at)
            except (TypeError, ValueError):
                pass

    def to_events(self, now: float = 0.0) -> List[Dict[str, Any]]:
        """导出待落盘事件（Runtime 缓存 → EventSink 的载荷）。"""
        return [{
            "type": "persona.state",
            "payload": {
                "scene": self.scene, "activity": self.activity,
                "health": self.health, "mood_note": self.mood_note,
                "emotion": self.emotion.to_dict(),
                "extra": dict(self.extra), "updated_at": now or self.updated_at,
            },
        }]


# ---------------------------------------------------------------------------
# 策略对象（参数化，可被 behavior_policy 替换）
# ---------------------------------------------------------------------------
@dataclass
class ReplyPolicy:
    """回复决策参数。全部数值可配置——不写死在算法里（方案 5.1 ③）。"""

    base_probability: float = 0.95
    activity_factors: Mapping = field(default_factory=lambda: {
        "sleep": 0.02, "work": 0.42, "study": 0.50, "commute": 0.60, "meal": 0.85,
    })
    health_factors: Mapping = field(default_factory=lambda: {
        "感冒": 0.55, "低烧": 0.35, "轻微不适": 0.70, "疲惫": 0.70,
    })
    period_factors: Mapping = field(default_factory=lambda: {
        "月经期": 0.80, "黄体期": 0.90, "排卵期": 1.05,
    })
    relation_floors: Mapping = field(default_factory=lambda: {"相恋": 0.90})
    relation_multipliers: Mapping = field(default_factory=lambda: {"仇恨": 0.20, "抵触": 0.45})
    depressed_multiplier: float = 0.35
    min_probability: float = 0.0
    max_probability: float = 1.0

    def probability(self, state: PersonaState, relation: str, *, depressed: bool = False) -> float:
        p = self.base_probability
        p *= float(self.activity_factors.get(state.activity, 1.0))
        p *= float(self.health_factors.get(state.health, 1.0))
        if depressed:
            p *= self.depressed_multiplier
        if relation in self.relation_floors:
            p = max(p, float(self.relation_floors[relation]))
        p *= float(self.relation_multipliers.get(relation, 1.0))
        return max(self.min_probability, min(self.max_probability, p))


@dataclass
class ConversationPolicy:
    """会话策略：群/私聊差异、召回范围、称呼规则开关。"""

    group_recall_limit: int = 4
    group_short_message_limit: int = 2
    short_message_len: int = 3
    allow_recall_in_group: bool = True
    use_call_name_recognition: bool = True
    expose_lover_only_pet_names: bool = False   # 恋人专属爱称不对外人用

    def recall_limit(self, is_group: bool, text_len: int, global_limit: int = 6) -> int:
        """群聊短消息只补 2 条（原 _recall 口径）；其余用全局配置。"""
        if is_group:
            limit = min(self.group_recall_limit, global_limit)
            if text_len <= self.short_message_len:
                limit = min(limit, self.group_short_message_limit)
            return max(1, limit)
        return max(1, global_limit)


# ---------------------------------------------------------------------------
# 装配点
# ---------------------------------------------------------------------------
class PersonaRuntime:
    """profile（只读事实）+ state（短时、可回放）+ policy（可换）的装配点。

    Runtime 负责：
    1. 从 PersonaFactSource 拉事实建 profile（data 平台是唯一事实源）；
    2. 缓存 state，变更时调 services.emit 落事件；
    3. 持有可替换的 ReplyPolicy / ConversationPolicy。
    """

    def __init__(self, profile: PersonaProfile, services: Any = None,
                 reply_policy: Optional[ReplyPolicy] = None,
                 conversation_policy: Optional[ConversationPolicy] = None):
        self.profile = profile
        self.services = services
        self.state = PersonaState()
        self.reply_policy = reply_policy or ReplyPolicy()
        self.conversation_policy = conversation_policy or ConversationPolicy()

    @classmethod
    def from_source(cls, services: Any) -> "PersonaRuntime":
        facts: Mapping[str, Any] = {}
        if services is not None and services.persona_facts is not None:
            try:
                facts = services.persona_facts.load_profile() or {}
            except Exception:
                facts = {}
        return cls(PersonaProfile.from_facts(facts), services)

    def update_state(self, **changes: Any) -> None:
        """改短时状态并落事件（Runtime 缓存 + 事件持久化）。"""
        for key, value in changes.items():
            if hasattr(self.state, key):
                setattr(self.state, key, value)
        self.state.updated_at = float(
            self.services.now() if self.services is not None else 0.0)
        if self.services is not None:
            for ev in self.state.to_events(now=self.state.updated_at):
                self.services.emit(ev["type"], ev["payload"])

    def replay_events(self, events: List[Mapping[str, Any]]) -> None:
        """重启后回放事件恢复短时状态。"""
        for ev in events or []:
            self.state.apply_event(ev)