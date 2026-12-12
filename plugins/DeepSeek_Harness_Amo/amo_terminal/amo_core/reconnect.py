# -*- coding: utf-8 -*-
"""断线补偿：OneBot 反向 WS 断开的那几十秒，群里/私聊收到的消息会被静默丢掉。

为什么需要（2026-12-03 现场）：AstrBot 11:42:58 重启，NapCat 的反向 WebSocket
到 11:43:28 才连回来；他 11:43:26 发的「群里有几个低等鱼」NapCat 收到了、
AstrBot 没收到，插件里连 `[来]` 都没有 —— 不是她决定不回，是消息根本没到。
NapCat 不缓存断线期间的消息，所以只能连回来以后自己去拉。

做法：
1. 心跳每 20 秒探一次 `get_login_info`（本地 NapCat，很便宜）；
2. 从「好」变成「坏」时记下断线起点，从「坏」变回「好」时触发一次补偿；
3. 用 `get_group_msg_history` / `get_friend_msg_history` 拉断线窗口里的消息；
4. 只把**叫她**的（@她 / 私聊 / 正文点到她名字）且 5 分钟以内的补回管线，
   其余只记日志 —— 迟到太久的回复比不回更糟；
5. 补回 = 重新构造 AstrBotMessage 交给平台适配器的 `handle_msg`，走完整条管线
   （唤醒 → 插件 → 模型 → 出口闸门），跟刚收到没有区别。

刻意不做的事：不补发旧消息、不重放自己的消息、同一 message_id 只补一次。
"""

from __future__ import annotations

import asyncio
import time

PROBE_INTERVAL = 20.0        # 多久探一次连接（秒）
REPLAY_MAX_AGE = 300.0       # 超过 5 分钟的只记日志，不补回
WINDOW_MAX = 1800.0          # 最多回看 30 分钟（防止停机一天后翻旧账）
MAX_REPLAY = 2               # 一次重连最多补几条（多了像刷屏）
SEEN_KEY = "amo_backfill_seen"
SEEN_TTL = 6 * 3600.0

#: 非文字段落的占位（生图/语音这些补不回原文，给个标记就够）
SEG_PLACEHOLDER = {
    "image": "[图片]",
    "record": "[语音]",
    "video": "[视频]",
    "file": "[文件]",
    "face": "[表情]",
    "mface": "[表情]",
}


def _segments(raw) -> list:
    msg = (raw or {}).get("message")
    if isinstance(msg, list):
        return [seg for seg in msg if isinstance(seg, dict)]
    return []


def segment_text(raw) -> str:
    """把 OneBot 消息段拼成她看得懂的纯文本（@/引用不算正文）。"""
    parts = []
    for seg in _segments(raw):
        kind = str(seg.get("type") or "")
        data = seg.get("data") if isinstance(seg.get("data"), dict) else {}
        if kind == "text":
            parts.append(str(data.get("text") or ""))
        elif kind in SEG_PLACEHOLDER:
            parts.append(SEG_PLACEHOLDER[kind])
    return "".join(parts).strip()


def at_targets(raw) -> set:
    """这条消息 @ 了谁（QQ 号字符串）。"""
    out = set()
    for seg in _segments(raw):
        if str(seg.get("type") or "") != "at":
            continue
        data = seg.get("data") if isinstance(seg.get("data"), dict) else {}
        qq = str(data.get("qq") or "").strip()
        if qq and qq != "all":
            out.add(qq)
    return out


