# -*- coding: utf-8 -*-
"""统一状态的插件接线（2026-12-04）。

状态层本身不认识 AstrBot；这个模块负责：

- ``setup``           插件启动时建 StateEngine（状态树 + 事件总线 + 落盘）
- ``note_user``       他说话 → USER_MESSAGE（对话阶段、打断、世界快照）
- ``note_bot``        她说话 → BOT_MESSAGE（**发送成功之后**才调）
- ``busy``            这一刻有没有一段压得住主动行为的对话
- ``adjudicate``      把机会交给 BehaviorJudge，单点裁决
- ``record_action``   动作真的完成了才回写行为记忆
"""

from __future__ import annotations

import logging
import time

try:  # AstrBot 的 logger；纯模块测试时退回标准 logging
    from astrbot.api import logger  # type: ignore
except Exception:  # pragma: no cover
    logger = logging.getLogger("amo.state")

from .behavior import BehaviorMemory, Opportunity, OpportunityBus, judge
from .behavior import deferred as deferred_mod
from .behavior import providers, signals as signals_mod
from .state import Event, StateEngine, StateStore
from .state import transition
from .state.domains import conversation as conversation_domain

try:
    from .timeutil import quiet_now
except Exception:  # pragma: no cover
    def quiet_now(_spec):
        return False

try:
    from .state.event import (
        ACTION_CANCELLED, ACTION_COMPLETED, ACTION_FAILED, ACTION_STARTED,
        ACTIVITY_CHANGED, EMOTION_CHANGED, OPPORTUNITY_DECIDED,
        RELATION_CHANGED, SCENE_CHANGED, SCHEDULE_CHANGED,
    )
except Exception:  # pragma: no cover
    ACTION_CANCELLED = ACTION_COMPLETED = ACTION_FAILED = ACTION_STARTED = ""
    ACTIVITY_CHANGED = EMOTION_CHANGED = OPPORTUNITY_DECIDED = ""
    RELATION_CHANGED = SCENE_CHANGED = SCHEDULE_CHANGED = ""

_WORLD_SYNC_GAP = 30.0


def _now() -> float:
    return time.time()


def engine_of(plugin):
    return getattr(plugin, "amo_state", None)


def _threshold(plugin) -> float:
    try:
        return max(0.0, min(1.0, float(plugin.cfg_float("behavior_judge_threshold", 0.5))))
    except Exception:
        return 0.5


def signals(plugin) -> dict:
    """最近一次算出来的行为信号（可能为空）。"""
    engine = engine_of(plugin)
    if engine is None:
        return {}
    sig = engine.state.behavior.get("signals")
    return dict(sig) if isinstance(sig, dict) else {}


def refresh_signals(plugin, snap=None) -> dict:
    """把九维/心流/生理/对话/日程算成 willingness/timing 这些数，写进状态树。"""
    engine = engine_of(plugin)
    if engine is None:
        return {}
    st = getattr(plugin, "state", None)
    if snap is None and st is not None:
        try:
            snap = st.snapshot()
        except Exception:
            snap = None
    snap = snap or {}
    activity = snap.get("activity") or {}
    behavior = activity.get("behavior") if isinstance(activity, dict) else {}
    try:
        inner = plugin._inner_state() or {}
    except Exception:
        inner = {}
    try:
        urge = float(plugin.feelings.voice_urge())
    except Exception:
        urge = 0.5
    try:
        quiet = bool(quiet_now(plugin.cfg_str("quiet_hours", "23:30-07:30")))
    except Exception:
        quiet = False
    asleep = bool((engine.state.behavior or {}).get("asleep"))
    if not asleep:
        try:
            asleep = bool(plugin._sleeping_now())
        except Exception:
            asleep = False
    conv = conversation_domain.busy(engine.state.conversation, _now())
    # 时机按「她实际的现在」算，不按日程的期望：日程说睡觉但人醒着，category 就是 awake
    category = str(activity.get("category") or "")
    actual = engine.state.activity.get("actual") or {}
    if actual.get("source") in ("sleep_cycle", "conversation"):
        category = str(actual.get("kind") or category)
    sig = signals_mod.compute(
        inner=inner, voice_urge=urge,
        physiology=snap.get("physiology") or {},
        conversation=conv,
        category=category,
        behavior=behavior if isinstance(behavior, dict) else {},
        quiet=quiet, asleep=asleep, now=_now(),
    )
    engine.state.behavior["signals"] = sig
    if engine.store is not None:
        engine.store.mark_dirty()
    return sig


