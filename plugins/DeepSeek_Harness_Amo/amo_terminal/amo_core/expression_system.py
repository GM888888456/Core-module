# -*- coding: utf-8 -*-
"""08 表达系统（蓝图 B1 §08 / 任务 T28+T29，2026-12-07）。

解决「不能每次都像高级 AI 一样讲话」：把表达从"每轮重新生成的标准答案"
变成**资产（数据化）× 状态投影（PsycheState 约束）× 真实上下文**三者的合成。

十要素（全部落在 ``DEFAULT_ASSETS``，可被 data/expression_assets.json 覆盖）：

    ① language_habits    语言习惯（语气词/省略号/标点/不写动作旁白）
    ② vocabulary         常用词汇（按关系分区）
    ③ catchphrases       口头禅（带使用约束：频率上限/禁连用开场）
    ④ length_pref        句子长度偏好（按关系分区的短/中/长比例）
    ⑤ rhythm             表达节奏（气泡拆分/停顿/打字延迟）
    ⑥ humor              幽默方式（方式库 + 心情闸门）
    ⑦ emotion_expr       情绪表达习惯（内外分离：hint 只给强度不给情绪本身）
    ⑧ relationship_modes 不同关系下的交流方式（亲密/普通/正式/陌生）
    ⑨ silence_policy     沉默和简短回复的合理性（场景×关系×状态）
    ⑩ formality          正式与非正式场景切换（三因子：关系×状态×上下文）

**关键机制：表达内容必须受人格状态和真实上下文约束。**
``state_constraints`` 从 PsycheState（mood/drives/trust/voice）推出当前
允许/降权/回避的表达——状态不允许的表达（如低落时过度活泼）降权，
而不是每次都按同一套标准答案生成。``ExpressionGate`` 是宿主入口：
directives() 每轮从**当前**状态重建注入段（状态是源，prompt 是投影），
check() 做表达-状态一致性校验（T29），silence() 走沉默策略，
note_sent() 把用过的语气记回 voice.styles（语气不重样闭环）。

与既有模块的关系（落点）：
- ``voice_guard``   出口去 AI 腔；本模块给它提供心情分区的兜底短句参数；
- ``style_refine``  指纹/档案渲染；本模块的资产段由 style_refine 渲染；
- ``expression_guard`` 口癖去重；StateConsistencyGuard（表达-状态一致性）
  加在该文件，调用本模块的 state_constraints；
- ``persona_client.get_expression_hint``（平台 expression_styles/056）：
  异步 hint 经 ``platform_hint`` 参数并入约束，本模块本身不做网络调用。

纯函数/纯状态，零 astrbot、零网络、零 LLM 调用，可离线单测；
所有对外入口 fail-open（任何异常都降级为「无约束」，不阻断回复）。

事件标记（蓝图 §08）：``SilenceChosen``（沉默被选择）、``StyleShift``
（正式/非正式档位变化）——由 Gate 返回值携带，宿主负责记日志/发事件。
"""

from __future__ import annotations

import json
import os
import re

# ---------------------------------------------------------------------------
# 关系档位与心情阈值（与 psyche.engine._TONE_BANK 的 ±0.25 分区一致）
# ---------------------------------------------------------------------------

#: 关系类型 → 正式度基数（0=最随意 1=中间 2=最正式）。
RELATIONSHIP_FORMALITY = {"intimate": 0, "normal": 1, "stranger": 1, "formal": 2}

FORMALITY_LABELS = {0: "informal", 1: "normal", 2: "formal"}

#: 心情分区阈值（valence）。
VALENCE_POSITIVE = 0.25
VALENCE_NEGATIVE = -0.25

#: 上下文里的正式/非正式信号词（⑩ 三因子中的"真实上下文"）。
FORMAL_CONTEXT_SIGNALS = (
    "工作", "上班", "会议", "汇报", "客户", "老板", "上司", "老师", "申请",
    "面试", "合同", "正式", "麻烦你", "请问",
)
INFORMAL_CONTEXT_SIGNALS = (
    "哈哈", "开玩笑", "吐槽", "梗", "游戏", "撒娇", "私聊", "嘿嘿",
)

#: 沉默决策（⑨）。
SILENCE_REPLY = "reply"
SILENCE_SHORT = "short"
SILENCE_SILENT = "silent"