def parse_item(raw, group_id=None, friend_id=None) -> dict | None:
    """把 get_*_msg_history 里的一条整理成统一结构；认不出就 None。"""
    if not isinstance(raw, dict):
        return None
    mid = str(raw.get("message_id") or raw.get("real_id") or "").strip()
    sender = raw.get("sender") if isinstance(raw.get("sender"), dict) else {}
    uid = str(sender.get("user_id") or raw.get("user_id") or "").strip()
    try:
        ts = float(raw.get("time") or 0)
    except (TypeError, ValueError):
        ts = 0.0
    text = segment_text(raw)
    if not mid or not ts:
        return None
    gid = str(group_id or raw.get("group_id") or "").strip()
    return {
        "message_id": mid,
        "uid": uid,
        "name": str(sender.get("card") or sender.get("nickname") or uid),
        "text": text,
        "ts": ts,
        "group_id": gid,
        "friend_id": str(friend_id or "").strip() if not gid else "",
        "at": at_targets(raw),
        "raw": raw,
    }


def is_for_me(item, self_id: str, aliases=()) -> bool:
    """这条是不是在叫她：私聊 / @她 / 正文里点了她的名字。"""
    if not item:
        return False
    if item.get("friend_id"):
        return True
    if self_id and self_id in (item.get("at") or set()):
        return True
    text = str(item.get("text") or "")
    return any(alias and alias in text for alias in aliases)


def _load_seen(plugin) -> dict:
    try:
        rows = plugin.db.kv_get(SEEN_KEY, {}) or {}
    except Exception:
        return {}
    if isinstance(rows, dict):
        return {str(k): float(v or 0) for k, v in rows.items()}
    return {}


def _save_seen(plugin, seen: dict, now: float) -> None:
    keep = {k: v for k, v in seen.items() if now - float(v or 0) <= SEEN_TTL}
    try:
        plugin.db.kv_set(SEEN_KEY, keep)
    except Exception:
        pass


def _platform_inst(plugin):
    """拿到 aiocqhttp 平台实例（没有事件也能取 bot 和 meta）。"""
    try:
        insts = plugin.context.platform_manager.get_insts()
    except Exception:
        return None
    for inst in insts or []:
        try:
            meta = inst.meta() if callable(getattr(inst, "meta", None)) else None
        except Exception:
            meta = None
        name = str(getattr(meta, "name", "") or "")
        if name and name != "aiocqhttp":
            continue
        if callable(getattr(inst, "handle_msg", None)):
            return inst
    return None


def build_message(item, self_id: str):
    """把补回来的消息造成 AstrBotMessage（导入失败就让调用方跳过）。"""
    from astrbot.api.message_components import At, Plain
    from astrbot.api.platform import Group, MessageMember
    from astrbot.core.platform.astrbot_message import AstrBotMessage
    from astrbot.core.platform.message_type import MessageType

    raw = item.get("raw") or {}
    msg = AstrBotMessage()
    msg.self_id = str(self_id or "")
    msg.message_id = str(item.get("message_id") or "")
    msg.timestamp = int(item.get("ts") or time.time())
    msg.raw_message = raw
    msg.sender = MessageMember(user_id=str(item.get("uid") or ""),
                               nickname=str(item.get("name") or ""))
    chain = []
    for seg in _segments(raw):
        kind = str(seg.get("type") or "")
        data = seg.get("data") if isinstance(seg.get("data"), dict) else {}
        if kind == "at":
            qq = str(data.get("qq") or "")
            if qq:
                chain.append(At(qq=qq))
        elif kind == "text":
            text = str(data.get("text") or "")
            if text:
                chain.append(Plain(text=text))
        elif kind in SEG_PLACEHOLDER:
            chain.append(Plain(text=SEG_PLACEHOLDER[kind]))
    if not chain:
        chain.append(Plain(text=str(item.get("text") or "")))
    msg.message = chain
    msg.message_str = str(item.get("text") or "")
    if item.get("group_id"):
        msg.type = MessageType.GROUP_MESSAGE
        msg.group = Group(group_id=str(item.get("group_id") or ""))
        msg.session_id = str(item.get("group_id") or "")
    else:
        msg.type = MessageType.FRIEND_MESSAGE
        msg.group = None
        msg.session_id = str(item.get("uid") or "")
    return msg


