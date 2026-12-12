# -*- coding: utf-8 -*-
"""03 心理 · 统一门面（PsychologyFacade，2026-12-07，蓝图 B1 系统 03）。

为什么要有这个模块
------------------
心理状态现在散在三处：AMSM（``mental_state.py``，八离散情绪 + inner 九维
+ 辅助轴 + 六驱动力）、psyche（``psyche/``，mood/drives/trust/judgments
六层）、还有一批「非一等公民」的维度（欲望/安全感/自尊/好奇）埋在
axes/inner/drives 里没人当它们是一根轴。调用方想读「她此刻全部心理状态」
得摸三个模块；想写一个事件得知道该喂哪套。

门面把这两套（加派生投影）收成一个 API：

- **一个入口读**：:meth:`PsychologyFacade.read` —— 十状态一屏全览，
  每个维度给结论词（不是裸数字）+ 数值 + 来源 + 是否派生；
- **一个入口写**：:meth:`PsychologyFacade.apply`（事件）/
  :meth:`PsychologyFacade.bump`（维度增减）/ :meth:`PsychologyFacade.tick`；
- **状态影响反应**：:meth:`PsychologyFacade.react` —— 同一外部事件 ×
  不同内部状态 → 不同反应。心情差时负面事件被放大（mood-congruent）、
  压力大/安全感低时威胁反应增强、信任低时关系事件更痛（失望更深）。
  增益全部来自当前状态（:func:`modulation`），可单测、可解释。

不建第二套数值仓库
------------------
情绪/心境/动机/压力/安全感/信任/精力仍以 AMSM inner/axes 与 psyche
为唯一真源，门面只做路由、投影与调制；欲望/自尊/好奇是**派生维度**
（读时从真源现算，:func:`derive_desire` 等纯函数），写入门面会路由回
它们的底层真源（见 ``WRITE_ROUTES`` 注释），不另存数值。

事件快照随事件落盘
------------------
蓝图 03 要求「内部状态快照随事件一起落盘」：每次 :meth:`apply` 把
「事件 + 事件前的状态摘要 + 本次反应」记进环形缓冲（:attr:`recent_events`），
可由注入的 saver 落 kv（``from_plugin`` 自动接 amo_db）。

fail-open
---------
AMSM 或 psyche 任一缺席（未初始化/开关关闭/导入失败）都只降级对应
来源，门面本身不炸：读到的维度标 ``available: False``，写跳过缺席方。

对外接口（与蓝图 03 对齐）
--------------------------
    f = PsychologyFacade(ms=..., engine=..., saver=..., loader=...)
    f.read()                 # 十状态统一视图（结论制）
    f.internal()             # 完整内部状态投影（GET /v1/psychology/internal）
    f.expression_hint()      # 内外分离的表达提示（GET /v1/psychology/expression_hint，
                             #   键契约沿用 persona_client.NEUTRAL_EXPRESSION_HINT）
    f.react("被凶")           # 纯计算：状态影响下的反应（不写）
    f.apply("被凶", weight=1.2, umo="u1")   # 反应 + 写 AMSM/psyche + 事件快照
    f.bump("stress", 0.1)    # 维度级写入（自动路由到真源）
    f.satisfy("connection", 0.2)  # 动机被满足
    f.tick()                 # 推进两套状态机（惰性衰减）
"""

from __future__ import annotations

import json
import time

try:  # AstrBot 的 logger；纯模块测试时退回标准 logging
    from astrbot.api import logger  # type: ignore
except Exception:  # pragma: no cover
    import logging

    logger = logging.getLogger("amo.psychology")

# 评价层/迁移层/AMSM 常量：包内相对导入，独立加载（测试/脚本）时退回绝对导入。
try:  # pragma: no cover - 导入路径取决于加载方式
    from .. import inner_state_events as _EVENTS
    from .. import inner_state_transition as _TRANSITION
    from .. import mental_state as _MS
except Exception:  # pragma: no cover
    try:
        import inner_state_events as _EVENTS  # type: ignore
        import inner_state_transition as _TRANSITION  # type: ignore
        import mental_state as _MS  # type: ignore
    except Exception:  # pragma: no cover
        _EVENTS = None  # type: ignore
        _TRANSITION = None  # type: ignore
        _MS = None  # type: ignore

#: 事件快照落盘 key（from_plugin 接 amo_db 时使用）。
PSYCH_EVENTS_KEY = "amo_psych_events_v1"

#: 快照环形缓冲上限。
MAX_SNAPSHOTS = 40

#: 十状态（蓝图 03：情绪/心境/动机/欲望/压力/安全感/信任/自尊/精力/好奇心）。
DIMENSIONS = (
    "emotion", "mood", "motivation", "desire", "stress",
    "security", "trust", "self_worth", "energy", "curiosity",
)

# AMSM 辅助轴（bump 路由表：维度名 → AMSM axes/inner 名）
_AMSM_AXIS_DIMS = {
    "stress": "stress", "tension": "tension", "energy": "energy",
    "hunger": "hunger", "fatigue": "fatigue", "sleepiness": "sleepiness",
    "trust": "trust",
}
# inner 九维（与 AMSM INNER_DIMS 同名；security 在 AMSM 里同时是轴与驱动力，
# bump("security") 一律走 inner.security——「想确认你还在」的冲动走
# bump_drive("security")，两者语义不同，门面按维度名消歧。）
_AMSM_INNER_DIMS = {
    "pleasure", "arousal", "security", "certainty", "autonomy",
    "agency", "affiliation", "attachment", "exploration",
}
_AMSM_DRIVE_DIMS = {
    "curiosity", "proximity", "security", "acquisition", "avoidance", "expression",
}
#: psyche 动机（与 AMSM 驱动力是两套：psyche 是长期人格动机）
PSYCHE_DRIVES = ("connection", "novelty", "order", "rest")

#: psyche 动机的中文（摘要用；AMSM 驱动力中文复用 mental_state.DRIVE_WORDS）
_PSYCHE_DRIVE_WORDS = {
    "connection": "想有人陪", "novelty": "想见点新的",
    "order": "想事情按安排来", "rest": "想好好歇歇",
    "expression": "想被听进去",
}