#: 蓝图 §08 事件标记。
EVENT_STYLE_SHIFT = "StyleShift"
EVENT_SILENCE_CHOSEN = "SilenceChosen"

# ---------------------------------------------------------------------------
# 十要素默认资产（数据化；语料口径来自 voice_guard/expression_guard 实战词表）
# ---------------------------------------------------------------------------

DEFAULT_ASSETS: dict = {
    "version": 1,
    # ① 语言习惯
    "language_habits": {
        "particles": ["啊", "呢", "吧", "哦", "啦", "呀", "嗯", "唔"],
        "particle_position": "语气词优先放句尾",
        "ellipsis": "「……」表示停顿/迟疑，每 2–3 条至少 1 条",
        "punctuation": "真人很少在句尾打句号；问号/感叹号/省略号按需",
        "no_action_brackets": True,   # 不写（笑）这类动作旁白
        "no_star_narration": True,    # 不写 *旁白*
        "no_tilde_pile": True,        # 不堆波浪号
    },
    # ② 常用词汇（按关系分区；avoid 与 voice_guard 规则表同源）
    "vocabulary": {
        "intimate": ["哼", "切", "得了", "知道啦", "别闹", "行吧", "随便你", "笨蛋"],
        "normal": ["嗯", "哦", "好吧", "行", "还行", "随便", "看看", "再说"],
        "formal": ["好的", "明白", "收到", "可以", "没问题", "辛苦了"],
        "stranger": ["你好", "嗯", "好的", "谢谢"],
        "avoid": ["作为AI", "首先…其次…最后", "总之", "希望对你有帮助",
                  "这个问题很好", "让我们", "期待未来"],
    },
    # ③ 口头禅（带使用约束，防每条都用、防连用开场）
    "catchphrases": [
        {"word": "哼", "use": "不高兴/傲娇", "max_per_n_msgs": 3,
         "forbid_repeat_open": True},
        {"word": "切", "use": "不屑", "max_per_n_msgs": 2,
         "forbid_repeat_open": True},
        {"word": "知道啦", "use": "不耐烦的答应", "max_per_n_msgs": 2,
         "forbid_repeat_open": False},
        {"word": "……", "use": "停顿/无语", "max_per_n_msgs": None,
         "forbid_repeat_open": False},
    ],
    # ④ 句子长度偏好（按关系分区）
    "length_pref": {
        "intimate": {"short_ratio": 0.45, "med_max": 30, "long_max": 80,
                     "note": "短句为主，可以只回半句"},
        "normal": {"short_ratio": 0.30, "med_max": 40, "long_max": 120,
                   "note": "中短句，接话为主"},
        "formal": {"short_ratio": 0.10, "med_max": 60, "long_max": 200,
                   "note": "完整句子，把事说清"},
        "stranger": {"short_ratio": 0.35, "med_max": 30, "long_max": 80,
                     "note": "客气且短"},
        "hard_rule": "每 3 条回复至少 1 条少于 10 字",
    },
    # ⑤ 表达节奏
    "rhythm": {
        "bubble_split": "长回复可拆成两条短气泡（拼起来与原文一致）",
        "pause": "用「……」表示停顿，不每条都写完整匀称的段落",
        "typing_delay": "短消息即时，长消息稍作延迟",
        "multi_bubble_max": 2,
    },
    # ⑥ 幽默方式（心情闸门：低落时不过度活泼）
    "humor": {
        "styles": ["吐槽", "调侃", "自嘲", "冷幽默"],
        "default": "吐槽",
        "mood_gate": {"min_valence_for_playful": -0.10,
                      "min_valence_for_selfdep": -0.50},
        "forbid": ["正式场合开玩笑", "对方倾诉时幽默", "拿别人的痛处开玩笑"],
    },
    # ⑦ 情绪表达习惯（内外分离：external hint 只给强度，不替代表演）
    "emotion_expr": {
        "happy": ["可以直接开心，轻快调侃", "不堆感叹号"],
        "angry": ["带刺但不升级", "可以安静一会", "不写动作旁白"],
        "sad": ["安静、短句", "不强行正能量",
                "可以说「有点低落」但不索取安慰"],
        "external_rule": "低落时可以不掩饰，但不表演；hint 只给强度不给情绪本身",
    },
    # ⑧ 不同关系下的交流方式
    "relationship_modes": {
        "intimate": {"formality": "informal", "address": "直接称呼或昵称",
                     "length": "短句为主", "humor": "高",
                     "care": "可以直接耍小脾气"},
        "normal": {"formality": "informal", "address": "你",
                   "length": "中等", "humor": "中", "care": "点到为止"},
        "formal": {"formality": "formal", "address": "您/对方称呼",
                   "length": "完整句", "humor": "低", "care": "礼貌有距离"},
        "stranger": {"formality": "normal", "address": "你",
                     "length": "短", "humor": "很低", "care": " minimal"},
    },
    # ⑨ 沉默和简短回复的合理性（场景×关系×状态）
    "silence_policy": {
        "always_reply": ["被直接 @ 或提问", "对方倾诉/求助",
                         "正式场合对方在等回复"],
        "short_ok": ["群聊日常闲聊", "话题已闭合", "状态低落只需最小回应"],
        "silent_ok": ["群聊复读/无新信息且已有人回答",
                      "深夜+低精力+非亲密",
                      "情绪很低时在群聊里可以选择不说话"],
        "state_rules": {"low_valence_silent": "valence<-0.45 且群聊且非亲密 → 允许沉默",
                        "low_energy_short": "drives.rest>0.7 → 倾向简短回复"},
        "principle": "群里沉默好过烂话；私聊换一句极短回应而不是硬聊",
    },
    # ⑩ 正式与非正式场景切换（三因子：关系类型×当前状态×真实上下文）
    "formality": {
        "factors": ["relationship", "state", "context"],
        "context_formal_signals": list(FORMAL_CONTEXT_SIGNALS),
        "context_informal_signals": list(INFORMAL_CONTEXT_SIGNALS),
        "state_rule": "valence<-0.25 时正式度上调一级（低落时不贫嘴）",
        "arousal_rule": "arousal>0.7 时句子更短、节奏更快",
        "default_by_relationship": {"intimate": "informal", "normal": "informal",
                                    "formal": "formal", "stranger": "normal"},
    },
}