class ReconnectWatcher:
    """连接状态机 + 断线补偿。心跳里调 `tick(plugin)`，内部自己节流。"""

    def __init__(self, log=None):
        self.log = log
        self.ok = None                 # None=还没探过
        self.last_probe = 0.0
        self.down_since = 0.0
        self.busy = False
        self.checked = False           # 只读自检只做一次

    def _debug(self, text):
        if self.log is not None:
            try:
                self.log.debug("[amo] " + text)
            except Exception:
                pass

    def _info(self, text):
        if self.log is not None:
            try:
                self.log.info("[amo] " + text)
            except Exception:
                pass

    async def _probe(self, inst, timeout=6.0):
        bot = None
        try:
            bot = inst.get_client()
        except Exception:
            return None, None
        if bot is None:
            return None, None
        try:
            data = await asyncio.wait_for(bot.call_action("get_login_info"), timeout)
        except Exception:
            return None, None
        if not isinstance(data, dict):
            return bot, None
        return bot, data

    async def tick(self, plugin) -> int:
        now = time.time()
        if now - self.last_probe < PROBE_INTERVAL:
            return 0
        self.last_probe = now
        inst = _platform_inst(plugin)
        if inst is None:
            return 0
        bot, login = await self._probe(inst)
        up = bot is not None and login is not None
        if not up:
            if self.ok is not False:
                self._debug("OneBot 连接不可用，开始记断线窗口")
            if self.ok is None:
                self.ok = False
                self.down_since = now
            elif self.ok:
                # 刚刚掉线：窗口从最后一次探测成功算起
                self.down_since = max(self.down_since, now - PROBE_INTERVAL * 2)
            self.ok = False
            return 0
        if self.ok is None:
            self.ok = True                  # 第一次探到：只记状态，不补
            self.down_since = 0.0
            if not self.checked:
                self.checked = True
                await self.selfcheck(plugin, bot)
            return 0
        if self.ok:
            return 0                        # 一直好着
        # 坏 → 好：补一次
        self.ok = True
        if not self.checked:                 # 启动时适配器还没连上，会走到这里
            self.checked = True
            await self.selfcheck(plugin, bot)
        since = self.down_since or (now - WINDOW_MAX)
        self.down_since = 0.0
        gap = max(0.0, now - since)
        if gap < PROBE_INTERVAL * 2:
            return 0
        self._info("OneBot 连接恢复（断了约 %d 秒），检查断线期间漏掉的消息" % int(gap))
        if self.busy:
            return 0
        self.busy = True
        try:
            return await self.backfill(plugin, inst, bot, login, since, now)
        finally:
            self.busy = False


    async def selfcheck(self, plugin, bot) -> None:
        """连上时做一次只读自检：历史接口在不在（不进管线、不补消息）。"""
        targets = self._targets(plugin, time.time())
        if not targets:
            self._debug("历史接口自检跳过：还没有最近会话")
            return
        target = targets[0]
        where = target.get("group_id") or target.get("uid")
        rows = await self._history(bot, target, count=1)
        if rows:
            self._info("历史接口可用（%s，返回 %d 条），断线补偿待命" % (where, len(rows)))
        else:
            self._debug("历史接口没返回数据（%s），断线补偿可能不可用" % (where,))

    async def _history(self, bot, item, count=20):
        try:
            if item.get("group_id"):
                payload = await asyncio.wait_for(
                    bot.call_action("get_group_msg_history",
                                    group_id=int(item["group_id"]), count=count), 8.0)
            else:
                payload = await asyncio.wait_for(
                    bot.call_action("get_friend_msg_history",
                                    user_id=int(item["uid"]), count=count), 8.0)
        except Exception as exc:
            self._debug("拉历史消息失败（%s）：%s" % (item.get("group_id") or item.get("uid"), exc))
            return []
        if isinstance(payload, dict):
            rows = payload.get("messages") or payload.get("data") or []
        elif isinstance(payload, list):
            rows = payload
        else:
            rows = []
        return [row for row in rows if isinstance(row, dict)]

    #: 社交圈名单存在这个 kv 键里（circle.py::CIRCLE_KEY）
    CIRCLE_KEY = "social_circle_v1"

    def _targets(self, plugin, now):
        """要查的会话：上一次说话的会话 + 社交圈里的群（最多 6 个）。

        不能靠 db.recent_umos()：这个插件的 messages 表是空的（真实聊天记录在
        记忆插件的库里），2026-12-03 启动自检就因此报「还没有最近会话」。
        """
        out, seen = [], set()

        def add(umo):
            text = str(umo or "").strip()
            parts = text.split(":")
            if len(parts) < 3:
                return
            kind, sid = parts[1], parts[2]
            if kind == "GroupMessage" and sid and ("g:" + sid) not in seen:
                seen.add("g:" + sid)
                out.append({"group_id": sid, "umo": text})
            elif kind == "FriendMessage" and sid and ("f:" + sid) not in seen:
                seen.add("f:" + sid)
                out.append({"uid": sid, "umo": text})

        add(getattr(plugin, "_last_umo", ""))
        try:
            data = plugin.db.kv_get(self.CIRCLE_KEY, {}) or {}
        except Exception:
            data = {}
        groups = data.get("groups") if isinstance(data, dict) else None
        for row in list(groups or []):
            if not isinstance(row, dict):
                continue
            gid = str(row.get("id") or row.get("group_id") or "").strip()
            if gid and ("g:" + gid) not in seen:
                seen.add("g:" + gid)
                out.append({"group_id": gid})
            if len(out) >= 6:
                break
        return out

    async def backfill(self, plugin, inst, bot, login, since, now) -> int:
        self_id = str((login or {}).get("user_id") or "")
        nick = str((login or {}).get("nickname") or "")
        aliases = set()
        for value in (getattr(plugin, "bot_name", ""), nick):
            if value:
                aliases.add(str(value))
        for value in getattr(plugin, "bot_aliases", None) or []:
            if value:
                aliases.add(str(value))
        cutoff = max(float(since), float(now) - WINDOW_MAX)
        seen = _load_seen(plugin)
        replayed = 0
        skipped = 0
        for target in self._targets(plugin, now):
            rows = await self._history(bot, target)
            for raw in rows:
                item = parse_item(raw, group_id=target.get("group_id"),
                                  friend_id=target.get("uid"))
                if item is None or item["ts"] < cutoff - 2:
                    continue
                if self_id and item["uid"] == self_id:
                    continue
                if item["message_id"] in seen:
                    continue
                age = now - item["ts"]
                if age > REPLAY_MAX_AGE:
                    skipped += 1
                    continue
                if not is_for_me(item, self_id, aliases):
                    continue
                if replayed >= MAX_REPLAY:
                    skipped += 1
                    continue
                if await self._replay(inst, item, self_id):
                    replayed += 1
                    seen[item["message_id"]] = now
        if replayed or skipped:
            self._info("断线补偿：补回 %d 条，跳过 %d 条（超时/超出上限）" % (replayed, skipped))
        _save_seen(plugin, seen, now)
        return replayed

    async def _replay(self, inst, item, self_id) -> bool:
        try:
            msg = build_message(item, self_id)
        except Exception as exc:
            self._debug("补回消息构造失败：%s" % exc)
            return False
        try:
            await inst.handle_msg(msg)
        except Exception as exc:
            self._debug("补回消息投递失败：%s" % exc)
            return False
        self._info("补回断线期间的一条：%s：%s" % (item.get("name") or "?",
                                              str(item.get("text") or "")[:40]))
        return True


__all__ = ["ReconnectWatcher", "parse_item", "segment_text", "at_targets",
           "is_for_me", "build_message", "PROBE_INTERVAL", "REPLAY_MAX_AGE"]
