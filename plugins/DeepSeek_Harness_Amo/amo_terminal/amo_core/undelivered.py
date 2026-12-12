# -*- coding: utf-8 -*-
"""发不出去的主动消息先存着，等下一次有事件上下文时补发。

为什么需要：`aiocqhttp` 的 `call_action` 在没有事件上下文、又有多条 API 连接时
选不出该用哪个 bot，直接抛 `ApiNotAvailable`（2026-11-28 日志里那条）。
后台定时任务天生没有事件上下文，所以主动消息**不可能**保证发得出去——
但可以做到不丢：存起来，等他下次说话时用 `event.send()`（有连接、有 self_id）补发。

2026-12-02 加固（P007）：
- 以前 flush 先 pop 再 send，发送失败那条就凭空消失了；
- 现在 peek → send → 成功才 ack；失败保留，记 retry_count / next_retry_at，退避重试；
- 每条带 message_id；并发 flush 有进程内互斥，不会被两条事件同时补发；
- 重试 MAX_ATTEMPTS 次仍失败才放弃。

2026-12-02 再修（P001）：补发以前有个毛病——它在 `on_message` 最前面跑，
**绕过了回复闸门**，而且「24 小时内都算数」。于是昨晚十一点的「你睡了吗」
会在他今天中午说话时先蹦出来，再回他这句话；两个群同时补发时也不串行。
现在按优先级分层：

    回复（他这句话） > 仪式/纪念日 > 主动私聊 > 补发

补发的规矩：
- 只补 `MAX_AGE`（默认 45 分钟）以内的那一句，更早的直接丢掉并记一行日志；
- 发送走 `amo_gate.decide()`：和回复共用发送槽，跨群不会同时刷，最多等 1 秒；
- 补发成功记一次 `_mark_bot_initiated()`，她自己知道「我刚说过话」，下一句不会当没发生。

存储：kv 键 `amo_undelivered`，最多留 3 条。
"""

from __future__ import annotations

import asyncio
import time
import uuid

KV_KEY = "amo_undelivered"
#: 最多留几条（多了就不像「刚才想说的一句」了）
MAX_ITEMS = 3
#: 多久之内的还算数（秒）：纯存储的硬上限，防止 KV 里堆垃圾
TTL = 24 * 3600
#: 多久之内还值得补发（秒）：超过这个就是旧消息了，宁可丢
MAX_AGE = 45 * 60
#: 一条最多尝试几次（含第一次）
MAX_ATTEMPTS = 3
#: 失败退避基数（秒）：第 N 次失败后等 RETRY_BACKOFF * N
RETRY_BACKOFF = 90.0

_flush_lock = None


def _lock():
    global _flush_lock
    if _flush_lock is None:
        _flush_lock = asyncio.Lock()
    return _flush_lock


def _load(db):
    try:
        items = db.kv_get(KV_KEY, []) or []
    except Exception:
        return []
    return [item for item in items if isinstance(item, dict)]


def _save(db, items):
    try:
        db.kv_set(KV_KEY, list(items)[-MAX_ITEMS:])
        return True
    except Exception:
        return False


def _prepare(item, stamp):
    """补齐 2026-12-02 之后才有的字段（老数据也能继续补发）。"""
    item.setdefault("message_id", uuid.uuid4().hex)
    item.setdefault("created_at", float(item.get("ts") or stamp))
    item.setdefault("retry_count", 0)
    item.setdefault("next_retry_at", 0.0)
    return item


def _age(item, stamp) -> float:
    try:
        return float(stamp) - float((item or {}).get("ts") or 0)
    except (TypeError, ValueError):
        return float("inf")


def enqueue(db, umo, text, ts=None) -> bool:
    """存一条待补发的消息。"""
    content = str(text or "").strip()
    if not content:
        return False
    stamp = float(ts if ts is not None else time.time())
    items = _load(db)
    items.append(_prepare({"umo": str(umo or ""), "text": content, "ts": stamp}, stamp))
    return _save(db, items)


