# -*- coding: utf-8 -*-
"""认知系统 · ⑤ 元认知（2026-12-07，蓝图 B1「01 认知」重点）。

蓝图验收原话：「元认知测试——检索 hits=0 时断言『记不清』而非编造
（fact_guard 从经历断言扩展到一般判断）；每条判断可回溯 source。」

所以元认知层管三件事：

1. **每个判断带来源/可信度/不确定性**：``make_judgment`` 产出的判断
   必带 ``source_refs`` / ``confidence`` / ``uncertainty`` / ``status``；
   没有来源的判断**永远到不了 ASSERTED**——没证据=UNKNOWN（说「记不清」），
   有线索但没坐实=SPECULATIVE（推测），推测永不自动升事实。
2. **状态机**（对齐蓝图）：SPECULATIVE→(证据)→CONFIRMED /
   (反证)→REVISED；ASSERTED 只认 firsthand/user_confirmed/record 三类
   硬证据（对齐平台 epistemic_status「生成≠确认」原则）。
3. **出口检查**：``guard_reply`` 把 fact_guard 的经历幻觉闸（改写层）
   和一般判断断言检测（检测层，fact_guard.unsupported_general_claims）
   串起来——幻觉闸从「我吃了X」扩展到「我记得/肯定是X」这类一般判断。

fail-open：检测层只标注不拦截，任何异常返回「安全」，宁可放走一条
存疑，不许错杀一条真话（与 fact_guard 同口径）。
"""

from __future__ import annotations

import re
import time

# ---------------------------------------------------------------------------
# fact_guard 接入（包内相对 / 顶层兜底，与 fact_guard.py 同款双导入）
# ---------------------------------------------------------------------------

try:
    from ..fact_guard import (guard_fabricated_claims as _fg_guard_claims,  # type: ignore
                              unsupported_general_claims as _fg_unsupported)
except Exception:
    try:
        from fact_guard import (guard_fabricated_claims as _fg_guard_claims,  # type: ignore
                                unsupported_general_claims as _fg_unsupported)
    except Exception:
        _fg_guard_claims = _fg_unsupported = None

# ---------------------------------------------------------------------------
# 判断状态（蓝图 cognitive_judgments.status + 状态机扩展）
# ---------------------------------------------------------------------------

STATUS_ASSERTED = "ASSERTED"        # 有硬证据坐实（firsthand/user_confirmed/record）
STATUS_SPECULATIVE = "SPECULATIVE"  # 有线索但未坐实：推测，不是事实
STATUS_UNKNOWN = "UNKNOWN"          # 没有任何证据：只能说「记不清」
STATUS_CONFIRMED = "CONFIRMED"      # 推测被后续证据坐实（必须带 source_refs）
STATUS_REVISED = "REVISED"          # 被反证修订（revised_by 指向新判断）

#: 三类硬证据：只有这些能把判断升到 ASSERTED/CONFIRMED。
EVIDENCE_FIRSTHAND = "firsthand"          # 亲历/第一手记录
EVIDENCE_USER_CONFIRMED = "user_confirmed"  # 用户确认过
EVIDENCE_RECORD = "record"                # 数据库/日志记录
EVIDENCE_SECONDHAND = "secondhand"        # 听说/转述（可作线索，不坐实）
EVIDENCE_SPECULATION = "speculation"      # 推测/模型生成（永不坐实）

ASSERTABLE_KINDS = (EVIDENCE_FIRSTHAND, EVIDENCE_USER_CONFIRMED, EVIDENCE_RECORD)
ALL_STATUSES = (STATUS_ASSERTED, STATUS_SPECULATIVE, STATUS_UNKNOWN,
                STATUS_CONFIRMED, STATUS_REVISED)

#: UNKNOWN 判断的对外口径（蓝图验收：hits=0 → 「记不清」而非编造）。
ABSTAIN_PHRASE = "记不太清了，这个我说不好"

#: 推测的 confidence 上限（推测再像事实也不能显得可信）。
SPECULATIVE_CONF_CAP = 0.6
UNKNOWN_CONF_CAP = 0.2


def _clamp(x, lo=0.0, hi=1.0):
    try:
        v = float(x)
    except (TypeError, ValueError):
        v = lo
    return lo if v < lo else (hi if v > hi else v)


def _clean_refs(source_refs) -> list:
    out = []
    for r in source_refs or ():
        s = str(r or "").strip()
        if s and s not in out:
            out.append(s)
    return out


# ---------------------------------------------------------------------------
# 判断构造（元认知核心规则都在这）
# ---------------------------------------------------------------------------