def _hold_seconds(plugin) -> float:
    """一段对话能压住主动行为多久（默认 10 分钟）。"""
    try:
        return max(60.0, float(plugin.cfg_int("conversation_hold_minutes", 10)) * 60.0)
    except Exception:
        return 600.0


def setup(plugin):
    if getattr(plugin, "amo_state", None) is not None:
        return plugin.amo_state
    try:
        if not plugin.cfg_bool("unified_state", True):
            logger.debug("[amo] 统一状态开关关闭（unified_state=false）")
            return None
    except Exception:
        pass
    db = getattr(plugin, "db", None)
    if db is None or not callable(getattr(db, "kv_get", None)):
        return None
    try:
        store = StateStore(db.kv_get, db.kv_set, clock=time.time,
                           interval=20.0, logger=logger)
        engine = StateEngine(store.load(), store=store, clock=time.time, logger=logger)
    except Exception as exc:
        logger.warning("[amo] 统一状态初始化失败: %s" % exc)
        return None
    plugin.amo_state = engine
    plugin.amo_opportunities = OpportunityBus(clock=time.time)
    try:
        sync_world(plugin, force=True)
        _migrate_social(plugin)
        refresh_signals(plugin)
        conv = conversation_domain.busy(engine.state.conversation, _now())
        logger.info(
            "[amo] 统一状态已就绪（schema=%s，对话=%s）"
            % (engine.state.get("schema"), transition.label(conv.get("status") or ""))
        )
    except Exception as exc:
        logger.debug("[amo] 统一状态初始同步失败: %s" % exc)
    setup_psyche(plugin)
    setup_psychology(plugin)
    setup_expression_system(plugin)
    setup_core(plugin)
    # 2026-12-07：自主生命循环（系统 09）+ 目标驱动（系统 05）挂载。
    # fail-open：autonomy 挂不上只降级，不影响统一状态/psyche 主链路。
    try:
        from . import autonomy as _autonomy
        _autonomy.attach(plugin)
    except Exception as exc:
        logger.debug("[amo] autonomy 挂载跳过: %s" % exc)
    return engine


# ---------------------------------------------------------------------------
# 动态人格状态系统（psyche：状态机持续运行，闭环影响，长期演化）
# ---------------------------------------------------------------------------

PSYCHE_KEY = "amo_psyche_state_v1"


def psyche_of(plugin):
    return getattr(plugin, "amo_psyche", None)


def setup_psyche(plugin):
    """建 PsycheEngine（人格状态机）并挂到 plugin.amo_psyche。

    人格状态独立于 amo_state 落盘（kv: amo_psyche_state_v1），
    由 note_user/note_bot/record_action 喂事件、psyche_tick 周期推进。
    任何失败都只降级为「没有 psyche」，不影响主流程。
    """
    if getattr(plugin, "amo_psyche", None) is not None:
        return plugin.amo_psyche
    try:
        if not plugin.cfg_bool("psyche_enabled", True):
            logger.debug("[amo] 人格状态系统开关关闭（psyche_enabled=false）")
            return None
    except Exception:
        pass
    db = getattr(plugin, "db", None)
    if db is None or not callable(getattr(db, "kv_get", None)):
        return None
    try:
        from . import psyche as _psyche
    except Exception as exc:  # pragma: no cover
        logger.warning("[amo] psyche 模块导入失败: %s" % exc)
        return None
    try:
        engine = _psyche.PsycheEngine(
            loader=lambda: db.kv_get(PSYCHE_KEY),
            saver=lambda data: db.kv_set(PSYCHE_KEY, data),
            clock=time.time, logger=logger)
        plugin.amo_psyche = engine
        logger.info("[amo] 人格状态系统已就绪（rev=%s）" % engine.state.revision)
    except Exception as exc:
        logger.warning("[amo] 人格状态初始化失败: %s" % exc)
        return None
    return plugin.amo_psyche


def psyche_absorb(plugin, kind, /, **payload) -> dict:
    """把事件喂给人格状态机（失败静默降级）。"""
    eng = psyche_of(plugin)
    if eng is None:
        return {}
    try:
        return eng.absorb(kind, **payload) or {}
    except Exception as exc:
        logger.debug("[amo] psyche 吸收 %s 失败: %s" % (kind, exc))
        return {}


def psyche_tick(plugin) -> dict:
    """周期推进人格状态机（情绪衰减/动机积压/承诺逾期）。"""
    eng = psyche_of(plugin)
    if eng is None:
        return {}
    try:
        return eng.tick() or {}
    except Exception as exc:
        logger.debug("[amo] psyche tick 失败: %s" % exc)
        return {}


# ---------------------------------------------------------------------------
# 心理统一门面（03：AMSM + psyche + 派生维度收成一个入口，2026-12-07）
# ---------------------------------------------------------------------------