def stale_items(db, now=None, max_age: float = MAX_AGE) -> list:
    """只读：现在积压里已经过期的那些（诊断用）。"""
    stamp = float(now if now is not None else time.time())
    out = []
    for item in _load(db):
        _prepare(item, stamp)
        if _age(item, stamp) > float(max_age):
            out.append(item)
    return out


def drop_stale(db, now=None, max_age: float = MAX_AGE, log=None) -> int:
    """把过期（超过 max_age）的补发消息丢掉，return 丢掉几条。

    用户口径：旧消息不许发。昨晚的「你睡了吗」今早蹦出来，比不发还糟。
    """
    stamp = float(now if now is not None else time.time())
    items = _load(db)
    keep, dropped = [], []
    for item in items:
        _prepare(item, stamp)
        if _age(item, stamp) > float(max_age):
            dropped.append(item)
        else:
            keep.append(item)
    if not dropped:
        return 0
    _save(db, keep)
    if log is not None:
        try:
            log.info("[amo] %d 条补发消息已经过期（超过 %d 分钟），不发了"
                     % (len(dropped), int(float(max_age) // 60)))
        except Exception:
            pass
    return len(dropped)


def peek_for(db, umo, now=None, max_age: float = MAX_AGE) -> list:
    """看一眼某会话该补发的消息：不改队列，到点的、还新鲜、没过退避的才给。"""
    stamp = float(now if now is not None else time.time())
    key = str(umo or "")
    out = []
    for item in _load(db):
        _prepare(item, stamp)
        age = _age(item, stamp)
        if age > TTL:
            continue
        if age > float(max_age):
            continue
        if str(item.get("umo") or "") != key:
            continue
        if float(item.get("next_retry_at") or 0) > stamp:
            continue
        out.append(item)
    return out


def ack(db, message_id, now=None) -> bool:
    """发成功了才从队列里删掉这一条。"""
    items = _load(db)
    keep = [item for item in items
            if str(item.get("message_id") or "") != str(message_id or "")]
    if len(keep) == len(items):
        return False
    return _save(db, keep)


def fail(db, item, now=None, log=None) -> bool:
    """发送失败：留在队列里，记次数与下次重试时间；超过上限才丢。"""
    stamp = float(now if now is not None else time.time())
    message_id = str((item or {}).get("message_id") or "")
    items = _load(db)
    keep, dropped = [], False
    for row in items:
        if str(row.get("message_id") or "") != message_id:
            keep.append(row)
            continue
        row["retry_count"] = int(row.get("retry_count") or 0) + 1
        if row["retry_count"] >= MAX_ATTEMPTS:
            dropped = True
            continue
        row["last_error_at"] = stamp
        row["next_retry_at"] = stamp + RETRY_BACKOFF * row["retry_count"]
        keep.append(row)
    if dropped and log is not None:
        try:
            log.warning("[amo] 待补发消息重试 %d 次仍失败，放弃：%s"
                        % (MAX_ATTEMPTS, str((item or {}).get("text") or "")[:30]))
        except Exception:
            pass
    return _save(db, keep)


def pop_for(db, umo, now=None) -> list:
    """取出某个会话待补发的消息（过期的顺手清掉）。

    保留给旧调用方；**flush 已经不用它了**——先取走再发就是会丢消息的老 bug。
    """
    stamp = float(now if now is not None else time.time())
    key = str(umo or "")
    items = _load(db)
    fresh = [item for item in items if _age(item, stamp) <= TTL]
    keep, taken = [], []
    for item in fresh:
        if str(item.get("umo") or "") == key:
            taken.append(item)
        else:
            keep.append(item)
    if len(keep) != len(items) or taken:
        _save(db, keep)
    return taken


def all_items(db, now=None) -> list:
    """只读：看现在积压了什么（诊断用）。"""
    stamp = float(now if now is not None else time.time())
    return [item for item in _load(db) if _age(item, stamp) <= TTL]


def queue(plugin, umo, text, log=None) -> bool:
    """发不出去时存起来（plugin 上取 db）。"""
    db = getattr(plugin, "db", None)
    if db is None:
        return False
    ok = enqueue(db, umo, text)
    if ok and log is not None:
        try:
            log.info("[amo] 主动消息没发出去，先存着（等下次有事件上下文补发）：%s"
                     % str(text)[:30])
        except Exception:
            pass
    return ok


def _default_gate():
    """回复闸门；单测或非包加载时拿不到就返回 None（退化成直接发）。"""
    try:
        from . import amo_gate as gate
        return gate
    except Exception:
        pass
    try:
        from amo_core import amo_gate as gate  # type: ignore
        return gate
    except Exception:
        return None


async def flush(plugin, event, log=None, max_age: float = MAX_AGE, gate=None) -> int:
    """有事件上下文时补发（用 event.send，带 self_id，不会 ApiNotAvailable）。

    先 peek 再发，成功才 ack：一次失败不会把消息吃掉，下次有事件再试。
    只补 max_age 以内的；发送和回复共用闸门槽位，不跟这一轮的回答抢话筒。
    """
    db = getattr(plugin, "db", None)
    umo = str(getattr(event, "unified_msg_origin", "") or "")
    if db is None or not umo:
        return 0
    # 过期的先清掉：别让「昨晚那句」挂到明天
    drop_stale(db, max_age=max_age, log=log)
    lock = _lock()
    if lock.locked():
        return 0                     # 已经有一个 flush 在补发，别叠着发
    async with lock:
        items = peek_for(db, umo, max_age=max_age)
        if not items:
            return 0
        gate = gate if gate is not None else _default_gate()
        sent = 0
        for item in items:
            text = str(item.get("text") or "").strip()
            message_id = str(item.get("message_id") or "")
            if not text:
                ack(db, message_id)
                continue
            if gate is not None:
                try:
                    action, delay = gate.decide(umo, "", mention=True)
                    if action != "send":
                        continue
                    if delay > 0:
                        await asyncio.sleep(min(float(delay), 1.0))
                except Exception as exc:
                    logger_free_debug(log, "闸门判定失败（照旧发）: %s" % exc)
            try:
                try:
                    from astrbot.api.message_components import Plain
                    from astrbot.core.message.message_event_result import MessageChain
                    await event.send(MessageChain([Plain(text)]))
                except ImportError:
                    await event.send(text)
            except Exception as exc:
                fail(db, item, log=log)
                if log is not None:
                    log.warning("[amo] 补发失败，留在队列里等下次: %s: %r"
                                % (type(exc).__name__, exc))
                continue
            ack(db, message_id)
            sent += 1
            if gate is not None:
                try:
                    gate.mark_sent(umo)
                except Exception:
                    pass
            marker = getattr(plugin, "_mark_bot_initiated", None)
            if callable(marker):
                try:
                    marker(umo)      # 她自己知道「这句我刚说过」，下一句不会当没发生
                except Exception:
                    pass
            if log is not None:
                try:
                    log.info("[amo] 补发主动消息：%s" % text[:40])
                except Exception:
                    pass
        return sent


def logger_free_debug(log, message: str) -> None:
    """没有 logger 的调用方（单测）不该因为一句 debug 崩掉。"""
    if log is None:
        return
    try:
        log.debug("[amo] " + str(message))
    except Exception:
        pass


__all__ = ["KV_KEY", "MAX_ITEMS", "TTL", "MAX_AGE", "MAX_ATTEMPTS", "RETRY_BACKOFF",
           "enqueue", "peek_for", "ack", "fail", "pop_for", "all_items", "queue",
           "stale_items", "drop_stale", "flush"]
