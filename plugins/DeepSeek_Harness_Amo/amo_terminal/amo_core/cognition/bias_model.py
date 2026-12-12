# -*- coding: utf-8 -*-
"""Mind Engine · 认知偏差模型（2026-12-07，蓝图 B1「03 认知与智能」）。

让她能**识别自己可能犯的错误**——不是故意犯错，是结构性盲区：
每个偏差是一个确定性检测器，扫判断/推理上下文，命中就打旗并给
缓解建议（mitigation）。旗子挂在判断上（``bias_flags``），对外
可以承认「我这可能犯了X偏差」。

六个偏差（蓝图点名）：

1. ``confirmation``    确认偏误：只找支持证据、没查反证就坐实；
2. ``overconfidence``  过度自信：confidence 超过证据等级允许的上限；
3. ``anchoring``       锚定效应：判断被单条最近输入锚住（无第二个来源）；
4. ``availability``    可得性偏差：拿「想起来容易/频率高」当「事实/因果」；
5. ``attribution``     归因偏差：因果断言只归性格/意图、无视情境，
                       或对自己/他人下因果结论却没第一手证据；
6. ``recency``         近期事件偏差：一般化判断只基于最近窗口内的事件。

检测器全是纯函数（判断 dict + context dict → 旗标列表），fail-open：
异常返回空列表，不许因为检测器挂了卡住主流程。
"""

from __future__ import annotations

import re

from . import metacognition as M

BIASES = ("confirmation", "overconfidence", "anchoring",
          "availability", "attribution", "recency")

RECENCY_WINDOW = 3600.0    # 「最近一小时」内的事件才参与 recency 检测
ANCHOR_CONF = 0.5          # 单一来源且 confidence 超过此值 → 锚定风险
AVAIL_CONF = 0.6           # 频率/回忆类依据超过此 confidence → 可得性风险

_CAUSAL_RE = re.compile(r"(因为|由于|cause|导致|所以|才|使得)", re.I)
_FREQ_HINT_RE = re.compile(r"frequency_hint|频率|想起|记得最清楚|最常见", re.I)
_PERSONAL_RE = re.compile(r"(他|她|我|你|主人|恋人|对方)")


def _flag(bias, reason, mitigation, *, severity="warn"):
    return {"bias": bias, "reason": reason, "mitigation": mitigation,
            "severity": severity}


# ---------------------------------------------------------------------------
# 六个检测器：每个都是 (judgment, context) → flag 或 None
# ---------------------------------------------------------------------------

def _confirmation(j, ctx):
    """只找了支持证据、没查反证 → 确认偏误风险。"""
    status = j.get("status")
    if status not in (M.STATUS_ASSERTED, M.STATUS_CONFIRMED):
        return None
    if ctx.get("counter_checked"):
        return None
    return _flag(
        "confirmation",
        "判断已坐实(%s)但未核查反证——可能只找了支持它的证据" % status,
        "坐实前主动找一条反证/相反记录；找不到反证再确认",
        severity="warn")


def _overconfidence(j, ctx):
    """confidence 超过证据等级允许的上限 → 过度自信。"""
    conf = float(j.get("confidence") or 0.0)
    status = j.get("status")
    refs = j.get("source_refs") or []
    kind = str(j.get("evidence_kind") or "")
    if status in (M.STATUS_SPECULATIVE, M.STATUS_UNKNOWN) and conf > M.SPECULATIVE_CONF_CAP + 1e-6:
        return _flag("overconfidence",
                     "status=%s 但 confidence=%.2f 超过推测上限 %.1f"
                     % (status, conf, M.SPECULATIVE_CONF_CAP),
                     "把 confidence 压到证据等级允许的上限，对外用「可能」口径")
    if status in (M.STATUS_ASSERTED, M.STATUS_CONFIRMED) and not refs:
        return _flag("overconfidence",
                     "status=%s 但没有任何 source_refs" % status,
                     "补来源；补不了就降级为 SPECULATIVE", severity="error")
    if kind == M.EVIDENCE_SPECULATION and conf > 0.5:
        return _flag("overconfidence",
                     "证据类型是推测(speculation)但 confidence=%.2f" % conf,
                     "推测类证据不得给出高可信度表达")
    return None


def _anchoring(j, ctx):
    """判断被单条最近输入锚住（来源只有一个且来自最近输入）→ 锚定。"""
    refs = j.get("source_refs") or []
    recent_inputs = int(ctx.get("recent_input_count") or 0)
    if len(refs) <= 1 and recent_inputs <= 1 and float(j.get("confidence") or 0) >= ANCHOR_CONF:
        return _flag("anchoring",
                     "只有 %d 个来源且最近仅 %d 条输入，confidence=%.2f——可能被单条信息锚住"
                     % (len(refs), recent_inputs, float(j.get("confidence") or 0)),
                     "换角度复核：这条信息本身可靠吗？有没有相反/补充信息？",
                     severity="warn")
    return None