def psychology_of(plugin):
    return getattr(plugin, "amo_psychology", None)


def setup_psychology(plugin):
    """建 PsychologyFacade（心理统一门面）并挂到 plugin.amo_psychology。

    门面不建第二套数值仓库：读写都经 AMSM（mental_state）与 psyche
    （PsycheEngine）真源，欲望/自尊/好奇是读时派生的投影。
    「同一事件 × 不同内部状态 → 不同反应」由门面的状态调制承担。
    任何失败都只降级为「没有门面」，不影响主流程。
    """
    if getattr(plugin, "amo_psychology", None) is not None:
        return plugin.amo_psychology
    try:
        if not plugin.cfg_bool("psychology_enabled", True):
            logger.debug("[amo] 心理门面开关关闭（psychology_enabled=false）")
            return None
    except Exception:
        pass
    try:
        from . import psychology as _psych
    except Exception as exc:  # pragma: no cover
        logger.warning("[amo] psychology 模块导入失败: %s" % exc)
        return None
    try:
        facade = _psych.PsychologyFacade.from_plugin(plugin)
        plugin.amo_psychology = facade
        logger.info("[amo] 心理统一门面已就绪（amsm=%s psyche=%s）"
                    % (facade.has_amsm, facade.has_psyche))
    except Exception as exc:
        logger.warning("[amo] 心理门面初始化失败: %s" % exc)
        return None
    return plugin.amo_psychology



# ---------------------------------------------------------------------------
# 表达系统（08：十要素资产 × PsycheState 状态约束 × 沉默策略，2026-12-07）
# ---------------------------------------------------------------------------

def expression_gate_of(plugin):
    return getattr(plugin, "amo_expression", None)


def setup_expression_system(plugin):
    """建 ExpressionGate（表达资产 + 状态约束）并挂到 plugin.amo_expression。

    状态取自已建好的 PsycheEngine（plugin.amo_psyche）；没有 psyche 时
    降级为「无状态约束」（资产仍可用）。任何失败都只降级为
    「没有表达系统」，不影响主流程（与 setup_psyche 同口径）。
    """
    if getattr(plugin, "amo_expression", None) is not None:
        return plugin.amo_expression
    try:
        if not plugin.cfg_bool("expression_system_enabled", True):
            logger.debug("[amo] 表达系统开关关闭（expression_system_enabled=false）")
            return None
    except Exception:
        pass
    try:
        from . import expression_system as _es
    except Exception as exc:  # pragma: no cover
        logger.warning("[amo] expression_system 模块导入失败: %s" % exc)
        return None
    try:
        gate = _es.ExpressionGate(engine=psyche_of(plugin), logger=logger)
        plugin.amo_expression = gate
        logger.info("[amo] 表达系统已就绪（assets v%s）"
                    % gate.assets.get("version", "?"))
    except Exception as exc:
        logger.warning("[amo] 表达系统初始化失败: %s" % exc)
        return None
    return plugin.amo_expression


def expression_directives(plugin, umo: str = "", relationship: str = "",
                          scene: str = "", context: str = "",
                          platform_hint: dict | None = None) -> str:
    """本轮注入段（十要素资产 × PsycheState 约束，每轮重建）。

    状态是源，prompt 是投影——不是每轮重新生成标准答案。
    不可用时返回空串（不注入，fail-open）。
    """
    gate = expression_gate_of(plugin) or setup_expression_system(plugin)
    if gate is None:
        return ""
    try:
        return gate.directives(umo=umo, relationship=relationship,
                               scene=scene, context=context,
                               platform_hint=platform_hint) or ""
    except Exception as exc:
        logger.debug("[amo] 表达注入段失败: %s" % exc)
        return ""


def expression_silence(plugin, umo: str = "", relationship: str = "",
                       scene: str = "", **flags) -> dict:
    """沉默/简短/回复裁决（⑨）。返回 {"decision","reason","event"}。

    不可用时默认回复（fail-open：校验网坏了不能拦住回复）。
    """
    gate = expression_gate_of(plugin) or setup_expression_system(plugin)
    if gate is None:
        return {"decision": "reply", "reason": "表达系统未就绪", "event": None}
    try:
        return gate.silence(umo=umo, relationship=relationship,
                            scene=scene, **flags)
    except Exception as exc:
        logger.debug("[amo] 沉默裁决失败: %s" % exc)
        return {"decision": "reply", "reason": "裁决异常，默认回复", "event": None}


