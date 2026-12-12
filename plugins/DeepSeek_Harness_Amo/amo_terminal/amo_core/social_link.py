# -*- coding: utf-8 -*-
"""社交身份与插件之间的接线（SocialLinkMixin）。

只做四件事：

1. 懒加载 amo_social.core.SocialCore（模块缺失/初始化失败都不影响主流程）；
2. 把身份库里的别名追加给 _taunt_names（不替换原判定）；
3. 身份变化时清掉 _taunt_names_cache 和 QQ 昵称缓存；
4. 每轮消息记一下 OneBot 客户端，心跳里做身份对账。
"""

from __future__ import annotations

import logging
import os
import re
import time

try:
    from astrbot.api import logger
except Exception:  # pragma: no cover
    logger = logging.getLogger("amo_terminal")


# ---------- 她愿不愿意改这个名字（2026-12-06：改名是她自己愿意，不是指令执行）----
# 大小姐有自己的口味：辱骂/下流的、土掉渣的都不要，甚至骂回去；
# 合她审美的（墨、辞、烟、雪这一路）乐意收下；普通名字勉强也收。
# 纯函数，不依赖插件上下文，方便单测。

#: 辱骂 / 下流 / 脏话类名字——绝对不收，回一句怼的
_RENAME_VULGAR = re.compile(
    r"(傻|蠢|丑|狗|猪|屎|尿|骚|妓|娼|逼|贱|婊|垃圾|废物|废柴|炮|约炮|睡你|"
    r"滚|死|娘炮|智障|脑残|绿茶|白莲)"
)

#: 土掉渣类名字——不收，但只嘲笑，不上脏话
_RENAME_TACKY = re.compile(
    r"(铁柱|翠花|狗蛋|二狗|二愣|煤球|土狗|胖头|蛋饼|娃哈哈|喜之郎)"
)

#: 合她审美的字——喜欢（她自己的名字就是墨辞烟/沈心沫这一路）
_RENAME_TASTE = re.compile(
    r"(墨|辞|烟|沫|雪|月|霜|璃|汐|鸢|绾|泠|笙|雾|霖|染|洛|岚|栀|橘|柚|软|糯)"
)

#: 外人指挥她改名 → 直接骂回去，不客气、不委婉
SNUB_STRANGER_LINES = (
    "改我名字？你谁啊，也配指挥我？",
    "你算老几？我的名字轮不到你定，滚。",
    "你想给我起名？你谁啊你。",
    "轮不到你管我叫什么，少管闲事。",
    "你挺闲啊，我的名字是你配念叨的？",
)

#: 他自己提的名字她看不上 → 骂他一句（夫妻之间，刺但不真伤人）
_RENAME_REFUSAL_LINES = {
    "vulgar": (
        "这么难听的名字你也想得出来？亏你叫得出口，换一个。",
        "你脑子里就这点词？这么脏的名字我才不要，你自己叫去。",
        "你是想让我社死还是想挨骂？丑名字换一个，否则哼。",
    ),
    "tacky": (
        "土得掉渣的名字你也敢让我用？重想一个。",
        "你是想让我去村口赶集吗？换一个顺眼的。",
    ),
}

#: 收下时的反应（verdict → 一句）
_RENAME_ACCEPT_LINES = {
    "like": (
        "还算你懂我，这个我喜欢。",
        "嗯，这才配得上我。",
    ),
    "ok": (
        "行吧，勉强顺眼，就它了。",
        "好吧，看在你开口的份上。",
    ),
}


def judge_rename(name) -> tuple:
    """她愿不愿意改叫这个名字。返回 (willing, line, verdict)。

    verdict: like（喜欢）/ ok（勉强收）/ tacky（土，嘲笑）/ vulgar（脏，骂回去）。
    line 是她要回的那句话（愿意时是答应的反应，不愿意时是骂回去的话）。
    """
    import random as _random
    text = str(name or "").strip()
    r = _random
    if not text:
        return False, "名字呢？空名字你让我叫？", "vulgar"
    if _RENAME_VULGAR.search(text):
        line = r.choice(_RENAME_REFUSAL_LINES["vulgar"])
        return False, line, "vulgar"
    if _RENAME_TACKY.search(text):
        line = r.choice(_RENAME_REFUSAL_LINES["tacky"])
        return False, line, "tacky"
    if _RENAME_TASTE.search(text):
        line = r.choice(_RENAME_ACCEPT_LINES["like"])
        return True, line, "like"
    line = r.choice(_RENAME_ACCEPT_LINES["ok"])
    return True, line, "ok"


