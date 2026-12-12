# -*- coding: utf-8 -*-
"""插件唯一入口：把身份库、改昵称、对账包成一个对象。

插件侧只通过 ``amo_core/social_link.py`` 懒加载这里的实例，所以：

- 插件加载失败 / 这个包被删掉时，主流程照常跑（社会功能降级为无）；
- 这里持有自己的 SQLite 连接，不碰 AmoDB 的连接和锁。
"""

from __future__ import annotations

import base64
import logging
import os
import time
from typing import Any, Optional

from .identity.identity_manager import IdentityManager
from .identity.identity_sync import IdentitySync, QQProfileClient
from .identity.nickname_manager import NicknameManager, NicknameResult
from .qzone.comment_manager import CommentManager
from .qzone.feed_publisher import FeedPublisher
from .qzone.feed_reader import FeedReader
from .qzone.like_manager import LikeManager
from .qzone.privacy_filter import PrivacyFilter
from .qzone.qzone_adapter import QZoneAdapter
from .scheduler.social_decision import SocialDecision
from .scheduler.social_scheduler import SocialScheduler
from .storage.identity_repository import IdentityRepository
from .storage.social_db import SocialDB
from .storage.social_repository import SocialRepository

logger = logging.getLogger("amo_social")


class SocialCore:
    TICK_MIN_SECONDS = 60.0

    def __init__(self, plugin, data_dir=None):
        self.plugin = plugin
        if not data_dir:
            db_path = str(getattr(getattr(plugin, "db", None), "path", "") or "")
            data_dir = os.path.dirname(db_path) if db_path else os.getcwd()
        self.data_dir = data_dir
        self.db = SocialDB(data_dir)
        self.identity_repo = IdentityRepository(self.db)
        self.social_repo = SocialRepository(self.db)
        self.manager = IdentityManager(self.identity_repo)
        self.client = QQProfileClient(self._client)
        self.nicknames = NicknameManager(self.manager, self.client)
        self.sync = IdentitySync(
            self.manager, self.nicknames, self.client,
            min_interval=max(60.0, self.cfg_int("social_identity_sync_minutes", 30) * 60.0),
        )
        self._last_tick = 0.0
        self._last_feed_poll = 0.0
        self._account_id = ""
        self._aliases_merged: dict[str, tuple] = {}
        # QQ 空间：适配层只负责「怎么调」，业务判断在 reader/publisher/manager 里
        self.qzone = QZoneAdapter(self._client)
        self.privacy = PrivacyFilter(self._privacy_words())
        self.feed_reader = FeedReader(self.qzone, self.social_repo)
        self.publisher = FeedPublisher(self.qzone, self.social_repo,
                                       account_id_provider=lambda: self.self_uid,
                                       privacy=self.privacy)
        self.likes = LikeManager(self.qzone, self.social_repo,
                                 account_id_provider=lambda: self.self_uid)
        self.comments = CommentManager(self.qzone, self.social_repo,
                                       account_id_provider=lambda: self.self_uid,
                                       privacy=self.privacy)
        # 决策只回答「要不要」；执行、预算、判重、隐私都在 scheduler 里
        self.decision = SocialDecision(self._llm_call)
        self.scheduler = SocialScheduler(self)

    # ---------- 配置（插件不在也给默认值，方便宿主机测试） ----------
    def _call(self, name, key, default):
        func = getattr(self.plugin, name, None)
        if not callable(func):
            return default
        try:
            return func(key, default)
        except Exception:
            return default

    def cfg_bool(self, key, default=False) -> bool:
        return bool(self._call("cfg_bool", key, default))

    def cfg_int(self, key, default=0) -> int:
        try:
            return int(self._call("cfg_int", key, default))
        except Exception:
            return int(default)

    def cfg_str(self, key, default="") -> str:
        return str(self._call("cfg_str", key, default))

    @property
    def enabled(self) -> bool:
        return self.cfg_bool("social_enabled", True)

    # ---------- 账号 ----------
    @property
    def self_uid(self) -> str:
        for attr in ("_social_self_uid", "_self_nickname_uid"):
            try:
                value = str(getattr(self.plugin, attr, "") or "")
            except Exception:
                value = ""
            if value:
                return value
        if self._account_id:
            return self._account_id
        # 刚重启、还没有消息进来时（插件属性为空），用身份库里唯一的账号兜底，
        # 否则空间轮询和对账会因为「不知道自己是谁」永远 no_account。
        try:
            rows = self.db.query("SELECT account_id FROM amo_identity ORDER BY id ASC LIMIT 2")
            if len(rows) == 1:
                self._account_id = str(rows[0].get("account_id") or "")
        except Exception:
            self._account_id = ""
        return self._account_id

    def _persona_name(self) -> str:
        for attr in ("persona_name", "bot_name"):
            value = str(getattr(self.plugin, attr, "") or "").strip()
            if value:
                return value
        return ""

    def _persona_aliases(self) -> list[str]:
        values = getattr(self.plugin, "bot_aliases", None) or []
        return [str(item).strip() for item in values if str(item).strip()]

    def _observed_nickname(self) -> str:
        # 只认 get_login_info 拿到的真实 QQ 昵称。bot_name 是人格名（沈晓沫），
        # 拿它建身份会把「沈晓沫」误记成历史昵称。
        return str(getattr(self.plugin, "_self_nickname", "") or "").strip()

    # ---------- OneBot 客户端 ----------
    async def _client(self):
        bot = getattr(self.plugin, "_social_bot", None)
        if bot is not None and callable(getattr(bot, "call_action", None)):
            return bot
        ctx = getattr(self.plugin, "context", None)
        manager = getattr(ctx, "platform_manager", None)
        for inst in list(getattr(manager, "platform_insts", None) or []):
            meta = None
            try:
                meta = inst.meta()
            except Exception:
                meta = getattr(inst, "metadata", None)
            if str(getattr(meta, "name", "") or "") != "aiocqhttp":
                continue
            getter = getattr(inst, "get_client", None)
            if not callable(getter):
                continue
            try:
                client = getter()
            except Exception:
                continue
            if client is not None:
                return client
        return None

    # ---------- 身份 ----------
    def ensure_identity(self, uid="", nickname="", persona_name="") -> Any:
        uid = str(uid or self.self_uid)
        nickname = str(nickname or self._observed_nickname())
        if not uid or not nickname:
            return None
        identity = self.manager.identity(uid)
        if identity is None:
            identity = self.manager.ensure(uid, nickname, persona_name=persona_name or self._persona_name())
        aliases = self._persona_aliases()
        if aliases:
            key = tuple(aliases)
            if self._aliases_merged.get(uid) != key:
                self.manager.merge_preferred(uid, aliases, source="plugin")
                self._aliases_merged[uid] = key
        return self.manager.identity(uid) or identity

    def identity_names(self) -> list[str]:
        try:
            identity = self.ensure_identity()
            if identity is None:
                return []
            return self.manager.names(identity.account_id)
        except Exception as exc:
            logger.debug("[social] 取身份名字失败: %s", exc)
            return []

    def identity_line(self, uid, qq_nick="", persona_name="", text="") -> str:
        """正常聊天只给必要的 1~2 行：刚改过名，或这句话提到了旧名字。"""
        try:
            identity = self.ensure_identity(uid, qq_nick, persona_name)
            if identity is None:
                return ""
            lines = []
            for event in self.identity_repo.undisclosed_events(identity.account_id, limit=1):
                old = str(event.get("old_value") or "").strip()
                new = str(event.get("new_value") or "").strip()
                if old and new:
                    lines.append("【你的名字】你以前叫「%s」，现在 QQ 昵称是「%s」；"
                                 "旧名字别人喊你也是在喊你。" % (old, new))
                elif new:
                    lines.append("【你的名字】你的 QQ 昵称现在是「%s」。" % new)
                self.identity_repo.mark_notified(int(event["id"]))
            body = str(text or "")
            if body:
                for alias, alias_type in self.manager.alias_types(identity.account_id).items():
                    if alias_type != "historical" or not alias:
                        continue
                    if alias == identity.current_nickname or alias not in body:
                        continue
                    lines.append("【你的名字】「%s」是你以前的名字，别人这么叫你也是在叫你；"
                                 "你现在叫「%s」。" % (alias, identity.current_nickname))
                    break
            return "\n".join(lines[:2])
        except Exception as exc:
            logger.debug("[social] 身份行生成失败: %s", exc)
            return ""

    async def change_nickname(self, new_nickname, *, source="self_initiated",
                              reason="", request_id=None) -> NicknameResult:
        uid = self.self_uid
        if not uid:
            return NicknameResult(False, "unavailable", new_nickname=str(new_nickname or ""),
                                  reason="还不知道自己的 QQ 号")
        result = await self.nicknames.change(uid, new_nickname, source=source,
                                             reason=reason, request_id=request_id)
        # 注意：不改 bot_name。人格名叫什么归人格管，QQ 昵称只是账号昵称，
        # 两个混在一起会让「你是谁」那行自相矛盾。
        return result

    async def change_avatar(self, image_bytes) -> dict:
        """换 QQ 头像：base64 直接丢给 NapCat，成功后记下时间（给「用太久了」用）。"""
        uid = self.self_uid
        if not uid:
            return {"ok": False, "reason": "还不知道自己的 QQ 号"}
        raw = bytes(image_bytes or b"")
        if not raw:
            return {"ok": False, "reason": "没有图片数据"}
        try:
            await self.client.set_avatar(
                "base64://" + base64.b64encode(raw).decode("ascii"))
        except Exception as exc:
            logger.warning("[social] 换头像失败: %s", exc)
            return {"ok": False, "reason": "调用失败：%s" % exc}
        try:
            self.social_repo.kv_set("avatar_changed_ts", time.time())
        except Exception as exc:
            logger.debug("[social] 记头像时间失败: %s", exc)
        logger.info("[social] 头像已换（%d 字节）", len(raw))
        return {"ok": True, "bytes": len(raw)}

    def avatar_age_days(self):
        """这张头像用了多少天；没记录过就按建身份那天算，都没有就 None。"""
        ts = 0.0
        try:
            ts = float(self.social_repo.kv_get("avatar_changed_ts", 0) or 0)
        except Exception:
            ts = 0.0
        if not ts:
            try:
                boot = (self.identity_repo.events(self.self_uid, limit=1,
                                                 event_types=["identity_created"])
                        if self.self_uid else [])
                ts = float(boot[0].get("created_ts") or 0) if boot else 0.0
            except Exception:
                ts = 0.0
        if not ts:
            return None
        return round((time.time() - ts) / 86400, 1)

    async def _llm_call(self, kind, system, prompt) -> str:
        llm = getattr(self.plugin, "llm", None)
        if llm is None or not callable(getattr(llm, "chat_raw", None)):
            logger.warning("[social] 决策模型不可用（plugin.llm.chat_raw 不存在）")
            return ""
        umo = str(getattr(self.plugin, "_last_umo", "") or "")
        return await llm.chat_raw(umo, system, prompt, kind=kind)

    def _tz(self):
        name = str(getattr(self.plugin, "timezone_name", "") or "")
        if not name:
            return None
        try:
            from zoneinfo import ZoneInfo
            return ZoneInfo(name)
        except Exception:
            return None

    def day_start_ts(self) -> float:
        """她所在时区的今天 0 点（容器常跑 UTC，不能直接减 86400）。"""
        try:
            from datetime import datetime, timezone as _dt_timezone
            zone = self._tz()
            # 拿不到插件时区就显式用 UTC，不用服务器本地时间（容器常跑 UTC）
            now = datetime.now(zone) if zone else datetime.now(_dt_timezone.utc)
            return now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        except Exception:
            return time.time() - 86400

    def today_key(self) -> str:
        try:
            from datetime import datetime, timezone as _dt_timezone
            zone = self._tz()
            now = datetime.now(zone) if zone else datetime.now(_dt_timezone.utc)
            return now.strftime("%Y-%m-%d")
        except Exception:
            return time.strftime("%Y-%m-%d")

    def life_lines(self) -> list[str]:
        """给决策模型的生活切片：只给事实，不给人格长文。"""
        lines: list[str] = []
        state = getattr(self.plugin, "state", None)
        if state is None:
            return lines
        try:
            snap = state.snapshot() or {}
            activity = snap.get("activity") or {}
            text = str(activity.get("activity") or "").strip()
            place = str(activity.get("place") or "").strip()
            if text:
                lines.append("正在：%s%s" % (text, ("（%s）" % place) if place else ""))
            if snap.get("datetime_text"):
                lines.append("现在：%s" % snap.get("datetime_text"))
            if snap.get("weather_text"):
                lines.append("天气：%s" % snap.get("weather_text"))
        except Exception as exc:
            logger.debug("[social] 取状态切片失败: %s", exc)
        try:
            mood = str(state.mental_text() or "").strip()
            if mood:
                lines.append("心情：%s" % mood)
        except Exception:
            pass
        try:
            diary = str(self.plugin.db.kv_get("last_diary_line", "") or "").strip()
            if diary:
                lines.append("最近写的：%s" % diary[:80])
        except Exception:
            pass
        return lines[:6]

    def _privacy_words(self) -> list[str]:
        raw = self.cfg_str("social_privacy_extra_words", "")
        return [item.strip() for item in str(raw or "").replace("，", ",").split(",")
                if item.strip()]

    # ---------- 心跳 ----------
    async def tick(self, force=False) -> dict[str, Any]:
        if not self.enabled:
            return {"ok": True, "action": "disabled"}
        now = time.time()
        if not force and (now - self._last_tick) < self.TICK_MIN_SECONDS:
            return {"ok": True, "action": "throttled"}
        self._last_tick = now
        result = await self.sync.sync(
            None,
            persona_name=self._persona_name(),
            persona_aliases=self._persona_aliases(),
            force=bool(force),
        )
        if result.get("account_id"):
            self._account_id = str(result.get("account_id") or "")
        # QQ 空间动态轮询：只读、只缓存，发不发由调度器决定（第 5 步）
        if self.cfg_bool("social_feed_poll_enabled", True):
            interval = max(300, self.cfg_int("social_feed_poll_minutes", 20) * 60)
            if force or (time.time() - self._last_feed_poll) >= interval:
                polled = await self.feed_reader.poll(count=5)
                result["qzone"] = polled
                # 只有成功才排下一次；失败 5 分钟后重试。
                # 启动瞬间反向 WS 还没连上，第一次几乎必然 ApiNotAvailable，
                # 以前失败也把时钟推到 20 分钟后，等于半天看不到一次。
                if polled.get("ok"):
                    self._last_feed_poll = time.time()
                else:
                    self._last_feed_poll = time.time() - interval + 300
        if self.cfg_bool("social_scheduler_enabled", True):
            try:
                result["social"] = await self.scheduler.tick()
            except Exception as exc:
                logger.warning("[social] 社交调度失败: %s", exc)
                result["social"] = {"error": str(exc)}
        return result

    def snapshot(self) -> dict[str, Any]:
        uid = self.self_uid
        if not uid:
            return {}
        try:
            return self.manager.snapshot(uid)
        except Exception as exc:
            return {"error": str(exc)}