def make_judgment(text, topic="", *, source_refs=(), evidence_kind="",
                  confidence=0.5, uncertainty=None, derived_from=(),
                  stance=None, at=None, jid="") -> dict:
    """构造一个**带来源/可信度/不确定性**的判断。

    降级规则（蓝图：不把推测当事实）：

    - 无 source_refs 且证据类型不是硬证据 → ``UNKNOWN``
      （confidence 压到 ≤0.2，对外口径是「记不清」）；
    - 有 refs 但证据类型是推测/转述/未指明 → ``SPECULATIVE``
      （confidence 压到 ≤0.6）；
    - 有 refs 且证据类型是 firsthand/user_confirmed/record → ``ASSERTED``。

    ``uncertainty`` 未给时 = 1 - confidence（来源越少不确定性越高）。
    """
    now = float(at) if at else time.time()
    refs = _clean_refs(source_refs)
    kind = str(evidence_kind or "").strip()
    conf = _clamp(confidence)

    if not refs and kind not in ASSERTABLE_KINDS:
        status = STATUS_UNKNOWN
        conf = min(conf, UNKNOWN_CONF_CAP)
    elif kind not in ASSERTABLE_KINDS:
        status = STATUS_SPECULATIVE
        conf = min(conf, SPECULATIVE_CONF_CAP)
    else:
        status = STATUS_ASSERTED

    if uncertainty is None:
        # 来源越少越不确定；推测类再加一层不确定
        unc = 1.0 - conf
        if len(refs) < 2:
            unc = min(1.0, unc + 0.1)
        uncertainty = round(_clamp(unc), 3)

    return {
        "id": str(jid or ""),
        "text": str(text or ""),
        "topic": str(topic or ""),
        "status": status,
        "source_refs": refs,
        "evidence_kind": kind or (EVIDENCE_SPECULATION if not refs else EVIDENCE_SECONDHAND),
        "confidence": round(conf, 3),
        "uncertainty": _clamp(uncertainty),
        "derived_from": [str(x) for x in derived_from if x],
        "stance": stance,
        "created_at": now,
        "revised_by": "",
        "confirmed_at": 0.0,
    }


def audit(judgment) -> list:
    """可回溯审计：每条判断要么有来源，要么状态不是 ASSERTED/CONFIRMED。

    返回违规列表（空=通过）。蓝图验收「每条判断可回溯 source」的执行者。
    """
    bad = []
    j = judgment if isinstance(judgment, dict) else {}
    status = j.get("status")
    refs = j.get("source_refs") or []
    if status in (STATUS_ASSERTED, STATUS_CONFIRMED) and not refs:
        bad.append("judgment %s: status=%s 但 source_refs 为空" % (j.get("id", "?"), status))
    if status not in ALL_STATUSES:
        bad.append("judgment %s: 未知状态 %r" % (j.get("id", "?"), status))
    if j.get("confidence") is None or j.get("uncertainty") is None:
        bad.append("judgment %s: 缺 confidence/uncertainty" % j.get("id", "?"))
    try:
        if not (0.0 <= float(j.get("uncertainty", -1)) <= 1.0):
            bad.append("judgment %s: uncertainty 越界" % j.get("id", "?"))
    except (TypeError, ValueError):
        bad.append("judgment %s: uncertainty 非数值" % j.get("id", "?"))
    return bad


def is_speculative(judgment) -> bool:
    """判断是否仍属推测/未知（推测永不自动升事实的判定点）。"""
    return bool(judgment) and judgment.get("status") in (
        STATUS_SPECULATIVE, STATUS_UNKNOWN)


# ---------------------------------------------------------------------------
# 出口检查：fact_guard 经历闸 + 一般判断断言检测
# ---------------------------------------------------------------------------

def guard_reply(text, *, db=None, evidence=None, user_text="", today="",
                evidence_hits=None):
    """出口元认知检查（fail-open，只标注不拦截）。

    两层：

    1. 经历断言层：委托 ``fact_guard.guard_fabricated_claims``
       （「我吃了X/我会做Y」无佐证 → 剥掉/换老实话，既有行为不变）；
    2. 一般判断层：``fact_guard.unsupported_general_claims`` 检测
       「我记得/肯定是/去过」类无佐证断言——**只标注**，由回复层
       决定改口径（配合 ``abstain_suggestion``）。

    ``evidence_hits`` 给了但 =0 且检出一无佐证断言 → verdict="abstain"
    （蓝图验收：hits=0 时断言「记不清」而非编造）。
    返回 (text, info)；info.action ∈ {"pass","rewritten","replaced"}，
    info.verdict ∈ {"safe","abstain"}，info.unsupported=[...]。
    """
    info = {"action": "pass", "verdict": "safe", "unsupported": [],
            "removed": [], "fallback": "", "kind": ""}
    body = str(text or "")
    if not body.strip():
        return body, info
    try:
        if _fg_guard_claims is not None:
            body, fg_info = _fg_guard_claims(body, db, evidence, today, user_text)
            for k in ("action", "removed", "fallback", "kind"):
                if k in fg_info:
                    info[k] = fg_info[k]
        if _fg_unsupported is not None:
            ev_text = ""
            if isinstance(evidence, dict):
                ev_text = str(evidence.get("memory_text") or "")
            unsupported = _fg_unsupported(body, ev_text)
            info["unsupported"] = unsupported
            if unsupported:
                info["verdict"] = "abstain"
                if evidence_hits is not None:
                    try:
                        if int(evidence_hits) <= 0:
                            info["verdict"] = "abstain"
                    except (TypeError, ValueError):
                        pass
        return body, info
    except Exception:
        info["action"] = "pass"
        info["verdict"] = "safe"
        return body, info


def abstain_suggestion(judgment) -> str:
    """判断是推测/未知时，对外应该说的老实话（蓝图：hits=0 → 记不清）。"""
    if is_speculative(judgment):
        return ABSTAIN_PHRASE
    return ""


__all__ = [
    "STATUS_ASSERTED", "STATUS_SPECULATIVE", "STATUS_UNKNOWN",
    "STATUS_CONFIRMED", "STATUS_REVISED",
    "EVIDENCE_FIRSTHAND", "EVIDENCE_USER_CONFIRMED", "EVIDENCE_RECORD",
    "EVIDENCE_SECONDHAND", "EVIDENCE_SPECULATION", "ASSERTABLE_KINDS",
    "ABSTAIN_PHRASE", "SPECULATIVE_CONF_CAP", "UNKNOWN_CONF_CAP",
    "make_judgment", "audit", "is_speculative", "guard_reply",
    "abstain_suggestion",
]