#: 行为倾向标签（react 输出）
TENDENCIES = {
    "approach": "想靠近",
    "explode": "想顶回去",
    "avoid": "想躲一会儿",
    "withdraw": "想退开一点",
    "repair": "想补一补",
    "exhausted": "只想安静待着",
    "settle": "缓一缓再说",
}

# 安静态参考点（与 AMSM _REST_AXES / psyche MOOD_BASELINE 一致）
_REST_PLEASURE = 0.55
_REST_AROUSAL = 0.32
_REST_STRESS = 0.25
_REST_SECURITY = 0.60
_REST_TRUST = 0.55
_REST_ENERGY = 0.60

#: 各维度的结论词分档（阈值升序：value < 阈值 → 标签）。
#: 蓝图验收「心理维度不再是裸数字」：read() 永远先给结论词。
_LABEL_BANDS = {
    "stress": ((0.30, "还挺放松"), (0.45, "有点压力"), (0.60, "感到压力"),
               (0.75, "压力很大"), (1.01, "心里堵")),
    "security": ((-0.01, "很不安"), (0.40, "有点不安"), (0.55, "还算安稳"),
                 (0.70, "很安心"), (1.01, "很安心")),
    "energy": ((0.35, "有点撑不住"), (0.50, "一般"), (0.70, "精力足"),
               (1.01, "精力足")),
    "trust": ((0.40, "还戒备着"), (0.55, "将信将疑"), (0.70, "挺信任"),
              (1.01, "很信任")),
    "self_worth": ((0.35, "有点自我怀疑"), (0.50, "还接纳自己"),
                   (0.65, "知道自己值"), (1.01, "知道自己值")),
    "curiosity": ((0.35, "不算好奇"), (0.50, "有点好奇"), (0.65, "很好奇"),
                  (1.01, "很好奇")),
    "desire": ((0.30, "没什么特别想要的"), (0.50, "有点想要"),
               (0.65, "很想要"), (1.01, "很想要")),
    "mood": ((-0.35, "很丧"), (-0.12, "有点低落"), (0.12, "平平的"),
             (0.35, "有点开心"), (1.01, "眉眼都是亮的")),
}


def _log_global(level, msg):
    try:
        getattr(logger, level, logger.debug)(msg)
    except Exception:
        pass


def _clamp(value, lo=0.0, hi=1.0):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return lo
    if v != v or v in (float("inf"), float("-inf")):
        return lo
    return lo if v < lo else (hi if v > hi else v)


def _label(bands, value):
    for threshold, word in bands:
        if value < threshold:
            return word
    return bands[-1][1]


def _band(value, dim):
    return _label(_LABEL_BANDS[dim], float(value))


# ---------------------------------------------------------------------------
# 内部状态上下文（调制与派生的唯一输入）
# ---------------------------------------------------------------------------

def build_context(facade, now):
    """把 AMSM + psyche 的当前值收成一个只读上下文（调制/派生/反应都吃它）。

    缺席来源用安静态参考点补齐，并如实标注 available——门面不造数，
    缺什么就明说缺什么。
    """
    ms = facade.ms
    engine = facade.engine
    ctx = {
        "at": float(now),
        "amsm": ms is not None,
        "psyche": engine is not None,
        # 离散情绪（AMSM）
        "emotion_state": "", "emotion_intensity": 0.0, "emotion_trend": 0,
        # 九维（AMSM inner，唯一真源）
        "inner": {},
        # 辅助轴（AMSM）
        "stress": _REST_STRESS, "tension": 0.20, "energy": _REST_ENERGY,
        "hunger": 0.35, "fatigue": 0.30, "sleepiness": 0.25,
        # 心境（psyche mood valence 为 -1..1；AMSM 在场时用愉悦度折算，
        # 缺席时用安静态 0 → 中性）
        "mood_valence": 0.0, "mood_arousal": 0.25, "mood_dominant": "",
        # 驱动力
        "amsm_drives": {}, "psyche_drives": {},
        # 关系/信任
        "trust": _REST_TRUST, "trust_by_target": {},
        # 自我认知材料
        "lesson_count": 0,
        "signature": "",
    }
    if ms is not None:
        try:
            data = ms.data or {}
            emo = data.get("emotion") or {}
            ctx["emotion_state"] = str(emo.get("state") or "")
            ctx["emotion_intensity"] = _clamp(emo.get("intensity", 0.0))
            ctx["emotion_trend"] = int(emo.get("trend") or 0)
            ctx["inner"] = {k: float(v) for k, v in (data.get("inner") or {}).items()}
            axes = data.get("axes") or {}
            for name in ("stress", "tension", "energy", "hunger", "fatigue",
                         "sleepiness", "trust"):
                if name in axes:
                    ctx[name] = _clamp(axes.get(name))
            ctx["amsm_drives"] = {k: float(v) for k, v in (data.get("drives") or {}).items()}
            pleasure = ctx["inner"].get("pleasure", _REST_PLEASURE)
            # 愉悦度 0..1 → 心境 -1..1（以安静态为中性点）
            ctx["mood_valence"] = _clamp((pleasure - _REST_PLEASURE) / 0.45, -1.0, 1.0)
            try:
                ctx["signature"] = ms.signature()
            except Exception:
                ctx["signature"] = ""
        except Exception:
            pass
    if engine is not None:
        try:
            st = engine.state
            ctx["mood_valence"] = _clamp(st.mood.get("valence", 0.0), -1.0, 1.0)
            ctx["mood_arousal"] = _clamp(st.mood.get("arousal", 0.25))
            ctx["mood_dominant"] = str(st.mood.get("dominant") or "")
            ctx["psyche_drives"] = {k: float(v) for k, v in (st.drives or {}).items()}
            ctx["trust_by_target"] = {
                k: _clamp(float((v or {}).get("level", 0.5)))
                for k, v in (st.trust or {}).items()
            }
            ctx["lesson_count"] = len(st.lessons or [])
            if ctx["trust_by_target"]:
                avg = sum(ctx["trust_by_target"].values()) / len(ctx["trust_by_target"])
                if ctx["amsm"]:
                    # 全局信任 = AMSM 轴与 psyche 对象信任的折中（两边都只在
                    # 各自真源里读，门面不存新数）
                    ctx["trust"] = _clamp(0.5 * ctx["trust"] + 0.5 * avg)
                else:
                    ctx["trust"] = _clamp(avg)
        except Exception:
            pass
    if "arousal" in ctx["inner"]:
        ctx["arousal"] = _clamp(ctx["inner"]["arousal"])
    else:
        ctx["arousal"] = _REST_AROUSAL
    ctx["security"] = _clamp(ctx["inner"].get("security", _REST_SECURITY))
    return ctx