def _availability(j, ctx):
    """把「容易想起/频率高」当事实或因果 → 可得性偏差。"""
    text = str(j.get("text") or "") + ";" + str(j.get("basis") or "")
    conf = float(j.get("confidence") or 0.0)
    if _FREQ_HINT_RE.search(text) and conf > AVAIL_CONF:
        return _flag("availability",
                     "依据是频率/容易想起(frequency_hint)但 confidence=%.2f 偏高——频率≠因果≠事实" % conf,
                     "频率依据封顶低可信度；下结论前找机制性证据",
                     severity="warn")
    if j.get("status") in (M.STATUS_ASSERTED, M.STATUS_CONFIRMED) \
            and str(j.get("evidence_kind") or "") == M.EVIDENCE_SPECULATION:
        return _flag("availability",
                     "坐实判断的证据类型是推测——可能只是「想起来容易」",
                     "区分「我记得这样」与「确实如此」；补第一手记录",
                     severity="error")
    return None


def _attribution(j, ctx):
    """因果断言无第一手证据、或只归因个人不查情境 → 归因偏差。"""
    text = str(j.get("text") or "")
    refs = j.get("source_refs") or []
    kind = str(j.get("evidence_kind") or "")
    makes_causal = bool(_CAUSAL_RE.search(text))
    if not makes_causal:
        return None
    if kind not in M.ASSERTABLE_KINDS and not refs:
        return _flag("attribution",
                     "下了因果结论(%s)但没有可坐实证据" % text[:40],
                     "因果断言需要第一手/记录级证据；否则只能说「可能与X有关」",
                     severity="warn")
    if _PERSONAL_RE.search(text) and not ctx.get("situational_checked"):
        return _flag("attribution",
                     "因果归因指向人(%s)但未核查情境因素" % text[:40],
                     "先查情境（他今天累不累/外部事件），再谈性格归因",
                     severity="warn")
    return None


def _recency(j, ctx):
    """一般化判断只基于最近窗口内事件 → 近期事件偏差。"""
    now = float(ctx.get("now") or 0.0)
    refs = j.get("source_refs") or []
    ref_times = ctx.get("ref_times") or {}
    if not refs or not now:
        return None
    times = [float(ref_times.get(r) or 0.0) for r in refs]
    times = [t for t in times if t > 0]
    if not times:
        return None
    all_recent = all(now - t <= RECENCY_WINDOW for t in times)
    if all_recent and len(refs) >= 1:
        return _flag("recency",
                     "判断的全部来源都在最近 %ds 内——可能高估近期事件的权重"
                     % int(RECENCY_WINDOW),
                     "查长期记录：这件事在更长的时间里是什么样？",
                     severity="warn")
    return None


_DETECTORS = (
    ("confirmation", _confirmation),
    ("overconfidence", _overconfidence),
    ("anchoring", _anchoring),
    ("availability", _availability),
    ("attribution", _attribution),
    ("recency", _recency),
)


# ---------------------------------------------------------------------------
# 对外入口
# ---------------------------------------------------------------------------

def screen(judgment, *, context=None) -> list:
    """扫一个判断的所有偏差检测器 → 旗标列表（空=没发现问题）。

    context 可给：counter_checked / recent_input_count / now /
    ref_times（来源→时间）/ situational_checked。
    """
    j = judgment if isinstance(judgment, dict) else {}
    ctx = context if isinstance(context, dict) else {}
    flags = []
    for _name, detector in _DETECTORS:
        try:
            f = detector(j, ctx)
            if f:
                flags.append(f)
        except Exception:
            continue   # fail-open：检测器挂了不拖累主流程
    return flags


def self_check(judgment, *, context=None) -> str:
    """给自己听的老实话：「我这个判断可能犯了X——因为Y」。"""
    flags = screen(judgment, context=context)
    if not flags:
        return ""
    parts = []
    for f in flags:
        parts.append("我可能犯了%s偏差（%s）；缓解：%s"
                     % (f["bias"], f["reason"], f["mitigation"]))
    return "；".join(parts)


def known_bias_names() -> tuple:
    return BIASES


__all__ = ["screen", "self_check", "known_bias_names", "BIASES",
           "RECENCY_WINDOW", "ANCHOR_CONF", "AVAIL_CONF"]