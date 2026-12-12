# -*- coding: utf-8 -*-
"""认知系统 · ⑥ 认知修正（2026-12-07，蓝图 B1「01 认知」）。

新证据出现时修改旧判断（蓝图状态机）：

    SPECULATIVE →(证据)→ CONFIRMED
    SPECULATIVE →(反证)→ REVISED（新判断 derived_from 旧判断，旧判断留痕）

硬规矩（对齐蓝图「推测永不自动升事实」与平台「生成≠确认」）：

1. **坐实必须带证据**：confirm 的 evidence 没有 source_refs、或证据
   类型是 speculation → 拒绝升级，判断原地不动并给出 reason。
2. **修订不抹历史**：旧判断状态改 REVISED 并记 ``revised_by``，新判断
   带 ``derived_from=[旧id]``——修正本身也是一条可回溯的认知事件
   （CognitionCorrected）。
3. **证据不足不动**：既不能坐实也不能推翻时，判断保持原状态，
   只记录「insufficient_evidence」。

纯函数：输入旧判断 dict + 证据，输出（旧判断(可能被改), 新判断或 None,
修正记录）。引擎负责落库与发事件。
"""

from __future__ import annotations

import time

from . import metacognition as M


def _evidence_refs(evidence) -> list:
    ev = evidence if isinstance(evidence, dict) else {}
    refs = []
    for r in ev.get("source_refs") or ():
        s = str(r or "").strip()
        if s and s not in refs:
            refs.append(s)
    return refs


def _evidence_kind(evidence) -> str:
    ev = evidence if isinstance(evidence, dict) else {}
    return str(ev.get("kind") or ev.get("evidence_kind") or "").strip()


def confirm(judgment, evidence, *, now=None) -> tuple:
    """证据坐实推测 → CONFIRMED。无证据/推测类证据 → 拒绝，原地不动。"""
    now = float(now) if now else time.time()
    j = dict(judgment or {})
    refs = _evidence_refs(evidence)
    kind = _evidence_kind(evidence)
    record = {"op": "confirm", "judgment_id": j.get("id", ""), "accepted": False,
              "reason": "", "at": now, "evidence_refs": refs}
    if not refs:
        record["reason"] = "no_evidence_refs"
        return j, None, record
    if kind == M.EVIDENCE_SPECULATION:
        record["reason"] = "speculation_cannot_confirm"
        return j, None, record
    if j.get("status") in (M.STATUS_ASSERTED, M.STATUS_CONFIRMED):
        record["reason"] = "already_settled"
        return j, None, record
    j["status"] = M.STATUS_CONFIRMED
    j["confirmed_at"] = now
    merged = list(dict.fromkeys((j.get("source_refs") or []) + refs))
    j["source_refs"] = merged
    if kind:
        j["evidence_kind"] = kind
    record["accepted"] = True
    return j, None, record


def revise(judgment, evidence, *, new_text="", now=None) -> tuple:
    """反证修订：旧判断 → REVISED（留 revised_by），新判断 derived_from 旧。"""
    now = float(now) if now else time.time()
    j = dict(judgment or {})
    refs = _evidence_refs(evidence)
    kind = _evidence_kind(evidence)
    record = {"op": "revise", "judgment_id": j.get("id", ""), "accepted": False,
              "reason": "", "at": now, "evidence_refs": refs, "new_id": ""}
    if j.get("status") == M.STATUS_REVISED:
        record["reason"] = "already_revised"
        return j, None, record
    if j.get("status") in (M.STATUS_ASSERTED,) and not refs:
        # 已坐实的判断不接受无证据反证（反证也要带证据）
        record["reason"] = "counter_evidence_without_refs"
        return j, None, record

    old_status = j.get("status")
    j["status"] = M.STATUS_REVISED

    new_j = M.make_judgment(
        new_text or j.get("text", ""), j.get("topic", ""),
        source_refs=refs, evidence_kind=kind,
        confidence=float((evidence or {}).get("confidence", 0.5)
                         if isinstance(evidence, dict) else 0.5),
        derived_from=[j.get("id", "")], at=now,
        jid=str((evidence or {}).get("new_id", "") if isinstance(evidence, dict) else ""))
    j["revised_by"] = new_j.get("id", "")
    record["accepted"] = True
    record["new_id"] = new_j.get("id", "")
    record["old_status"] = old_status
    return j, new_j, record


def apply_correction(judgment, evidence, *, counter=False, new_text="",
                     now=None) -> tuple:
    """统一入口：counter=True 走修订，否则尝试坐实。

    返回 (旧判断, 新判断或 None, 修正记录)。
    """
    if counter:
        return revise(judgment, evidence, new_text=new_text, now=now)
    return confirm(judgment, evidence, now=now)


__all__ = ["confirm", "revise", "apply_correction"]