# ---------------------------------------------------------------------------
# 状态 → 增益（「状态影响反应」的纯函数部分）
# ---------------------------------------------------------------------------

def modulation(ctx):
    """当前内部状态 → 各评价维度的增益系数。

    - 压力大 / 安全感低 → 威胁反应增强（惊弓之鸟）
    - 信任低           → 关系负面事件更痛（失望更深）
    - 心境差           → 负面事件放大、正面事件钝化（mood-congruent，
                         对应 psyche couplings.mood_stance_bias 的方向）
    - 激活高           → 整体反应更强
    全部 ≥1 或围绕 1 的微调；无状态时全为 1（同一事件同一反应）。
    """
    stress = _clamp(ctx.get("stress", _REST_STRESS))
    security = _clamp(ctx.get("security", _REST_SECURITY))
    trust = _clamp(ctx.get("trust", _REST_TRUST))
    mv = _clamp(ctx.get("mood_valence", 0.0), -1.0, 1.0)
    arousal = _clamp(ctx.get("arousal", _REST_AROUSAL))
    bad_mood = max(0.0, -mv)
    return {
        "threat": 1.0 + 0.50 * stress + 0.40 * max(0.0, 0.60 - security),
        "relationship": 1.0 + 0.50 * max(0.0, 0.55 - trust),
        "relationship_pos": 1.0 + 0.30 * max(0.0, trust - 0.55),
        "negative": 1.0 + 0.30 * bad_mood,
        "positive": 1.0 - 0.30 * bad_mood,
        "activated": 1.0 + 0.25 * max(0.0, arousal - _REST_AROUSAL),
    }


def scale_appraisal(appraisal, mod):
    """评价向量 × 状态增益 → 调制后的评价（蓝图：同一事件 × 不同状态）。"""
    out = dict(appraisal or {})
    val = float(out.get("valence", 0.0))
    out["valence"] = (val * mod["negative"] if val < 0 else val * mod["positive"])
    for key in ("threat", "uncertainty", "goal_block", "control", "value_violation"):
        out[key] = float(out.get(key, 0.0)) * mod["threat"] * mod["activated"]
    rel = float(out.get("relationship", 0.0))
    out["relationship"] = rel * (mod["relationship"] if rel < 0
                                 else mod["relationship_pos"])
    return out


def anger_sources(appraisal, ctx):
    """愤怒的四条来源（蓝图：愤怒可来自被冒犯/不公平/失望/长期压力）。

    用**基础评价**（未经状态调制）归因，再用状态上下文放大：
    - offense       被冒犯：价值被冒犯（value_violation）
    - unfairness    不公平：被安排/被控制 + 目标受阻
    - disappointment 失望：关系疏远 × 信任越低越失望
    - chronic       长期压力：压力轴高于安静点 + 情绪趋势向下
    """
    appr = appraisal or {}
    trust = _clamp(ctx.get("trust", _REST_TRUST))
    stress = _clamp(ctx.get("stress", _REST_STRESS))
    trend = int(ctx.get("emotion_trend", 0))
    chronic = max(0.0, stress - 0.45) * 1.2 + (0.10 if trend < 0 else 0.0)
    sources = {
        "offense": max(0.0, float(appr.get("value_violation", 0.0))),
        "unfairness": (0.6 * max(0.0, float(appr.get("control", 0.0)))
                       + 0.4 * max(0.0, float(appr.get("goal_block", 0.0)))),
        "disappointment": (max(0.0, -float(appr.get("relationship", 0.0)))
                           * (1.5 - trust)),
        "chronic": chronic,
    }
    dominant = max(sources, key=lambda k: sources[k]) if any(sources.values()) else ""
    out = dict(sources)
    out["dominant"] = dominant if (dominant and sources[dominant] > 0.05) else ""
    return out


def _predict_emotion(appraisal, ctx, mod=None):
    """事件（调制后）→ 预测落点（AMSM 八态之一）+ 状态影响的原因。"""
    a = appraisal or {}
    v = float(a.get("valence", 0.0))
    threat = float(a.get("threat", 0.0))
    unc = float(a.get("uncertainty", 0.0))
    rel = float(a.get("relationship", 0.0))
    vv = float(a.get("value_violation", 0.0))
    arousal = _clamp(ctx.get("arousal", _REST_AROUSAL))
    state, reason = "平静", "中性事件，状态没有明显放大"
    if v <= -0.12:
        if vv >= 0.22 and threat >= 0.30:
            state, reason = "烦躁", "价值被冒犯 + 威胁感"
        elif unc >= 0.28:
            state, reason = "紧张", "情况不明，拿不准"
        elif rel <= -0.25:
            state, reason = "低落", "关系冷了下去"
        elif threat >= 0.30:
            state, reason = "紧张", "感到威胁"
        else:
            state, reason = "低落", "心里不痛快"
    elif v >= 0.12:
        if arousal >= 0.45:
            state, reason = "兴奋", "激活度高，整个人活泛起来"
        else:
            state, reason = "愉悦", "事情是好的"
    if mod and mod.get("threat", 1.0) > 1.05:
        reason += "；压力/低安全感把威胁放大了 ×%.2f" % mod["threat"]
    if mod and mod.get("negative", 1.0) > 1.05:
        reason += "；心境差，负面被放大 ×%.2f" % mod["negative"]
    if mod and mod.get("positive", 1.0) < 0.95:
        reason += "；心境差，好的事件也钝化了 ×%.2f" % mod["positive"]
    return {"state": state, "reason": reason}