def expression_check(plugin, text: str, umo: str = "", scene: str = "",
                     context: str = "", relationship: str = "") -> dict:
    """表达-状态一致性校验（T29）。返回 {"verdict","issues","score","hits"}。

    verdict=demote 表示状态不允许该表达（如低落时过度活泼），宿主应降权
    （日志/按更贴合状态的语气重生成）；本函数不改文本。
    不可用时返回 ok（fail-open）。
    """
    gate = expression_gate_of(plugin) or setup_expression_system(plugin)
    if gate is None:
        return {"verdict": "ok", "issues": [], "score": 0, "hits": []}
    try:
        from . import expression_guard as _eg
        guard = getattr(plugin, "_amo_state_consistency_guard", None)
        if guard is None or getattr(guard, "_gate", None) is not gate:
            guard = _eg.StateConsistencyGuard(gate=gate)
            plugin._amo_state_consistency_guard = guard
        return guard.check(text, umo=umo, scene=scene, context=context,
                           relationship=relationship)
    except Exception as exc:
        logger.debug("[amo] 表达-状态校验失败: %s" % exc)
        return {"verdict": "ok", "issues": [], "score": 0, "hits": []}


# ---------------------------------------------------------------------------
# Amo Core 统一数据层（身份/自我认知/人格连续性/个体边界，2026-12-07）
# ---------------------------------------------------------------------------

CORE_KEY = "amo_core_state_v1"


def core_of(plugin):
    return getattr(plugin, "amo_core", None)


def setup_core(plugin):
    """建 SharedCore（Amo Core）并挂到 plugin.amo_core。

    九大系统共享同一人格状态：数值真源是 psyche 的 PsycheState
    （kv: amo_psyche_state_v1，由 setup_psyche 接线），Core 只挂
    身份/自我认知/连续性/边界四件 + 自己的增量落盘（kv: amo_core_state_v1）。
    其余系统经 plugin.amo_core.emit()/project()/boundary.check() 使用。
    任何失败都只降级为「没有 core」，不影响主流程。
    """
    if getattr(plugin, "amo_core", None) is not None:
        return plugin.amo_core
    db = getattr(plugin, "db", None)
    if db is None or not callable(getattr(db, "kv_get", None)):
        return None
    try:
        from . import core as _core
    except Exception as exc:  # pragma: no cover
        logger.warning("[amo] core 模块导入失败: %s" % exc)
        return None
    try:
        hub = _core.SharedCore(
            engine=psyche_of(plugin),
            loader=lambda: db.kv_get(CORE_KEY),
            saver=lambda data: db.kv_set(CORE_KEY, data),
            logger=logger)
        plugin.amo_core = hub
        logger.info("[amo] Amo Core 已就绪（身份=%s v%s）"
                    % (hub.identity.get_facts().get("name"), hub.identity.version))
    except Exception as exc:
        logger.warning("[amo] Amo Core 初始化失败: %s" % exc)
        return None
    return plugin.amo_core


def core_emit(plugin, kind, /, **payload) -> dict:
    """九大系统 → Amo Core 的统一事件入口（失败静默降级）。"""
    hub = core_of(plugin)
    if hub is None:
        return {}
    try:
        return hub.emit(kind, **payload) or {}
    except Exception as exc:
        logger.debug("[amo] core emit %s 失败: %s" % (kind, exc))
        return {}


# ---------------------------------------------------------------------------
# 事实写入
# ---------------------------------------------------------------------------

def sync_world(plugin, *, force: bool = False) -> None:
    """把 HumanState 的日程/场景/九维灌进状态树（30 秒最多一次）。"""
    engine = engine_of(plugin)
    state = getattr(plugin, "state", None)
    if engine is None or state is None:
        return
    now = _now()
    last = float(getattr(plugin, "_amo_world_sync_at", 0.0) or 0.0)
    if not force and now - last < _WORLD_SYNC_GAP:
        return
    plugin._amo_world_sync_at = now
    try:
        snap = state.snapshot()
    except Exception:
        snap = None
    try:
        asleep_now = bool(plugin._sleeping_now())
    except Exception:
        asleep_now = None
    if isinstance(snap, dict) and snap:
        # asleep 一起灌进去：activity 的 actual 要用它（日程说睡、人醒着 → actual=醒着）
        engine.emit(SCENE_CHANGED, snap=snap, asleep=asleep_now)
    inner = {}
    try:
        inner = plugin._inner_state() or {}
    except Exception:
        inner = {}
    if isinstance(inner, dict) and inner:
        engine.emit(EMOTION_CHANGED, inner=inner, mood=str(getattr(state, "mood", "") or ""))
    # 睡着 / 醒来：以前只有「他让我去睡」和早上自然醒才写事件，晚上自动入睡
    # 永远不记，状态树里的 asleep 一直是 None。每 30 秒对一次账。
    if asleep_now is not None:
        prev = (engine.state.behavior or {}).get("asleep")
        # 第一次对账（prev 是 None）也写一次：状态树里不许出现「不知道睡没睡」
        if prev is None or bool(prev) != asleep_now:
            engine.sleep(asleep_now, umo="")
            logger.debug("[amo] 睡眠状态对账：%s → %s"
                         % ("未知" if prev is None else ("睡着" if prev else "醒着"),
                            "睡着" if asleep_now else "醒着"))
    try:
        refresh_signals(plugin, snap=snap)
    except Exception as exc:
        logger.debug("[amo] 行为信号刷新失败: %s" % exc)


