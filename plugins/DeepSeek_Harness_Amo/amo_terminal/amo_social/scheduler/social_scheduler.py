# -*- coding: utf-8 -*-
"""自主社交调度：挂在现有心跳里，不新增调度器。

每次 tick 只做三件可能的事：

1. 发说说（有预算、有最小间隔、有判重、有隐私闸门）；
2. 给新动态点赞/评论（每条只处理一次，自己的动态跳过）；
3. 改昵称（有 45 天下限、校验、确认后落库）。

模型只回答「要不要」，执行与约束全在确定性代码里。
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from ..identity.nickname_manager import NicknameManager

logger = logging.getLogger("amo_social")


class SocialScheduler:
    def __init__(self, core):
        self.core = core
        self.repo = core.social_repo
        self._last_publish_check = 0.0
        self._last_interact_check = 0.0
        self._last_nickname_check = 0.0

    # ---------- 入口 ----------
    async def tick(self) -> dict[str, Any]:
        if not self.core.enabled or not self.core.cfg_bool("social_scheduler_enabled", True):
            return {"skipped": "disabled"}
        now = time.time()
        result: dict[str, Any] = {}
        publish_every = max(30, self.core.cfg_int("social_post_check_minutes", 180)) * 60
        interact_every = max(15, self.core.cfg_int("social_interact_check_minutes", 60)) * 60
        if now - self._last_publish_check >= publish_every:
            self._last_publish_check = now
            result["publish"] = await self._maybe_publish()
        if now - self._last_interact_check >= interact_every:
            self._last_interact_check = now
            result["interactions"] = await self._maybe_interact()
        if now - self._last_nickname_check >= 6 * 3600:
            self._last_nickname_check = now
            result["nickname"] = await self._maybe_rename()
        if result:
            # 每一轮真正做了判断才记一行，方便排「它到底跑没跑」
            logger.info("[social] 调度：%s", str(result)[:400])
        return result

    # ---------- 小工具 ----------
    def _account(self) -> str:
        try:
            return str(self.core.self_uid or "")
        except Exception:
            return ""

    def _published_today(self) -> list:
        account = self._account()
        if not account:
            return []
        day_start = self.core.day_start_ts()
        return [row for row in self.repo.recent_published(account, limit=20)
                if float(row.get("created_ts") or 0) >= day_start]

    # ---------- 发说说 ----------
    async def _maybe_publish(self) -> dict[str, Any]:
        if not self.core.cfg_bool("social_autopost_enabled", True):
            return {"skipped": "autopost_off"}
        account = self._account()
        if not account:
            return {"skipped": "no_account"}
        # 2026-12-04：日程说这一格不适合社交（睡觉/上班/路上）就先不发；
        # 开关默认开，关掉退回纯「每天最多几条」的旧逻辑。
        if self.core.cfg_bool("social_follow_behavior", True):
            try:
                activity = self.core.plugin.state.current_activity() or {}
                behavior = activity.get("behavior") or {}
                if isinstance(behavior, dict) and not behavior.get("social", True):
                    return {"skipped": "scene_not_social",
                            "scene": str(activity.get("activity") or "")[:20]}
            except Exception:
                pass
        max_per_day = max(0, self.core.cfg_int("social_post_daily_max", 1))
        published = self._published_today()
        if len(published) >= max_per_day:
            return {"skipped": "daily_max", "count": len(published)}
        gap = max(1, self.core.cfg_int("social_post_min_interval_hours", 6)) * 3600
        if published and (time.time() - float(published[0].get("created_ts") or 0)) < gap:
            return {"skipped": "min_gap"}
        identity = self.core.manager.identity(account, refresh=True)
        if identity is None:
            return {"skipped": "no_identity"}
        decision = await self.core.decision.decide_publish(identity, self.core.life_lines())
        if decision.action != "publish" or decision.confidence < 0.70:
            return {"action": "skip", "reason": decision.reason,
                    "confidence": decision.confidence}
        result = await self.core.publisher.publish(
            decision.content, source="amo_auto", reason=decision.reason,
            request_id="auto:%s:%s" % (account, self.core.today_key()),
        )
        return result.to_dict()

    # ---------- 点赞 / 评论 ----------
    async def _maybe_interact(self) -> list[dict[str, Any]]:
        if not self.core.cfg_bool("social_interact_enabled", True):
            return [{"skipped": "interact_off"}]
        account = self._account()
        if not account:
            return [{"skipped": "no_account"}]
        day_start = self.core.day_start_ts()
        likes_left = max(0, self.core.cfg_int("social_like_daily_max", 3)) - \
            self.repo.count_interactions(account, action="like", since_ts=day_start)
        comments_left = max(0, self.core.cfg_int("social_comment_daily_max", 2)) - \
            self.repo.count_interactions(account, action="comment", since_ts=day_start)
        identity = self.core.manager.identity(account)
        if identity is None:
            return [{"skipped": "no_identity"}]
        out = []
        for row in self.repo.unhandled_feeds(limit=3):
            key = str(row.get("external_feed_id") or "")
            try:
                if (not str(row.get("uin") or "")
                        or key.startswith("advertisement")):
                    # 广告位/空账号：不值得花一次模型调用
                    out.append({"feed": key, "skipped": "ad_or_empty"})
                    continue
                if str(row.get("uin") or "") == account:
                    out.append({"feed": key, "skipped": "own_feed"})
                    continue
                published_ts = float(row.get("published_ts") or 0)
                if published_ts and (time.time() - published_ts) > 48 * 3600:
                    out.append({"feed": key, "skipped": "too_old"})
                    continue
                content = str(row.get("content") or "").strip()
                if len(content) < 4:
                    out.append({"feed": key, "skipped": "empty"})
                    continue
                if isinstance(row.get("raw"), str):
                    try:
                        feed = json.loads(row.get("raw") or "{}")
                    except Exception:
                        feed = {}
                else:
                    feed = dict(row)
                feed.setdefault("external_feed_id", key)
                feed.setdefault("tid", str(row.get("tid") or ""))
                feed.setdefault("uin", str(row.get("uin") or ""))
                feed.setdefault("published_ts", int(published_ts))
                decision = await self.core.decision.decide_interaction(feed, identity)
                if decision.action == "like" and likes_left > 0:
                    result = await self.core.likes.like(feed)
                    likes_left -= 1 if result.ok else 0
                    out.append({"feed": key, "action": "like", "status": result.status})
                elif decision.action == "comment" and comments_left > 0 and decision.content:
                    result = await self.core.comments.comment(feed, decision.content)
                    comments_left -= 1 if result.ok else 0
                    out.append({"feed": key, "action": "comment", "status": result.status})
                else:
                    out.append({"feed": key, "action": "skip",
                                "reason": decision.reason,
                                "confidence": decision.confidence})
            except Exception as exc:
                logger.warning("[social] 处理动态失败（%s）: %s", key, exc)
                out.append({"feed": key, "error": str(exc)})
            finally:
                if key:
                    self.repo.mark_feed_handled(key)
        return out

    # ---------- 改昵称 ----------
    async def _maybe_rename(self) -> dict[str, Any]:
        if not self.core.cfg_bool("social_nickname_autonomy", True):
            return {"skipped": "autonomy_off"}
        account = self._account()
        if not account:
            return {"skipped": "no_account"}
        identity = self.core.manager.identity(account, refresh=True)
        if identity is None:
            return {"skipped": "no_identity"}
        # 2026-12-04 用户口径：昵称跟名字不是一回事，别人一周改两三次也正常，
        # 别再拿天数把她挡在模型外面。天数只当信息喂给她自己判断；
        # 配置 >0 时才当硬下限（默认 0 = 不限）。
        min_days = max(0, self.core.cfg_int("social_nickname_min_days", 0))
        changes = [event for event in self.core.identity_repo.events(
            account, limit=20, event_types=["nickname_changed"]) if event.get("status") == "done"]
        baseline_ts = float(changes[0].get("created_ts") or 0) if changes else 0.0
        if not baseline_ts:
            boot = self.core.identity_repo.events(account, limit=5,
                                                  event_types=["identity_created"])
            if boot:
                baseline_ts = float(boot[0].get("created_ts") or 0)
        days_since = round((time.time() - baseline_ts) / 86400, 1) if baseline_ts else None
        if min_days and days_since is not None and days_since < min_days:
            return {"skipped": "floor", "days_left": round(min_days - days_since, 1)}
        decision = await self.core.decision.decide_nickname(
            identity, self.core.life_lines(), days_since=days_since)
        if not decision.change:
            return {"action": "skip", "reason": decision.reason,
                    "confidence": decision.confidence}
        valid, why = NicknameManager.validate(decision.nickname)
        if not valid:
            return {"skipped": "invalid", "reason": why, "nickname": decision.nickname}
        result = await self.core.change_nickname(
            decision.nickname, source="self_initiated", reason=decision.reason,
            request_id="self-nick:%s:%s:%s" % (
                account, self.core.today_key(), decision.nickname))
        if not getattr(result, "ok", False) and getattr(result, "status", "") == "unavailable":
            # 刚重启那一轮 OneBot 还没连上：别把 6 小时的窗口白烧掉，下一轮再问
            self._last_nickname_check = 0.0
        return result.to_dict()