def _tendency(appraisal_scaled, anger, ctx):
    """状态 + 评价 → 行为倾向（approach/explode/avoid/withdraw/repair/...）。"""
    a = appraisal_scaled or {}
    v = float(a.get("valence", 0.0))
    threat = float(a.get("threat", 0.0))
    rel = float(a.get("relationship", 0.0))
    trust = _clamp(ctx.get("trust", _REST_TRUST))
    dom = anger.get("dominant") or ""
    if v >= 0.25:
        key = "approach"
    elif threat >= 0.35:
        key = "explode" if dom in ("offense", "unfairness") else "avoid"
    elif rel <= -0.30:
        key = "withdraw" if trust < 0.45 else "repair"
    elif float(anger.get("chronic", 0.0)) >= 0.35:
        key = "exhausted"
    elif float(anger.get("disappointment", 0.0)) >= 0.30:
        key = "withdraw"
    else:
        key = "settle"
    return {"key": key, "label": TENDENCIES.get(key, key)}


# ---------------------------------------------------------------------------
# 派生维度（欲望/自尊/好奇：读时现算，不是第二套仓库）
# ---------------------------------------------------------------------------

def derive_desire(ctx):
    """欲望 = 「想要」的强度：未满足动机压力（psyche）+ AMSM 强驱动。

    psyche 动机超过 0.6 开始积压（couplings.drive_pressure 同口径）；
    AMSM 驱动 ≥0.55 算「想要」。取最强的一股作为当前欲望对象。
    """
    best_level, best_object = 0.0, ""
    for name, level in (ctx.get("psyche_drives") or {}).items():
        pressure = max(0.0, float(level) - 0.6) / 0.4
        if pressure > best_level:
            best_level = pressure
            best_object = _PSYCHE_DRIVE_WORDS.get(name, name)
    for name, level in (ctx.get("amsm_drives") or {}).items():
        level = float(level)
        if level >= 0.55:
            pressure = (level - 0.55) / 0.45 * 0.9
            if pressure > best_level:
                best_level = pressure
                words = ""
                if _MS is not None:
                    words = (_MS.DRIVE_WORDS or {}).get(name, "")
                best_object = words or _PSYCHE_DRIVE_WORDS.get(name, name)
    if not ctx.get("amsm") and not ctx.get("psyche"):
        return {"available": False, "level": 0.0, "object": "", "label": "未知",
                "source": "derived", "derived": True, "from": []}
    level = _clamp(best_level)
    return {
        "available": True, "level": round(level, 3), "object": best_object,
        "label": _band(level, "desire") + ("（%s）" % best_object if best_object else ""),
        "source": "derived", "derived": True,
        "from": ["psyche.drives.*", "amsm.drives.*"],
    }


def derive_self_worth(ctx):
    """自尊 = 掌控/自主/确定/愉悦 的加权底盘 − 教训折损。

    现有系统里自尊不是一等公民：这里用 inner 的 agency/autonomy/certainty/
    pleasure 合成（自我认知材料），psyche 的 lessons（犯错教训）做折损。
    纯投影：AMSM 缺席时不可用，不猜数。
    """
    if not ctx.get("amsm"):
        return {"available": False, "level": 0.0, "label": "未知",
                "source": "derived", "derived": True, "from": []}
    inner = ctx.get("inner") or {}
    base = (0.35 * float(inner.get("agency", 0.58))
            + 0.25 * float(inner.get("autonomy", 0.58))
            + 0.20 * float(inner.get("certainty", 0.60))
            + 0.20 * float(inner.get("pleasure", 0.55)))
    penalty = 0.04 * min(int(ctx.get("lesson_count", 0)), 4)
    level = _clamp(base - penalty)
    return {
        "available": True, "level": round(level, 3), "label": _band(level, "self_worth"),
        "source": "derived", "derived": True,
        "from": ["inner.agency", "inner.autonomy", "inner.certainty",
                 "inner.pleasure", "psyche.lessons"],
    }


def derive_curiosity(ctx):
    """好奇心 = AMSM 探索驱动 × 0.6 + inner.exploration × 0.4。"""
    if not ctx.get("amsm"):
        return {"available": False, "level": 0.0, "label": "未知",
                "source": "derived", "derived": True, "from": []}
    drives = ctx.get("amsm_drives") or {}
    inner = ctx.get("inner") or {}
    level = _clamp(0.6 * float(drives.get("curiosity", 0.30))
                   + 0.4 * float(inner.get("exploration", 0.50)))
    return {
        "available": True, "level": round(level, 3), "label": _band(level, "curiosity"),
        "source": "derived", "derived": True,
        "from": ["amsm.drives.curiosity", "inner.exploration"],
    }


# ---------------------------------------------------------------------------
# 门面本体
# ---------------------------------------------------------------------------