def note_user(plugin, event, text) -> None:
    engine = engine_of(plugin)
    if engine is None:
        return
    try:
        uid = plugin._canonical_uid(event)
    except Exception:
        uid = ""
    umo = str(getattr(event, "unified_msg_origin", "") or "")
    private = True
    try:
        private = bool(event.is_private_chat())
    except Exception:
        pass
    addressed = private or bool(getattr(event, "amo_real_wake", False)) \
        or bool(getattr(event, "amo_force_reply", False))
    if not addressed:
        try:
            addressed = bool(plugin._is_talking_to_me(event))
        except Exception:
            addressed = False
    profile = None
    try:
        profile = plugin.db.get_profile(uid) or {}
    except Exception:
        profile = None
    snap = None
    try:
        snap = plugin.state.snapshot()
    except Exception:
        snap = None
    if isinstance(snap, dict) and snap:
        plugin._amo_world_sync_at = _now()
    engine.note_user(umo, uid=uid, text=str(text or ""), addressed=addressed,
                     group=not private, snap=snap, profile=profile)
    # 他说话 → 人格状态机也听到（记忆→情绪→…闭环的进水管）
    psyche_absorb(plugin, "user_message", umo=umo, text=str(text or ""))
    # 他说话 → 正在进行的非对话行为被打断（不是两个系统同时跑）
    _interrupt_if_needed(plugin, engine, umo)
    try:
        refresh_signals(plugin, snap=snap)
    except Exception:
        pass
    # 观察（不执行）：这条消息在裁决器眼里是什么——对话/延续谁赢，留证据给日志和面板。
    # 注意 reply 只在「真的是跟她说话」时才有：群里的无关闲聊不该有第 1 层机会。
    try:
        items = []
        if addressed:
            items.append(providers.reply(umo=umo, uid=uid))
        info = conversation_domain.live(engine.state.conversation, umo, _now(), window=180.0)
        if info.get("status") in transition.LIVE:
            items.append(providers.continuation(umo=umo, uid=uid))
        if items:
            decision = adjudicate(plugin, items)
            logger.debug("[amo] 对话裁决：%s" % decision.explain())
    except Exception as exc:
        logger.debug("[amo] 对话裁决失败: %s" % exc)


def _interrupt_if_needed(plugin, engine, umo="") -> None:
    current = str((engine.state.behavior or {}).get("current") or "")
    if not current:
        return
    from .behavior import priority
    if priority.tier_of(current) <= priority.TIER_CURRENT:
        return
    info = conversation_domain.live(engine.state.conversation, umo, _now(), window=180.0)
    if info.get("status") not in transition.LIVE:
        return
    engine.action(ACTION_CANCELLED, current, umo=umo, payload={"why": "interrupted"})
    logger.debug("[amo] 行为被打断：%s（%s）" % (current, transition.label(info.get("status") or "")))


def sleep_changed(plugin, asleep, *, umo="") -> None:
    """她睡着/醒来：状态树里记一笔，行为裁决才知道「现在不该闹她」。"""
    engine = engine_of(plugin)
    if engine is None:
        return
    try:
        engine.sleep(bool(asleep), umo=str(umo or ""))
        refresh_signals(plugin)
    except Exception as exc:
        logger.debug("[amo] 统一状态（睡眠）失败: %s" % exc)


def note_bot(plugin, umo, text="") -> None:
    """她真的发出去了才调（在 _remember_bot_message 里）。"""
    engine = engine_of(plugin)
    if engine is None:
        return
    try:
        engine.note_bot(umo, text=str(text or ""))
    except Exception as exc:
        logger.debug("[amo] 统一状态（机器人消息）失败: %s" % exc)
    psyche_absorb(plugin, "bot_message", umo=str(umo or ""), text=str(text or ""))


def start_action(plugin, kind, *, umo="", payload=None) -> None:
    engine = engine_of(plugin)
    if engine is None or not kind:
        return
    engine.action(ACTION_STARTED, kind, umo=umo, payload=payload)