class SocialLinkMixin:
    # ---------- 加载 ----------
    def _social_core(self):
        core = getattr(self, "_social_core_instance", None)
        if core is not None:
            return core
        try:
            try:
                from ..amo_social.core import SocialCore
            except ImportError:
                from amo_social.core import SocialCore  # type: ignore
        except Exception as exc:
            logger.debug("[amo] 社交模块不可用（按无该功能继续）: %s" % exc)
            return None
        data_dir = ""
        try:
            data_dir = os.path.dirname(str(getattr(self.db, "path", "") or ""))
        except Exception:
            data_dir = ""
        try:
            core = SocialCore(self, data_dir=data_dir or None)
        except Exception as exc:
            logger.warning("[amo] 社交模块初始化失败（按无该功能继续）: %s" % exc)
            return None
        self._social_core_instance = core
        try:
            core.manager.on_change(self._social_on_identity_changed)
        except Exception:
            pass
        return core

    def _social_on_identity_changed(self, event):
        # 身份一变，所有按旧名字算出来的缓存立刻作废
        try:
            self._taunt_names_cache = None
        except Exception:
            pass
        try:
            self._self_nickname_uid = ""
        except Exception:
            pass
        logger.debug("[amo] 身份已变化：%s → %s（v%s）",
                     getattr(event, "old_nickname", ""), getattr(event, "new_nickname", ""),
                     getattr(event, "identity_version", ""))

    # ---------- 给受话判定用 ----------
    def _social_identity_names(self) -> list:
        core = self._social_core()
        if core is None:
            return []
        try:
            return core.identity_names()
        except Exception as exc:
            logger.debug("[amo] 取身份库别名失败: %s" % exc)
            return []

    # ---------- 上下文 ----------
    def _social_identity_line(self, uid, qq_nick, persona_name="", text="") -> str:
        core = self._social_core()
        if core is None:
            return ""
        return core.identity_line(uid, qq_nick, persona_name, text=text)

    def _social_avatar_line(self) -> str:
        """头像用太久了才给一行提示（不常驻，换完就消失）。"""
        try:
            core = self._social_core()
            if core is None:
                return ""
            days = core.avatar_age_days()
            try:
                limit = int(self.cfg_int("social_avatar_nudge_days", 21) or 21)
            except Exception:
                limit = 21
            if not days or days < max(1, limit):
                return ""
            return ("【你的头像】这张用了 %d 天了，想换就用 amo_set_my_avatar 换一张，"
                    "不用等他提。" % int(days))
        except Exception as exc:
            logger.debug("[amo] 头像提示失败: %s" % exc)
            return ""

    # ---------- 每条消息 ----------
    def _social_note_message(self, event):
        """记下 OneBot 客户端 + 自己 QQ 号；他明确让改名时丢后台执行。"""
        try:
            bot = getattr(event, "bot", None)
            if bot is not None:
                self._social_bot = bot
        except Exception:
            pass
        try:
            self_uid = str(event.get_self_id() or "")
            if self_uid:
                self._social_self_uid = self_uid
        except Exception:
            pass
        if not self.cfg_bool("social_user_rename", True):
            return False
        text = str(getattr(event, "message_str", "") or "")
        try:
            try:
                from .amo_social.identity.nickname_manager import parse_rename_request
            except ImportError:
                from amo_social.identity.nickname_manager import parse_rename_request  # type: ignore
        except Exception:
            return False
        name = parse_rename_request(text)
        if not name:
            return False
        try:
            sender = str(self._canonical_uid(event) or "")
        except Exception:
            sender = ""
        allowed = set(getattr(self, "admin_uids", set()) or set())
        try:
            allowed.update(str(v) for v in (self._lover_aliases() or {}).values())
        except Exception:
            pass
        if sender not in allowed:
            # 2026-12-06：外人指挥她改名，不再静默吞掉——直接骂回去。
            if self.cfg_bool("social_snub_strangers", True):
                self._spawn(self._social_snub_rename(name, event))
            return True
        self._spawn(self._social_apply_user_rename(name, event))
        return True

    async def _social_send_line(self, event, text):
        """后台任务里给她补一句话（跟 undelivered.flush 同一套发法）。"""
        text = str(text or "").strip()
        if not text:
            return
        try:
            try:
                from astrbot.api.message_components import Plain
                from astrbot.core.message.message_event_result import MessageChain
                await event.send(MessageChain([Plain(text)]))
                return
            except ImportError:
                pass
            await event.send(text)
        except Exception as exc:
            logger.debug("[amo] 发昵称回话失败: %s" % exc)

    async def _social_snub_rename(self, name, event):
        """外人让他改名 → 骂回去。同一会话 30 秒内只骂一次，别变成复读机。"""
        try:
            umo = str(getattr(event, "unified_msg_origin", "") or "")
        except Exception:
            umo = ""
        now = time.time()
        try:
            cooldown = float(self.cfg_int("social_snub_cooldown_s", 30) or 30)
        except Exception:
            cooldown = 30.0
        last = getattr(self, "_snub_last", None)
        if last is None:
            last = {}
            self._snub_last = last
        key = umo or "no-umo"
        if now - float(last.get(key) or 0) < cooldown:
            return
        last[key] = now
        import random as _random
        line = _random.choice(SNUB_STRANGER_LINES)
        logger.info("[amo] 外人要改昵称 → 骂回：%s", line)
        await self._social_send_line(event, line)

    async def _social_apply_user_rename(self, name, event=None):
        core = self._social_core()
        if core is None:
            return
        # 2026-12-06：他说了还得她自己愿意——喜欢就改，不喜欢就不改，甚至骂回去。
        willing, line, verdict = True, "", "ok"
        try:
            if self.cfg_bool("social_rename_will", True):
                willing, line, verdict = judge_rename(name)
        except Exception as exc:
            logger.debug("[amo] 改名意愿判断失败，按原样执行: %s" % exc)
        if not willing:
            logger.info("[amo] 他说改昵称 -> 「%s」，她看不上（%s）：%s",
                        name, verdict, line)
            if event is not None:
                await self._social_send_line(event, line)
            return
        try:
            result = await core.change_nickname(name, source="user_requested",
                                                reason="他在聊天里让我改的，"
                                                       "我自己也愿意")
            logger.info("[amo] 他说改昵称 -> 「%s」：%s（%s·%s）",
                        name, result.status, verdict, result.reason)
        except Exception as exc:
            logger.warning("[amo] 按他要求改昵称失败: %s" % exc)

    # ---------- 心跳 ----------
    async def _social_tick(self):
        core = self._social_core()
        if core is None:
            return
        try:
            result = await core.tick()
            if result.get("actions"):
                logger.debug("[amo] 身份对账：%s", ",".join(result.get("actions") or []))
        except Exception as exc:
            logger.debug("[amo] 身份对账失败: %s" % exc)