class PsychologyFacade:
    """心理统一门面：一个入口读全部心理状态，一个入口写/更新。

    参数全部注入（AMSM 实例 / psyche 引擎 / 时钟 / 日志 / 快照落盘），
    不依赖 AstrBot 运行时，可独立单测；``from_plugin`` 负责接 live 实例。
    """

    def __init__(self, ms=None, engine=None, *, clock=None, logger_obj=None,
                 saver=None, loader=None):
        self.ms = ms                    # mental_state.MentalState 或 None
        self.engine = engine            # psyche.PsycheEngine 或 None
        self._clock = clock or time.time
        self._logger = logger_obj if logger_obj is not None else logger
        self._saver = saver
        self._loader = loader
        self._snapshots = []
        self._load_snapshots()

    # --- 属性 -------------------------------------------------------------

    @property
    def has_amsm(self):
        return self.ms is not None

    @property
    def has_psyche(self):
        return self.engine is not None

    # --- 与 live 插件接线 ----------------------------------------------------

    @classmethod
    def from_plugin(cls, plugin):
        """绑定 live 实例：AMSM 走 human_state.mental()，psyche 走 plugin.amo_psyche。"""
        ms = None
        try:
            hs = getattr(plugin, "state", None)
            if hs is not None and callable(getattr(hs, "mental", None)):
                ms = hs.mental()
        except Exception as exc:
            _log_global("debug", "[psych] AMSM 绑定失败（门面降级）: %s" % exc)
            ms = None
        engine = getattr(plugin, "amo_psyche", None)
        db = getattr(plugin, "db", None)
        saver = loader = None
        if db is not None and callable(getattr(db, "kv_set", None)):
            def saver(data, _db=db):
                return _db.kv_set(PSYCH_EVENTS_KEY, data)
            if callable(getattr(db, "kv_get", None)):
                def loader(_db=db):
                    return _db.kv_get(PSYCH_EVENTS_KEY)
        return cls(ms=ms, engine=engine, clock=time.time, logger_obj=logger,
                   saver=saver, loader=loader)

    def _log(self, level, msg):
        # 实例级日志（from_plugin 注入的 logger 优先）
        try:
            target = self._logger or logger
            getattr(target, level, target.debug)(msg)
        except Exception:
            pass

    # --- 事件快照（内部状态快照随事件落盘，蓝图 03） --------------------------

    def _load_snapshots(self):
        if self._loader is None:
            return
        try:
            raw = self._loader()
        except Exception as exc:
            self._log("debug", "[psych] 事件快照读取失败: %s" % exc)
            return
        if not raw:
            return
        try:
            data = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
            events = (data or {}).get("events") if isinstance(data, dict) else None
            if isinstance(events, list):
                self._snapshots = events[-MAX_SNAPSHOTS:]
        except Exception:
            pass

    def _persist_snapshots(self):
        if self._saver is None or not self._snapshots:
            return
        try:
            self._saver(json.dumps({"schema": 1, "events": self._snapshots[-MAX_SNAPSHOTS:]},
                                   ensure_ascii=False))
        except Exception as exc:
            self._log("debug", "[psych] 事件快照落盘失败: %s" % exc)

    def recent_events(self, limit=10):
        """最近的事件快照（事件 + 事前状态摘要 + 反应）。"""
        return list(self._snapshots[-int(limit):])

    # --- 读入口：一个入口读全部心理状态 ---------------------------------------

    def read(self, now=None):
        """十状态统一视图。每个维度：结论词（不是裸数字）+ 数值 + 来源 + 派生标记。"""
        now = float(now if now is not None else self._clock())
        ctx = build_context(self, now)
        dims = {}

        # 情绪（AMSM 离散八态 + 强度 + 趋势）
        if ctx["amsm"]:
            word = ""
            if _MS is not None and ctx["emotion_state"] != (_MS.CALM if hasattr(_MS, "CALM") else "平静"):
                word = self._intensity_word(ctx["emotion_intensity"])
            dims["emotion"] = {
                "available": True, "state": ctx["emotion_state"],
                "intensity": round(ctx["emotion_intensity"], 3),
                "trend": {1: "↑", -1: "↓"}.get(ctx["emotion_trend"], "→"),
                "label": (("心情：%s%s%s" % (word, ctx["emotion_state"],
                          {1: "↑", -1: "↓"}.get(ctx["emotion_trend"], "→")))
                          if ctx["emotion_state"] else "心情：未知"),
                "source": "amsm", "derived": False,
            }
        else:
            dims["emotion"] = {"available": False, "label": "未知（AMSM 缺席）",
                               "source": "amsm", "derived": False}

        # 心境（psyche mood；psyche 缺席时用 AMSM 愉悦度折算）
        mv = ctx["mood_valence"]
        dims["mood"] = {
            "available": True, "valence": round(mv, 3),
            "arousal": round(ctx["mood_arousal"], 3),
            "dominant": ctx["mood_dominant"],
            "label": _band(mv, "mood"),
            "source": "psyche" if ctx["psyche"] else "amsm(折算)",
            "derived": not ctx["psyche"],
        }

        # 动机（两套驱动力并列，各给中文；top 取合并后最强）
        merged = {}
        for name, level in (ctx.get("amsm_drives") or {}).items():
            merged[name] = float(level)
        for name, level in (ctx.get("psyche_drives") or {}).items():
            merged.setdefault(name, float(level))
        top_name, top_level = "", 0.0
        if merged:
            top_name, top_level = max(merged.items(), key=lambda kv: kv[1])
        top_word = ""
        if _MS is not None and top_name in (_MS.DRIVE_WORDS or {}):
            top_word = _MS.DRIVE_WORDS[top_name]
        elif top_name in _PSYCHE_DRIVE_WORDS:
            top_word = _PSYCHE_DRIVE_WORDS[top_name]
        dims["motivation"] = {
            "available": bool(merged),
            "top": top_name, "top_level": round(top_level, 3),
            "levels": {k: round(v, 3) for k, v in sorted(merged.items())},
            "label": top_word or "没什么特别想做的",
            "source": "amsm+psyche" if (ctx["amsm"] and ctx["psyche"])
                      else ("amsm" if ctx["amsm"] else "psyche"),
            "derived": False,
        }

        # 压力 / 安全感 / 信任 / 精力（AMSM 真源直读）
        for dim, key in (("stress", "stress"), ("security", "security"),
                         ("energy", "energy")):
            if ctx["amsm"]:
                dims[dim] = {
                    "available": True, "level": round(ctx[key], 3),
                    "label": _band(ctx[key], dim), "source": "amsm",
                    "derived": False,
                }
            else:
                dims[dim] = {"available": False, "label": "未知（AMSM 缺席）",
                             "source": "amsm", "derived": False}
        trust_level = ctx["trust"]
        dims["trust"] = {
            "available": ctx["amsm"] or ctx["psyche"],
            "level": round(trust_level, 3),
            "by_target": {k: round(v, 3) for k, v in ctx["trust_by_target"].items()},
            "label": (_band(trust_level, "trust")
                      if (ctx["amsm"] or ctx["psyche"]) else "未知"),
            "source": "amsm+psyche" if (ctx["amsm"] and ctx["psyche"])
                      else ("amsm" if ctx["amsm"] else "psyche"),
            "derived": False,
        }

        # 派生维度：欲望 / 自尊 / 好奇（读时现算）
        dims["desire"] = derive_desire(ctx)
        dims["self_worth"] = derive_self_worth(ctx)
        dims["curiosity"] = derive_curiosity(ctx)

        summary = ""
        if ctx["amsm"] and self.ms is not None:
            try:
                summary = self.ms.summary()
            except Exception:
                summary = ""
        if not summary:
            summary = "；".join(
                dims[d].get("label", "") for d in ("emotion", "mood", "motivation")
                if dims[d].get("available")) + "。"
        return {
            "schema": 1, "at": now,
            "sources": {"amsm": ctx["amsm"], "psyche": ctx["psyche"]},
            "dimensions": dims,
            "summary": summary,
        }

    @staticmethod
    def _intensity_word(value):
        if _MS is not None:
            try:
                return _MS._intensity_word(value)
            except Exception:
                pass
        for threshold, word in ((0.72, "很"), (0.55, "挺"), (0.38, "有点"), (0.0, "")):
            if value >= threshold:
                return word
        return ""

    def internal(self, now=None):
        """完整内部状态投影（蓝图 GET /v1/psychology/internal）。

        AMSM snapshot + psyche 投影 + 派生维度 + 最近事件快照。只读，
        写永远走真源入口（apply/bump/satisfy/tick）。
        """
        now = float(now if now is not None else self._clock())
        ctx = build_context(self, now)
        amsm = None
        if self.ms is not None:
            try:
                amsm = self.ms.snapshot()
            except Exception:
                amsm = None
        psyche = None
        if self.engine is not None:
            try:
                psyche = self.engine.persona_fragment()
            except Exception:
                psyche = None
        return {
            "sources": {"amsm": ctx["amsm"], "psyche": ctx["psyche"]},
            "amsm": amsm,
            "psyche": psyche,
            "derived": {
                "desire": derive_desire(ctx),
                "self_worth": derive_self_worth(ctx),
                "curiosity": derive_curiosity(ctx),
            },
            "events": self.recent_events(10),
        }

    def expression_hint(self, now=None):
        """内外分离的表达提示（蓝图 GET /v1/psychology/expression_hint）。

        键契约沿用 ``persona_client.NEUTRAL_EXPRESSION_HINT``；内容只有
        结论，没有内部数值（AMSM 输出结论制同口径）。
        """
        now = float(now if now is not None else self._clock())
        ctx = build_context(self, now)
        hint = {
            "register": "自然、简洁、QQ私聊式普通话",
            "tone": "自然放松，直接说重点",
            "warmth": "中",
            "pacing": "自然节奏",
            "style": "natural",
            "notes": [],
            "avoid_misread": [],
            "format_forbidden": [],
        }
        mv = ctx["mood_valence"]
        state = ctx["emotion_state"]
        # 语气：优先 psyche 的语气库（心情分区 + 去重），否则按情绪态映射
        tone = ""
        if self.engine is not None:
            try:
                directives = self.engine.tone_directives()
                if directives:
                    tone = directives[0]
            except Exception:
                tone = ""
        if not tone:
            tone = {
                "烦躁": "带点刺，句子短", "低落": "安静的，淡淡的",
                "兴奋": "活泼，话密", "依恋": "软一点，想黏着",
                "疏离": "冷一点，客套", "紧张": "正经，一板一眼",
                "愉悦": "轻快", "平静": "自然放松，直接说重点",
            }.get(state, "自然放松，直接说重点")
        hint["tone"] = tone
        if mv >= 0.25:
            hint["warmth"] = "高"
        elif mv <= -0.25:
            hint["warmth"] = "低"
        if ctx["arousal"] >= 0.50:
            hint["pacing"] = "偏快，有点坐不住"
        elif ctx["energy"] <= 0.35:
            hint["pacing"] = "偏慢，有气无力"
        notes = hint["notes"]
        if state == "烦躁":
            notes.append("现在心里有点烦，回复可能带刺")
        elif state == "低落":
            notes.append("现在情绪低，回复可能很短")
        elif state in ("兴奋", "愉悦"):
            notes.append("现在心情不错，语气会轻快")
        if ctx["stress"] >= 0.60:
            notes.append("压力有点大，话可能冲，不是针对人")
        if ctx["mood_dominant"]:
            notes.append("心里还挂着：%s" % ctx["mood_dominant"])
        avoid = hint["avoid_misread"]
        if ctx["stress"] >= 0.60 and mv <= -0.12:
            avoid.append("她低落/烦躁不等于生你的气，可能只是累或压力大")
        if ctx["security"] <= 0.40:
            avoid.append("她黏人/确认是在找安心，不是操控")
        if ctx["emotion_state"] == "疏离":
            avoid.append("她疏离是想静一静，不是关系完了")
        return hint

    # --- 写入口：一个入口写/更新 ------------------------------------------------

    def react(self, event, weight=1.0, *, topic="", umo="", now=None):
        """纯计算：事件 × 当前内部状态 → 反应（不写任何状态）。

        「同一事件、不同内部状态、不同反应」就发生在这里：评价先按
        :func:`modulation` 的状态增益调制，再映射九维增量。
        """
        now = float(now if now is not None else self._clock())
        ctx = build_context(self, now)
        factor = _clamp(weight, 0.0, 2.5) if weight else 1.0
        base_appr = self._appraise(str(event), factor)
        mod = modulation(ctx)
        scaled = scale_appraisal(base_appr, mod)
        inner_delta, aux_delta, excess = {}, {}, {"inner": {}, "aux": {}}
        if _TRANSITION is not None:
            try:
                base = _TRANSITION.transition(base_appr, factor) or {}
                modded = _TRANSITION.transition(scaled, factor) or {}
                inner_delta = dict(modded.get("inner") or {})
                aux_delta = dict(modded.get("aux") or {})
                for group, out in (("inner", excess["inner"]), ("aux", excess["aux"])):
                    for k, v in (modded.get(group) or {}).items():
                        out[k] = float(v) - float((base.get(group) or {}).get(k, 0.0))
            except Exception:
                inner_delta, aux_delta = {}, {}
        anger = anger_sources(base_appr, ctx)
        reaction = {
            "event": str(event), "weight": factor, "at": now,
            "appraisal": base_appr,
            "appraisal_scaled": scaled,
            "modulation": {k: round(v, 3) for k, v in mod.items()},
            "inner_delta": {"inner": {k: round(v, 4) for k, v in inner_delta.items()},
                            "aux": {k: round(v, 4) for k, v in aux_delta.items()}},
            "excess": {"inner": {k: round(v, 4) for k, v in excess["inner"].items()},
                       "aux": {k: round(v, 4) for k, v in excess["aux"].items()}},
            "anger": anger,
            "emotion_predicted": _predict_emotion(scaled, ctx, mod),
            "tendency": _tendency(scaled, anger, ctx),
            "before": {
                "emotion": ctx["emotion_state"],
                "emotion_intensity": round(ctx["emotion_intensity"], 3),
                "mood_valence": round(ctx["mood_valence"], 3),
                "stress": round(ctx["stress"], 3),
                "security": round(ctx["security"], 3),
                "trust": round(ctx["trust"], 3),
                "signature": ctx["signature"],
            },
        }
        if topic and self.engine is not None:
            try:
                reaction["stance"] = self.engine.stance_toward(topic)
            except Exception:
                reaction["stance"] = None
        else:
            reaction["stance"] = None
        return reaction

    def apply(self, event, weight=1.0, *, topic="", umo="", now=None):
        """统一事件写入口：反应 → 写 AMSM + psyche → 事件快照落盘。

        AMSM 走既有 ``apply``（事件→评价→九维，含驱动力/生理），门面再补
        「状态调制超出基线的部分」（:data:`react` 的 excess），保证
        状态影响反应真正落进真源，而不是只停留在读数里。
        """
        now = float(now if now is not None else self._clock())
        reaction = self.react(event, weight, topic=topic, umo=umo, now=now)
        written = {"amsm": False, "psyche": False}
        if self.ms is not None:
            try:
                self.ms.apply(event, weight, now=now)
                written["amsm"] = True
            except Exception as exc:
                self._log("debug", "[psych] AMSM apply 失败: %s" % exc)
            if written["amsm"]:
                try:
                    excess = reaction.get("excess") or {}
                    touched = False
                    for k, v in (excess.get("inner") or {}).items():
                        if abs(v) >= 1e-4:
                            self.ms.bump_inner(k, v)
                            touched = True
                    for k, v in (excess.get("aux") or {}).items():
                        if abs(v) >= 1e-4:
                            self.ms.bump_axis(k, v)
                            touched = True
                    if touched:
                        # 调制量落进真源后重判离散情绪并按策略落库
                        self.ms.evaluate_state(now=now)
                        self.ms.maybe_save(now=now)
                except Exception as exc:
                    self._log("debug", "[psych] 状态调制写入失败: %s" % exc)
        if self.engine is not None:
            try:
                v = _clamp(float((reaction.get("appraisal_scaled") or {}).get("valence", 0.0)),
                           -1.0, 1.0)
                self.engine.absorb("memory_recalled", valence=v, intensity=0.45,
                                   tag=str(event), at=now)
                written["psyche"] = True
            except Exception as exc:
                self._log("debug", "[psych] psyche absorb 失败: %s" % exc)
        self._record_snapshot(reaction, now)
        self._persist_snapshots()
        out = dict(reaction)
        out["written"] = written
        if self.ms is not None:
            try:
                emo = self.ms.data.get("emotion") or {}
                out["emotion_after"] = {
                    "state": emo.get("state"),
                    "intensity": round(float(emo.get("intensity", 0.0)), 3),
                    "trend": {1: "↑", -1: "↓"}.get(int(emo.get("trend") or 0), "→"),
                }
            except Exception:
                pass
        return out

    def bump(self, dimension, delta):
        """维度级写入（一个入口）：按维度名路由到唯一真源。

        - mood → psyche.shift_mood；stress/trust/energy/... → AMSM axes
        - pleasure/security/... → AMSM inner；curiosity/proximity/... → AMSM drives
        - connection/novelty/order/rest → psyche drives
        - 派生维度路由回底层：curiosity→AMSM 探索驱动+inner.exploration，
          self_worth→inner.agency/certainty，desire→最强动机满足/积压
        返回 {"ok": bool, "routed": [...], "reason": str}。
        """
        name = str(dimension or "")
        try:
            delta = float(delta)
        except (TypeError, ValueError):
            return {"ok": False, "routed": [], "reason": "delta 不是数字"}
        routed = []

        def _ok(target, fn):
            try:
                fn()
                routed.append(target)
                return True
            except Exception as exc:
                self._log("debug", "[psych] bump(%s→%s) 失败: %s" % (name, target, exc))
                return False

        if name == "mood":
            if self.engine is not None:
                _ok("psyche.mood", lambda: (
                    self.engine.state.shift_mood(delta, 0.0, now=self._clock()),
                    self.engine.save()))
        elif name in _AMSM_AXIS_DIMS:
            if self.ms is not None:
                _ok("amsm.axes.%s" % _AMSM_AXIS_DIMS[name],
                    lambda: self.ms.bump_axis(_AMSM_AXIS_DIMS[name], delta))
        elif name in _AMSM_INNER_DIMS:
            # security 同时是 inner 维度与 AMSM 驱动：维度名「安全感」优先 inner
            # （「想确认你还在」的冲动请走 ms.bump_drive("security")）
            if self.ms is not None:
                _ok("amsm.inner.%s" % name,
                    lambda: self.ms.bump_inner(name, delta))
        elif name == "curiosity":
            # 好奇心是统一维度（派生 = 0.6×驱动 + 0.4×exploration），bump 按
            # 派生公式拆回底层；只动 AMSM 驱动本身请走 ms.bump_drive
            if self.ms is not None:
                _ok("amsm.drives.curiosity",
                    lambda: self.ms.bump_drive("curiosity", delta * 0.6))
                _ok("amsm.inner.exploration",
                    lambda: self.ms.bump_inner("exploration", delta * 0.4))
        elif name in _AMSM_DRIVE_DIMS:
            if self.ms is not None:
                _ok("amsm.drives.%s" % name,
                    lambda: self.ms.bump_drive(name, delta))
        elif name in PSYCHE_DRIVES:
            if self.engine is not None:
                def _bump_psyche_drive(_n=name, _d=delta):
                    st = self.engine.state
                    st.drives[_n] = _clamp(float(st.drives.get(_n, 0.3)) + _d)
                    st.touch(self._clock())
                    self.engine.save()
                _ok("psyche.drives.%s" % name, _bump_psyche_drive)
        elif name == "self_worth":
            if self.ms is not None:
                _ok("amsm.inner.agency", lambda: self.ms.bump_inner("agency", delta * 0.6))
                _ok("amsm.inner.certainty",
                    lambda: self.ms.bump_inner("certainty", delta * 0.4))
        elif name == "desire":
            # 派生维度路由：欲望下降=满足当前最强动机；上升=积压
            if delta < 0 and (self.ms is not None or self.engine is not None):
                top = self._top_drive()
                if top and top[0] in _AMSM_DRIVE_DIMS and self.ms is not None:
                    _ok("amsm.drives.%s" % top[0],
                        lambda: self.ms.bump_drive(top[0], delta))
                elif top and top[0] in PSYCHE_DRIVES and self.engine is not None:
                    _ok("psyche.drives.%s" % top[0],
                        lambda: self._satisfy_psyche(top[0], -delta))
            elif delta > 0 and self.engine is not None:
                top = self._top_drive()
                if top and top[0] in PSYCHE_DRIVES:
                    _ok("psyche.drives.%s" % top[0],
                        lambda: self._bump_psyche_drive_named(top[0], delta))
        else:
            return {"ok": False, "routed": [], "reason": "未知维度: %s" % name}
        if not routed:
            available = []
            if self.ms is not None:
                available.append("amsm")
            if self.engine is not None:
                available.append("psyche")
            return {"ok": False, "routed": [],
                    "reason": "没有可写的真源（现有: %s）" % ("/".join(available) or "无")}
        return {"ok": True, "routed": routed, "reason": ""}

    def satisfy(self, drive, amount=0.3):
        """动机被满足（聊过了/休息了）→ AMSM 驱动与 psyche 动机一起降。"""
        name = str(drive or "")
        amount = abs(float(amount or 0.0))
        out = {"amsm": False, "psyche": False}
        if name in _AMSM_DRIVE_DIMS and self.ms is not None:
            try:
                self.ms.bump_drive(name, -amount)
                out["amsm"] = True
            except Exception:
                pass
        if name in PSYCHE_DRIVES and self.engine is not None:
            try:
                self._satisfy_psyche(name, amount)
                out["psyche"] = True
            except Exception:
                pass
        return out

    def tick(self, now=None):
        """推进两套状态机（惰性衰减/动机积压/承诺逾期），各自落盘。"""
        out = {"amsm": False, "psyche": None}
        if self.ms is not None:
            try:
                self.ms.tick(now)
                out["amsm"] = True
            except Exception as exc:
                self._log("debug", "[psych] AMSM tick 失败: %s" % exc)
        if self.engine is not None:
            try:
                out["psyche"] = self.engine.tick(now=now) if now is not None \
                    else self.engine.tick()
            except Exception as exc:
                self._log("debug", "[psych] psyche tick 失败: %s" % exc)
        return out

    # --- 内部小工具 ------------------------------------------------------------

    def _appraise(self, event, factor):
        """事件 → 基础评价向量；评价层缺席时用 IMPACTS 兜底表折算。"""
        if _EVENTS is not None and _EVENTS.known(event):
            return _EVENTS.appraise(event, 1.0)
        if _MS is not None:
            table = (_MS.IMPACTS or {}).get(event)
            if table:
                # 兜底：轴增量 → 评价向量（量级约 ×2，只保证降级模式能跑）
                val = float(table.get("valence", 0.0) or 0.0) * 2.0 * factor
                stress = float(table.get("stress", 0.0) or 0.0)
                tension = float(table.get("tension", 0.0) or 0.0)
                return {
                    "valence": val,
                    "threat": (stress + tension) * 1.5 * factor,
                    "uncertainty": tension * factor,
                    "goal_block": 0.0,
                    "relationship": float(table.get("attachment", 0.0) or 0.0) * 2.0 * factor,
                    "control": 0.0,
                    "value_violation": 0.0,
                }
        return {"valence": 0.0, "threat": 0.0, "uncertainty": 0.0,
                "goal_block": 0.0, "relationship": 0.0, "control": 0.0,
                "value_violation": 0.0}

    def _top_drive(self):
        merged = {}
        if self.ms is not None:
            try:
                merged.update(self.ms.data.get("drives") or {})
            except Exception:
                pass
        if self.engine is not None:
            try:
                for k, v in (self.engine.state.drives or {}).items():
                    merged.setdefault(k, v)
            except Exception:
                pass
        if not merged:
            return None
        return max(merged.items(), key=lambda kv: float(kv[1]))

    def _satisfy_psyche(self, name, amount):
        # 与 psyche.couplings.satisfy_drive 同口径（内联以免跨包导入）
        st = self.engine.state
        if name in st.drives:
            st.drives[name] = _clamp(float(st.drives[name]) - abs(float(amount)))
            st.touch(self._clock())
            self.engine.save()

    def _bump_psyche_drive_named(self, name, delta):
        st = self.engine.state
        st.drives[name] = _clamp(float(st.drives.get(name, 0.3)) + delta)
        st.touch(self._clock())
        self.engine.save()

    def _record_snapshot(self, reaction, now):
        snap = {
            "event": reaction.get("event"), "at": now,
            "weight": reaction.get("weight"),
            "before": reaction.get("before"),
            "reaction": {
                "dominant_anger": (reaction.get("anger") or {}).get("dominant"),
                "tendency": (reaction.get("tendency") or {}).get("key"),
                "emotion_predicted": (reaction.get("emotion_predicted") or {}).get("state"),
                "modulation": reaction.get("modulation"),
                "inner_delta": (reaction.get("inner_delta") or {}).get("inner"),
            },
        }
        self._snapshots.append(snap)
        if len(self._snapshots) > MAX_SNAPSHOTS:
            del self._snapshots[: len(self._snapshots) - MAX_SNAPSHOTS]


#: 公开别名（单测/外部按蓝图口径直接调）
predict_emotion = _predict_emotion


__all__ = [
    "PsychologyFacade", "DIMENSIONS", "PSYCH_EVENTS_KEY", "MAX_SNAPSHOTS",
    "TENDENCIES", "PSYCHE_DRIVES",
    "build_context", "modulation", "scale_appraisal", "anger_sources",
    "predict_emotion", "derive_desire", "derive_self_worth", "derive_curiosity",
]