def record_action(plugin, kind, *, umo="", ok=True, meta=None) -> None:
    """动作完成才回写。失败也记，但「机会」本身不算做过。"""
    engine = engine_of(plugin)
    if engine is None or not kind:
        return
    engine.action(ACTION_COMPLETED if ok else ACTION_FAILED, kind, umo=umo)
    # 行动结果 → 人格状态机（行动→新经历→认知/人格调整的闭环回边）
    _meta_note = ""
    if isinstance(meta, dict):
        _meta_note = str(meta.get("note") or meta.get("lesson") or "")
    psyche_absorb(plugin, "action_outcome", kind=str(kind), ok=bool(ok),
                  umo=str(umo or ""), note=_meta_note,
                  lesson=str((meta or {}).get("lesson") or "") if isinstance(meta, dict) else "")
    try:
        BehaviorMemory(engine.state.behavior, clock=time.time).note(
            kind, now=_now(), umo=umo, ok=bool(ok), meta=meta)
    except Exception as exc:
        logger.debug("[amo] 行为记忆写入失败: %s" % exc)
    if ok:
        engine.save()


# ---------------------------------------------------------------------------
# 读取 / 裁决
# ---------------------------------------------------------------------------

def recent_action_for(plugin, umo, *, seconds: float = 3600.0) -> bool:
    """这个会话最近有没有发生「她主动做的事」（行为记忆里按 umo 查）。"""
    engine = engine_of(plugin)
    if engine is None:
        return False
    now = _now()
    try:
        for item in BehaviorMemory(engine.state.behavior, clock=time.time).recent(20):
            if str(item.get("umo") or "") != str(umo or ""):
                continue
            try:
                if now - float(item.get("at") or 0) < float(seconds or 0):
                    return True
            except (TypeError, ValueError):
                continue
    except Exception:
        return False
    return False


def busy(plugin, umo="", *, window: float | None = None) -> dict:
    engine = engine_of(plugin)
    if engine is None:
        return {"live": False, "status": transition.IDLE, "age": 1e9, "umo": ""}
    window = _hold_seconds(plugin) if window is None else float(window)
    try:
        return conversation_domain.busy(engine.state.conversation, _now(), window=window)
    except Exception:
        return {"live": False, "status": transition.IDLE, "age": 1e9, "umo": ""}


def busy_reason(plugin, umo="", *, window: float | None = None) -> str:
    info = busy(plugin, umo, window=window)
    if not info.get("live"):
        return ""
    return "他正在说话（%s，%ds 前）" % (
        transition.label(info.get("status") or ""), int(max(0, info.get("age") or 0)))


def opportunity(kind, *, score=0.6, source="", umo="", uid="", reason="",
                payload=None, expires_in=0.0) -> Opportunity:
    now = _now()
    return Opportunity(
        kind=kind, score=score, source=source, umo=umo, uid=uid, reason=reason,
        payload=dict(payload or {}), created_at=now,
        expires_at=(now + float(expires_in)) if expires_in else 0.0,
    )


def social_pending(plugin, uid) -> dict:
    """她发过主动消息、还欠着他一句回应的状态（原来在 kv `proactive_pending_<uid>`）。"""
    uid = str(uid or "")
    if not uid:
        return {}
    engine = engine_of(plugin)
    if engine is None:
        try:
            raw = plugin.db.kv_get("proactive_pending_" + uid, {}) or {}
        except Exception:
            return {}
        return dict(raw) if isinstance(raw, dict) else {}
    item = (engine.state.social.get("pending") or {}).get(uid)
    return dict(item) if isinstance(item, dict) else {}


def set_social_pending(plugin, uid, value) -> None:
    uid = str(uid or "")
    if not uid:
        return
    value = dict(value or {})
    engine = engine_of(plugin)
    if engine is None:
        try:
            plugin.db.kv_set("proactive_pending_" + uid, value)
        except Exception:
            pass
        return
    pending = engine.state.social.setdefault("pending", {})
    if value:
        pending[uid] = value
    else:
        pending.pop(uid, None)
    if engine.store is not None:
        engine.store.mark_dirty()


def social_ignored(plugin, uid) -> int:
    uid = str(uid or "")
    engine = engine_of(plugin)
    if engine is None:
        try:
            return int(plugin.db.kv_get("proactive_ignored_" + uid, 0) or 0)
        except Exception:
            return 0
    try:
        return int((engine.state.social.get("ignored_by") or {}).get(uid) or 0)
    except (TypeError, ValueError):
        return 0