#: 状态不允许的表达 → 降权清单（蓝图 §08：状态约束校验）。
DEMOTE_PLAYFUL = ["活泼", "调侃", "撒娇", "嘻嘻", "哈哈哈"]

_ASSETS_OVERRIDE_RELPATH = os.path.join("data", "expression_assets.json")


def _merge(base: dict, override: dict) -> dict:
    """深合并（dict 递归合并，list/标量直接覆盖）。"""
    out = dict(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


class ExpressionAssets:
    """十要素资产容器：默认值 + 可选 JSON 覆盖（fail-open）。"""

    def __init__(self, data: dict | None = None):
        self.data = _merge(DEFAULT_ASSETS, data or {})

    # --- 载入/序列化 -------------------------------------------------------

    @classmethod
    def load(cls, path: str | None = None) -> "ExpressionAssets":
        """从可选 JSON 文件载入覆盖；路径不存在/解析失败都回落默认。"""
        try:
            if path is None:
                root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
                path = os.path.join(root, _ASSETS_OVERRIDE_RELPATH)
            if not os.path.isfile(path):
                return cls()
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
            if isinstance(data, dict):
                return cls(data)
        except Exception:
            pass
        return cls()

    def to_dict(self) -> dict:
        return json.loads(json.dumps(self.data, ensure_ascii=False))

    # --- 局部访问 -----------------------------------------------------------

    def element(self, name: str, default=None):
        return self.data.get(name, default)

    def for_relationship(self, relationship: str) -> dict:
        """当前关系档位下各要素的切片（词汇/长度/关系模式）。"""
        rel = str(relationship or "normal")
        if rel not in RELATIONSHIP_FORMALITY:
            rel = "normal"
        vocab = self.data.get("vocabulary") or {}
        lengths = self.data.get("length_pref") or {}
        modes = self.data.get("relationship_modes") or {}
        return {
            "relationship": rel,
            "vocabulary": list(vocab.get(rel) or []),
            "length": dict(lengths.get(rel) or {}),
            "mode": dict(modes.get(rel) or {}),
        }

    def __getitem__(self, item):
        return self.data[item]

    def get(self, item, default=None):
        return self.data.get(item, default)


# ---------------------------------------------------------------------------
# 状态约束（关键机制：PsycheState → 当前允许/降权的表达）
# ---------------------------------------------------------------------------

def _mood_of(psyche) -> dict:
    mood = getattr(psyche, "mood", None)
    return dict(mood) if isinstance(mood, dict) else {}


def _valence_arousal(psyche) -> tuple:
    mood = _mood_of(psyche)
    try:
        valence = float(mood.get("valence", 0.0))
    except (TypeError, ValueError):
        valence = 0.0
    try:
        arousal = float(mood.get("arousal", 0.25))
    except (TypeError, ValueError):
        arousal = 0.25
    return valence, arousal


def _trust_of(psyche, umo: str) -> float | None:
    if not umo or psyche is None:
        return None
    row = {}
    trust = getattr(psyche, "trust", None)
    if isinstance(trust, dict):
        row = trust.get(str(umo)) or {}
    if not isinstance(row, dict):
        return None
    try:
        return float(row.get("level", 0.5))
    except (TypeError, ValueError):
        return None


def effective_relationship(relationship: str, trust: float | None) -> tuple:
    """信任微调关系档位：高信任解锁亲密档，低信任拉向正式档。

    返回 (关系, 说明)；trust 为 None 时原样返回。
    """
    rel = str(relationship or "normal")
    if rel not in RELATIONSHIP_FORMALITY:
        rel = "normal"
    if trust is None:
        return rel, ""
    if trust >= 0.65 and rel in ("normal", "stranger"):
        return "intimate", "信任高（%.2f）→ 关系档按亲密处理" % trust
    if trust <= 0.35 and rel == "intimate":
        return "normal", "信任低（%.2f）→ 亲密档收敛为普通档" % trust
    return rel, ""


#: 平台/状态树里的中文关系标签 → 关系档位键（⑧ 关系差异化的入口归一）。
_RELATION_LABELS = (
    (("恋人", "亲密", "家人", "对象", "女朋友", "男朋友", "老婆", "老公"), "intimate"),
    (("陌生人", "外人", "不认识"), "stranger"),
    (("正式", "工作", "客户", "上级", "老师"), "formal"),
    (("朋友", "好友", "熟识", "同事", "同学", "群友", "普通"), "normal"),
)


def normalize_relationship(text: str) -> str:
    """把中文关系标签（恋人/熟识/陌生人…）归一成关系档位键。

    认不出 → "normal"（普通档，最保守的默认表达）。
    """
    value = str(text or "").strip()
    if not value:
        return "normal"
    if value in RELATIONSHIP_FORMALITY:
        return value
    for labels, key in _RELATION_LABELS:
        if any(label in value for label in labels):
            return key
    return "normal"


def formality_for(relationship: str, psyche=None, *, umo: str = "",
                  context: str = "", scene: str = "") -> tuple:
    """⑩ 三因子正式/非正式裁决：关系类型 × 当前状态 × 真实上下文。

    返回 (level:int 0–2, reasons:list)。level → FORMALITY_LABELS。
    """
    reasons: list = []
    trust = _trust_of(psyche, umo)
    rel, trust_note = effective_relationship(relationship, trust)
    if trust_note:
        reasons.append(trust_note)
    level = RELATIONSHIP_FORMALITY.get(rel, 1)
    reasons.append("关系=%s → 基数 %d" % (rel, level))

    # 因子二：真实上下文（信号词 + 场景）
    text = str(context or "")
    if any(word in text for word in FORMAL_CONTEXT_SIGNALS):
        level += 1
        reasons.append("上下文含正式信号 → +1")
    if any(word in text for word in INFORMAL_CONTEXT_SIGNALS):
        level -= 1
        reasons.append("上下文含非正式信号 → -1")
    if str(scene or "") in ("formal", "work"):
        level += 1
        reasons.append("场景=正式 → +1")

    # 因子三：当前状态（psyche 投影）
    valence, arousal = _valence_arousal(psyche)
    if psyche is not None and valence < VALENCE_NEGATIVE:
        level += 1
        reasons.append("心情低落（valence=%.2f）→ 正式度上调，不贫嘴" % valence)
    if psyche is not None and arousal > 0.7:
        reasons.append("唤起高（arousal=%.2f）→ 句子更短、节奏更快" % arousal)

    level = max(0, min(2, level))
    return level, reasons


def state_constraints(psyche=None, *, umo: str = "", relationship: str = "",
                      scene: str = "", context: str = "",
                      platform_hint: dict | None = None) -> dict:
    """PsycheState → 当前表达约束（蓝图 §08 关键机制）。

    psyche 为 None 时返回中性约束（source="default"），不抛异常。
    输出字段：
      formality/relationship/trust/effective_relationship,
      demote（状态不允许→降权）, allow（当前允许）,
      humor_allowed/humor_styles, length（按关系+状态微调）,
      tone_avoid（最近用过的语气，去重）, rhythm, silence_bias,
      platform（expression_styles hint 并入）, reasons（可审计）, source。
    """
    reasons: list = []
    assets = ExpressionAssets()
    trust = _trust_of(psyche, umo)
    rel, trust_note = effective_relationship(relationship, trust)
    if trust_note:
        reasons.append(trust_note)

    level, formality_reasons = formality_for(rel, psyche, umo=umo,
                                             context=context, scene=scene)
    reasons.extend(formality_reasons)

    valence, arousal = _valence_arousal(psyche)
    demote: list = []
    allow: list = []
    humor_gate = assets.get("humor", {}).get("mood_gate", {}) or {}
    humor_allowed = True
    if psyche is not None:
        if valence < VALENCE_NEGATIVE:
            demote.extend(DEMOTE_PLAYFUL)
            reasons.append("低落（valence=%.2f）→ 过度活泼类表达降权" % valence)
        if valence < float(humor_gate.get("min_valence_for_selfdep", -0.5)):
            humor_allowed = False
            reasons.append("valence 低于自嘲闸门 → 幽默关闭")
        elif valence < float(humor_gate.get("min_valence_for_playful", -0.1)):
            humor_allowed = False
            demote.append("幽默")
            reasons.append("valence 低于 playful 闸门 → 调侃类幽默降权")
        elif valence > VALENCE_POSITIVE:
            allow.extend(["轻快", "调侃", "撒娇"])
            reasons.append("心情好（valence=%.2f）→ 轻快/调侃允许" % valence)
        if valence > VALENCE_POSITIVE or abs(valence) <= VALENCE_NEGATIVE:
            allow.extend(["平叙", "观察"])
    else:
        reasons.append("无 psyche 状态 → 中性约束")

    humor_styles = list(assets.get("humor", {}).get("styles") or [])
    if psyche is not None and not humor_allowed:
        humor_styles = [s for s in humor_styles if s in ("吐槽", "冷幽默")]

    # 长度：关系基线 + 状态微调（高唤起更短、rest 高倾向短句）
    length = dict(assets.for_relationship(rel).get("length") or {})
    drives = getattr(psyche, "drives", None)
    drives = dict(drives) if isinstance(drives, dict) else {}
    if psyche is not None:
        if arousal > 0.7 and length.get("med_max"):
            length["med_max"] = max(10, int(length["med_max"] * 0.7))
            reasons.append("高唤起 → 句长上限收紧")
        try:
            rest = float(drives.get("rest", 0.0))
        except (TypeError, ValueError):
            rest = 0.0
        if rest > 0.7:
            length["short_ratio"] = min(0.6,
                                        float(length.get("short_ratio", 0.3)) + 0.15)
            reasons.append("rest 驱动高（%.2f）→ 倾向简短回复" % rest)

    # 语气去重（目标①：不每次同一语气）
    tone_avoid: list = []
    voice = getattr(psyche, "voice", None)
    if isinstance(voice, dict):
        recent = list(voice.get("styles") or [])
        tone_avoid = recent[-2:]
        if tone_avoid:
            reasons.append("最近用过语气 %s → 本轮避开" % "、".join(tone_avoid))

    # 节奏
    rhythm = "normal"
    if psyche is not None:
        if arousal > 0.7:
            rhythm = "fast"
        elif valence < VALENCE_NEGATIVE or float(drives.get("rest", 0.0)) > 0.7:
            rhythm = "slow"

    # 状态性沉默倾向（最终裁决在 silence_decision，这里只给倾向）
    silence_bias = SILENCE_REPLY
    if psyche is not None:
        if valence < -0.45 and str(scene or "") == "group" and rel != "intimate":
            silence_bias = SILENCE_SILENT
            reasons.append("很低落+群聊+非亲密 → 沉默倾向")
        elif float(drives.get("rest", 0.0)) > 0.7:
            silence_bias = SILENCE_SHORT

    platform = dict(platform_hint) if isinstance(platform_hint, dict) else {}
    if platform:
        reasons.append("平台 expression hint 并入（warmth=%s pacing=%s）" % (
            platform.get("warmth", "?"), platform.get("pacing", "?")))

    return {
        "formality": FORMALITY_LABELS[level],
        "formality_level": level,
        "relationship": rel,
        "trust": trust,
        "valence": round(valence, 3),
        "arousal": round(arousal, 3),
        "demote": demote,
        "allow": allow,
        "humor_allowed": humor_allowed,
        "humor_styles": humor_styles,
        "length": length,
        "tone_avoid": tone_avoid,
        "rhythm": rhythm,
        "silence_bias": silence_bias,
        "platform": platform,
        "reasons": reasons,
        "source": "psyche" if psyche is not None else "default",
    }


# ---------------------------------------------------------------------------
# ⑨ 沉默策略（场景×关系×状态）
# ---------------------------------------------------------------------------

def silence_decision(assets: ExpressionAssets | dict | None = None, *,
                     scene: str = "", relationship: str = "",
                     psyche=None, asked: bool = False,
                     no_new_info: bool = False, answered: bool = False,
                     late_night: bool = False,
                     topic_closed: bool = False) -> tuple:
    """沉默/简短/回复裁决。返回 ``(decision, reason)``。

    优先级：被点名必回 > 无新信息沉默 > 深夜低精力沉默 >
    低落群聊沉默 > 简短优先 > 默认回复。
    """
    if assets is None:
        assets = ExpressionAssets()
    if isinstance(assets, dict):
        assets = ExpressionAssets(assets)
    rel = str(relationship or "normal")
    valence, _ = _valence_arousal(psyche)
    drives = getattr(psyche, "drives", None)
    drives = dict(drives) if isinstance(drives, dict) else {}
    try:
        rest = float(drives.get("rest", 0.0))
    except (TypeError, ValueError):
        rest = 0.0

    # 1) 被直接问到/对方倾诉 → 必回（always_reply）
    if asked:
        return SILENCE_REPLY, "被直接问到/对方在等 → 必回"
    # 2) 群聊无新信息/已有人回答 → 沉默好过烂话
    if (no_new_info or answered) and str(scene or "") == "group":
        return SILENCE_SILENT, "群聊无新信息/已有人回答 → 沉默好过烂话"
    # 3) 深夜 + 低精力 + 非亲密 → 不打扰
    if late_night and rest > 0.6 and rel not in ("intimate",):
        return SILENCE_SILENT, "深夜低精力（rest=%.2f）+ 非亲密 → 沉默" % rest
    # 4) 很低落 + 群聊 + 非亲密 → 允许不说话
    if psyche is not None and valence < -0.45 and str(scene or "") == "group" \
            and rel != "intimate":
        return SILENCE_SILENT, "情绪低落（valence=%.2f）→ 群聊里可以不说" % valence
    # 5) 简短优先：话题闭合/低精力/普通群聊闲聊
    if topic_closed:
        return SILENCE_SHORT, "话题已闭合 → 简短收尾即可"
    if rest > 0.7:
        return SILENCE_SHORT, "精力低（rest=%.2f）→ 简短回复" % rest
    if str(scene or "") == "group" and rel in ("normal", "stranger"):
        return SILENCE_SHORT, "群聊普通关系闲聊 → 简短即可"
    # 6) 默认回复
    return SILENCE_REPLY, "默认回复"


# ---------------------------------------------------------------------------
# 表达-状态一致性校验用的文本特征（T29 的本地特征侧）
# ---------------------------------------------------------------------------

_PLAYFUL_RE = re.compile(r"嘻嘻|嘿嘿|嘤嘤|呜呜|啾咪|么么|贴贴|抱抱")
_HA_RE = re.compile(r"哈")


def liveliness_score(text: str) -> tuple:
    """「过度活泼」特征打分（供一致性校验）。返回 (score, 命中项)。

    命中项：哈哈哈×2+、感叹号×2+、波浪号、卖萌词、语气堆叠。
    """
    value = str(text or "")
    score = 0
    hits: list = []
    if len(_HA_RE.findall(value)) >= 3 or "哈哈哈" in value:
        score += 1
        hits.append("哈哈哈")
    if value.count("！") + value.count("!") >= 2:
        score += 1
        hits.append("多感叹号")
    if "~" in value or "～" in value:
        score += 1
        hits.append("波浪号")
    if _PLAYFUL_RE.search(value):
        score += 1
        hits.append("卖萌词")
    return score, hits


# ---------------------------------------------------------------------------
# ExpressionGate：宿主入口（fail-open）
# ---------------------------------------------------------------------------

class ExpressionGate:
    """表达系统统一入口：资产 + PsycheState 约束 + 沉默策略 + 一致性校验。

    engine 为 PsycheEngine（或任何带 .state 的对象）；没有 engine 时
    所有方法降级为「无状态约束」，绝不阻断回复。
    """

    def __init__(self, engine=None, assets: ExpressionAssets | dict | None = None,
                 *, logger=None):
        self.engine = engine
        if assets is None:
            assets = ExpressionAssets.load()
        elif not isinstance(assets, ExpressionAssets):
            assets = ExpressionAssets(assets)
        self.assets = assets
        self.logger = logger
        self._last_formality: dict = {}

    # --- 状态访问 -----------------------------------------------------------

    @property
    def state(self):
        engine = self.engine
        if engine is None:
            return None
        state = getattr(engine, "state", None)
        if state is None and isinstance(engine, dict):
            state = engine.get("state")
        return state

    def _log(self, msg: str) -> None:
        if not self.logger:
            return
        try:
            self.logger.debug(msg)
        except Exception:
            pass

    # --- 约束与注入段 ---------------------------------------------------------

    def constraints(self, umo: str = "", relationship: str = "",
                    scene: str = "", context: str = "",
                    platform_hint: dict | None = None) -> dict:
        """当前表达约束（PsycheState 投影）。任何异常 → 中性约束。"""
        try:
            return state_constraints(self.state, umo=umo,
                                     relationship=relationship, scene=scene,
                                     context=context,
                                     platform_hint=platform_hint)
        except Exception as exc:  # fail-open
            self._log("[expression] 约束计算失败，降级中性: %s" % exc)
            return state_constraints(None)

    def directives(self, umo: str = "", relationship: str = "",
                   scene: str = "", context: str = "",
                   platform_hint: dict | None = None) -> str:
        """渲染本轮注入段：十要素资产 × 当前状态约束。

        每轮从**当前** PsycheState 重建（状态是源，prompt 是投影），
        不是每轮重新生成一套标准答案。无资产/异常 → 空串（不注入）。
        """
        try:
            cons = self.constraints(umo=umo, relationship=relationship,
                                    scene=scene, context=context,
                                    platform_hint=platform_hint)
            section = self._render(cons)
            shift = self.observe_formality(umo, cons.get("formality_level", 1))
            if shift:
                self._log("[expression] %s: 档位变化 → %s" % (shift, cons.get("formality")))
            return section
        except Exception as exc:  # fail-open
            self._log("[expression] 注入段渲染失败: %s" % exc)
            return ""

    def _render(self, cons: dict) -> str:
        """优先用 style_refine 的渲染器；不可用时退回内置紧凑版。"""
        try:
            from . import style_refine as _sr
            return _sr.build_expression_section(self.assets.data, cons)
        except Exception:
            pass
        try:
            import style_refine as _sr  # type: ignore  # 平铺导入场景
            return _sr.build_expression_section(self.assets.data, cons)
        except Exception:
            return _fallback_render(self.assets.data, cons)

    # --- 一致性校验（T29） ------------------------------------------------------

    def check(self, text: str, umo: str = "", scene: str = "",
              context: str = "", relationship: str = "") -> dict:
        """表达-状态一致性校验：状态不允许的表达 → demote（降权，不改写）。

        返回 {"verdict": "ok"|"demote", "issues": [...], "score": int,
        "constraints": {...}}。verdict=demote 时宿主应降权处理
        （换更贴合状态的语气重生成/降调），本方法不改文本。
        """
        cons = self.constraints(umo=umo, scene=scene, context=context,
                                relationship=relationship)
        score, hits = liveliness_score(text)
        issues: list = []
        demote = list(cons.get("demote") or [])
        if score >= 2 and any(word in demote for word in
                              ("活泼", "调侃", "撒娇", "嘻嘻", "哈哈哈")):
            issues.append("状态低落但表达过度活泼（%s）→ 降权" % "、".join(hits))
        if score >= 2 and not cons.get("humor_allowed", True) and \
                any(word in ("幽默",) for word in demote):
            issues.append("状态不允许幽默但文本在耍宝 → 降权")
        verdict = "demote" if issues else "ok"
        return {"verdict": verdict, "issues": issues, "score": score,
                "hits": hits, "constraints": cons}

    # --- 沉默策略（⑨） ----------------------------------------------------------

    def silence(self, umo: str = "", relationship: str = "", scene: str = "",
                asked: bool = False, no_new_info: bool = False,
                answered: bool = False, late_night: bool = False,
                topic_closed: bool = False) -> dict:
        """沉默/简短/回复裁决。返回 {"decision","reason","event"}。

        decision=silent 时 event=SilenceChosen（蓝图 §08），宿主记录。
        """
        try:
            decision, reason = silence_decision(
                self.assets, scene=scene, relationship=relationship,
                psyche=self.state, asked=asked, no_new_info=no_new_info,
                answered=answered, late_night=late_night,
                topic_closed=topic_closed)
            event = EVENT_SILENCE_CHOSEN if decision == SILENCE_SILENT else None
            return {"decision": decision, "reason": reason, "event": event}
        except Exception as exc:  # fail-open：异常时不拦回复
            self._log("[expression] 沉默裁决失败，默认回复: %s" % exc)
            return {"decision": SILENCE_REPLY, "reason": "裁决异常，默认回复",
                    "event": None}

    # --- 回写闭环（语气不重样） ----------------------------------------------------

    def note_sent(self, text: str = "", umo: str = "", style: str = "") -> None:
        """她说话后回写：把语气记进 psyche.voice.styles（闭环）。"""
        try:
            engine = self.engine
            if engine is not None and hasattr(engine, "absorb"):
                engine.absorb("bot_message", umo=umo, text=text, style=style)
                return
            state = self.state
            if state is not None and style and hasattr(state, "note_style"):
                state.note_style(style)
        except Exception as exc:
            self._log("[expression] 回写语气失败: %s" % exc)

    # --- 档位变化事件 ---------------------------------------------------------------

    def observe_formality(self, umo: str, level: int) -> str | None:
        """档位变化 → StyleShift 事件标记（蓝图 §08）。"""
        key = str(umo or "")
        prev = self._last_formality.get(key)
        self._last_formality[key] = int(level)
        if prev is not None and int(prev) != int(level):
            return EVENT_STYLE_SHIFT
        return None


# ---------------------------------------------------------------------------
# 内置紧凑渲染（style_refine 不可用时的退路）
# ---------------------------------------------------------------------------

def _fallback_render(assets: dict, cons: dict) -> str:
    lines = ["【表达资产与当前状态（08 表达系统）】"]
    habits = assets.get("language_habits") or {}
    if habits.get("particles"):
        lines.append("- 语气词（句尾优先）：" + "、".join(habits["particles"]))
    catch = assets.get("catchphrases") or []
    if catch:
        lines.append("- 口头禅：" + "、".join(
            str(c.get("word", "")) for c in catch if isinstance(c, dict)))
    length = cons.get("length") or {}
    if length:
        lines.append("- 句长：短占比≈%s，中句≤%s字，长句≤%s字" % (
            length.get("short_ratio", "?"), length.get("med_max", "?"),
            length.get("long_max", "?")))
    lines.append("- 当前正式度：%s（关系=%s）" % (
        cons.get("formality", "normal"), cons.get("relationship", "?")))
    demote = cons.get("demote") or []
    if demote:
        lines.append("- 状态降权（本轮别用）：" + "、".join(demote))
    avoid = cons.get("tone_avoid") or []
    if avoid:
        lines.append("- 最近用过的语气（避开）：" + "、".join(avoid))
    if not cons.get("humor_allowed", True):
        lines.append("- 本轮不适合幽默")
    return "\n".join(lines) + "\n"


__all__ = [
    "DEFAULT_ASSETS", "ExpressionAssets", "ExpressionGate",
    "state_constraints", "silence_decision", "formality_for",
    "effective_relationship", "normalize_relationship", "liveliness_score",
    "RELATIONSHIP_FORMALITY", "FORMALITY_LABELS",
    "SILENCE_REPLY", "SILENCE_SHORT", "SILENCE_SILENT",
    "EVENT_STYLE_SHIFT", "EVENT_SILENCE_CHOSEN",
]