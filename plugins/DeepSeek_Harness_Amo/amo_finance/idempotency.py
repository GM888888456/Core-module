# -*- coding: utf-8 -*-
"""账本写操作的幂等层（F005，2026-12-02）。

同一笔钱被重放两次 = 扣两次 / 入账两次。这里只回答一件事：**这个号做过没有**，
怎么扣、扣多少一概不碰。

记录放在 book.json 的 ``state`` 里（``charge_ids`` / ``income_ids`` / ``transfer_ids``），
和余额同一个文件、同一次 ``_save()`` 落盘。上一版想把记录放旁路文件
（``book.json.idempotency.json``），两个文件没法一次原子写——「钱动了、号没存」
下次就会重复扣款，所以接线前改成跟着账本走。

用法：

    status, result = run_once(self._state, "charge_ids", rid, apply_money,
                              amount=amount, reason=reason, payee=payee)
    status == "fresh"    → 真的执行了，result 是这次的
    status == "replay"   → 做过，result 是第一次的结果（带 repeated=True），钱没动
    status == "conflict" → 号相同、账不同，result["reason"] 说明差在哪，拒绝执行

纯函数，宿主机上就能测。
"""

from __future__ import annotations

import time

#: 每个桶最多记多少条（防止无限涨）
MAX_ITEMS = 500
#: 金额比对容差（元）
TOLERANCE = 0.005


def _round(value):
    """金额统一到分；不是数字就给 None（没给金额的参数不参与比对）。"""
    try:
        return round(float(value), 2)
    except (TypeError, ValueError):
        return None


def _text(value) -> str:
    return str(value or "").strip()


def bucket(state, name: str) -> dict:
    """取出（必要时建好）一个幂等桶。"""
    if not isinstance(state, dict):
        return {}
    row = state.get(name)
    if not isinstance(row, dict):
        row = {}
        state[name] = row
    return row


def lookup(state, name: str, txn_id: str):
    """只读：这条号的记录，没有就 None（不建桶）。"""
    txn = _text(txn_id)
    if not txn or not isinstance(state, dict):
        return None
    row = state.get(name)
    if not isinstance(row, dict):
        return None
    record = row.get(txn)
    return record if isinstance(record, dict) else None


def check(state, name: str, txn_id: str, amount=None, reason=None, payee=None):
    """判定这次调用该怎么走，返回 ``(status, payload)``。

    - 没有幂等号：``("fresh", None)``，不去重，调用方照常执行；
    - 号没做过：``("fresh", None)``；
    - 做过且是同一笔账：``("replay", 第一次的结果 + repeated=True)``；
    - 做过但不是同一笔账（金额/理由/收款方对不上）：``("conflict", {"reason", "record"})``。
    """
    txn = _text(txn_id)
    if not txn:
        return "fresh", None
    record = lookup(state, name, txn)
    if record is None:
        return "fresh", None
    result = record.get("result")
    if not isinstance(result, dict) or not result.get("ok"):
        # 失败的单不该锁死：补钱之后同一个号还要能重试
        return "fresh", None
    stored_amount = _round(record.get("amount"))
    given_amount = _round(amount)
    if stored_amount is not None and given_amount is not None:
        if abs(stored_amount - given_amount) > TOLERANCE:
            return "conflict", {
                "reason": "同一幂等号的金额不一致（原来 %.2f，这次 %.2f）"
                          % (stored_amount, given_amount),
                "record": record,
            }
    for label, key, given in (("理由", "reason", reason), ("收款方", "payee", payee)):
        stored_text = _text(record.get(key))
        given_text = _text(given)
        if stored_text and given_text and stored_text != given_text:
            return "conflict", {
                "reason": "同一幂等号的%s不一致（原来「%s」，这次「%s」）"
                          % (label, stored_text, given_text),
                "record": record,
            }
    return "replay", dict(result, repeated=True)


def remember(state, name: str, txn_id: str, result, amount=None,
             reason: str = "", payee: str = "", now=None,
             max_items: int = MAX_ITEMS) -> bool:
    """执行成功才记：金额/理由/收款方一起存，下次同号重放才知道是不是同一笔。"""
    txn = _text(txn_id)
    if not txn or not isinstance(result, dict) or not result.get("ok"):
        return False
    row = bucket(state, name)
    row[txn] = {
        "ts": float(now if now is not None else time.time()),
        "amount": _round(amount),
        "reason": _text(reason),
        "payee": _text(payee),
        "result": dict(result),
    }
    prune(state, name, max_items=max_items)
    return True


def prune(state, name: str, max_items: int = MAX_ITEMS) -> int:
    """只留最近的 max_items 条，返回删掉几条。"""
    row = (state or {}).get(name) if isinstance(state, dict) else None
    if not isinstance(row, dict) or len(row) <= int(max_items):
        return 0

    def stamp(pair) -> float:
        value = pair[1]
        try:
            return float((value or {}).get("ts") or 0)
        except (TypeError, ValueError):
            return 0.0

    ordered = sorted(row.items(), key=stamp)
    stale = [key for key, _ in ordered[: len(ordered) - int(max_items)]]
    for key in stale:
        row.pop(key, None)
    return len(stale)


def run_once(state, name: str, txn_id: str, action, amount=None,
             reason: str = "", payee: str = "", now=None,
             max_items: int = MAX_ITEMS):
    """执行一次写账：重放直接返回旧结果、冲突拒绝、成功才记账号。

    ``action`` 是真正动钱的那一步（``lambda: ledger.apply(...)``），
    只有 status 为 fresh 时才会被调用。
    """
    status, payload = check(state, name, txn_id, amount=amount,
                            reason=reason, payee=payee)
    if status in ("replay", "conflict"):
        return status, payload
    result = action()
    if isinstance(result, dict) and result.get("ok"):
        remember(state, name, txn_id, result, amount=amount, reason=reason,
                 payee=payee, now=now, max_items=max_items)
    return "fresh", result


__all__ = ["MAX_ITEMS", "TOLERANCE", "bucket", "lookup", "check", "remember",
           "prune", "run_once"]