def set_social_ignored(plugin, uid, value) -> None:
    uid = str(uid or "")
    engine = engine_of(plugin)
    if engine is None:
        try:
            plugin.db.kv_set("proactive_ignored_" + uid, int(value or 0))
        except Exception:
            pass
        return
    bucket = engine.state.social.setdefault("ignored_by", {})
    bucket[uid] = int(value or 0)
    if engine.store is not None:
        engine.store.mark_dirty()


def social_depressed_until(plugin, uid) -> float:
    uid = str(uid or "")
    engine = engine_of(plugin)
    if engine is None:
        try:
            return float(plugin.db.kv_get("proactive_depressed_until_" + uid, 0) or 0)
        except Exception:
            return 0.0
    try:
        return float((engine.state.social.get("depressed") or {}).get(uid) or 0)
    except (TypeError, ValueError):
        return 0.0


def set_social_depressed_until(plugin, uid, ts) -> None:
    uid = str(uid or "")
    engine = engine_of(plugin)
    if engine is None:
        try:
            plugin.db.kv_set("proactive_depressed_until_" + uid, float(ts or 0))
        except Exception:
            pass
        return
    bucket = engine.state.social.setdefault("depressed", {})
    bucket[uid] = float(ts or 0)
    if engine.store is not None:
        engine.store.mark_dirty()


def forget_social(plugin, uid) -> None:
    """删用户的时候把社交小状态一起删掉。"""
    engine = engine_of(plugin)
    if engine is None:
        return
    uid = str(uid or "")
    social = engine.state.social
    for key in ("pending", "ignored_by", "depressed"):
        bucket = social.get(key)
        if isinstance(bucket, dict):
            bucket.pop(uid, None)
    if engine.store is not None:
        engine.store.mark_dirty()


def _migrate_social(plugin) -> None:
    """把老的 kv 社交状态搬进 AmoState（一次性，之后只认状态树）。"""
    engine = engine_of(plugin)
    if engine is None:
        return
    try:
        profiles = plugin.db.proactive_profiles(limit=200) or []
    except Exception:
        return
    social = engine.state.social
    pending = social.setdefault("pending", {})
    ignored = social.setdefault("ignored_by", {})
    depressed = social.setdefault("depressed", {})
    moved = 0
    for profile in profiles:
        uid = str((profile or {}).get("uid") or "")
        if not uid:
            continue
        try:
            if uid not in pending:
                raw = plugin.db.kv_get("proactive_pending_" + uid, {}) or {}
                if isinstance(raw, dict) and raw:
                    pending[uid] = raw
                    moved += 1
            if uid not in ignored:
                raw = plugin.db.kv_get("proactive_ignored_" + uid, 0) or 0
                if raw:
                    ignored[uid] = int(raw)
                    moved += 1
            if uid not in depressed:
                raw = float(plugin.db.kv_get("proactive_depressed_until_" + uid, 0) or 0)
                if raw:
                    depressed[uid] = raw
                    moved += 1
        except Exception:
            continue
    if moved and engine.store is not None:
        engine.store.mark_dirty()
        logger.debug("[amo] 社交状态自 kv 迁入 AmoState：%d 项" % moved)


def defer(plugin, opp, *, reason="", ttl=None) -> dict | None:
    """把一次性机会记进队列（对话结束后再问一次），而不是丢掉。"""
    engine = engine_of(plugin)
    if engine is None or not isinstance(opp, Opportunity):
        return None
    try:
        entry = deferred_mod.add(engine.state.behavior, opp, now=_now(),
                                 ttl=ttl, reason=reason)
        if engine.store is not None:
            engine.store.mark_dirty()
        logger.debug("[amo] 机会先记下（%s）：%s -> %s"
                     % (reason or "稍后", opp.kind, opp.umo or opp.uid or "-"))
        return entry
    except Exception as exc:
        logger.debug("[amo] 机会入队失败: %s" % exc)
        return None


def pending(plugin) -> list:
    engine = engine_of(plugin)
    if engine is None:
        return []
    try:
        return list(deferred_mod.active(engine.state.behavior, _now()))
    except Exception:
        return []


def drop_pending(plugin, key) -> bool:
    engine = engine_of(plugin)
    if engine is None:
        return False
    try:
        ok = deferred_mod.drop(engine.state.behavior, key)
        if ok and engine.store is not None:
            engine.store.mark_dirty()
        return ok
    except Exception:
        return False


def opportunity_from_entry(entry) -> Opportunity | None:
    """队列条目 → 机会（重试时用同一个 key，免得重复入队）。"""
    if not isinstance(entry, dict):
        return None
    try:
        return Opportunity(str(entry.get("kind") or ""),
                           score=float(entry.get("score") or 0.6),
                           source="deferred", reason=str(entry.get("reason") or ""),
                           umo=str(entry.get("umo") or ""), uid=str(entry.get("uid") or ""),
                           payload=dict(entry.get("payload") or {}),
                           created_at=float(entry.get("at") or 0.0),
                           key=str(entry.get("key") or ""))
    except Exception:
        return None


def prompt_note(plugin) -> str:
    """actual 和日程对不上时，给模型一句实话。

    她熬夜到凌晨，日程那一格还写着「睡觉」——以前提示词只给日程，模型会当成事实
    说出口（「我都睡了」）。这里只在不一致时补一句，平常一个字都不占。
    """
    engine = engine_of(plugin)
    if engine is None:
        return ""
    activity = engine.state.activity or {}
    div = activity.get("divergence")
    if not isinstance(div, dict):
        return ""
    expected = str(div.get("expected") or "")
    actual = str(div.get("actual") or "")
    if actual == "awake" and expected == "sleep":
        return "【现在】日程那一格写的是「睡觉」，其实你还没睡。别自称在睡，也别问他怎么还醒着。"
    return ""


def effective_behavior(plugin, snap=None) -> dict:
    """这一格「允不允许被打扰」：以实际状态修正日程的期望。

    她在睡觉 → 日程说上班也按睡觉算；她醒着而日程说睡觉（熬夜/午睡提前醒）→
    按休息算。铁律是 actual > expected。
    """
    activity = (snap or {}).get("activity") or {}
    behavior = dict(activity.get("behavior") or {})
    engine = engine_of(plugin)
    asleep = None
    if engine is not None:
        asleep = (engine.state.behavior or {}).get("asleep")
    if asleep is None:
        try:
            asleep = bool(plugin._sleeping_now())
        except Exception:
            asleep = None
    category = str(activity.get("category") or "")
    if asleep is True and category != "sleep":
        return {"available": False, "proactive": False, "photo": False, "social": False}
    if asleep is False and category == "sleep":
        return {"available": True, "proactive": True, "photo": True, "social": True}
    return behavior


def ritual_opportunity(kind, **kwargs) -> Opportunity:
    return providers.ritual(kind, **kwargs)


def proactive_opportunity(**kwargs) -> Opportunity:
    return providers.proactive(**kwargs)


def scene_opportunity(kind, **kwargs) -> Opportunity:
    return providers.scene(kind, **kwargs)


def adjudicate(plugin, items, **kwargs):
    """机会进池 → 单点裁决。返回 Decision（``.ok`` / ``.kind`` / ``.explain()``）。"""
    engine = engine_of(plugin)
    if engine is None:
        # 没状态层时退回旧行为：不拦
        from .behavior.judge import Decision
        best = max((item for item in items or () if isinstance(item, Opportunity)),
                   key=lambda item: (item.tier, -item.score), default=None)
        return Decision(winner=None, ranked=[], rejected=[], now=_now())
    bus = getattr(plugin, "amo_opportunities", None)
    if bus is None:
        bus = OpportunityBus(clock=time.time)
        plugin.amo_opportunities = bus
    try:
        bus.extend(items or ())
        pool = bus.active()
        memory = BehaviorMemory(engine.state.behavior, clock=time.time)
        kwargs.setdefault("threshold", _threshold(plugin))
        kwargs.setdefault("window", _hold_seconds(plugin))
        decision = judge(engine.state, pool, now=_now(), memory=memory, **kwargs)
        bus.note_decision(decision)
        bus.clear()
        engine.emit(OPPORTUNITY_DECIDED, items=[item.to_dict() for item in decision.ranked[:6]])
        return decision
    except Exception as exc:
        logger.debug("[amo] 行为裁决失败（按旧行为走）: %s" % exc)
        from .behavior.judge import Decision
        return Decision(winner=None, ranked=[], rejected=[], now=_now())


def snapshot(plugin, umo="") -> dict:
    engine = engine_of(plugin)
    if engine is None:
        return {}
    try:
        return engine.info(umo)
    except Exception:
        return {}


__all__ = ["setup", "sync_world", "note_user", "note_bot", "sleep_changed", "signals",
           "social_pending", "set_social_pending", "social_ignored", "set_social_ignored",
           "social_depressed_until", "set_social_depressed_until", "forget_social",
           "defer", "pending", "drop_pending", "opportunity_from_entry",
           "prompt_note",
           "recent_action_for",
           "effective_behavior",
           "refresh_signals", "ritual_opportunity", "proactive_opportunity",
           "scene_opportunity", "start_action",
           "record_action", "busy", "busy_reason", "opportunity", "adjudicate",
           "snapshot", "engine_of"]
