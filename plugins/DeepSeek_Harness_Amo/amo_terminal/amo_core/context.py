# -*- coding: utf-8 -*-
"""Amo 终端 · 上下文组装（ContextMixin）

从 main.py 的 HumanCorePlugin 整块搬出来的方法，方法体逐行未改。
由 HumanCorePlugin(..., ContextMixin, Star) 混入，self.* 照旧可用。

注意：常量/工具只在这里或 amo_core 里有一份，不要在 main.py 再定义一份。
"""
from __future__ import annotations

import asyncio
import difflib
import hashlib
import inspect
import json
import math
import os
import random
import re
import sqlite3
import threading
import time
import uuid
from datetime import date, datetime, timedelta, timezone

try:
    from astrbot.api import logger
except Exception:  # pragma: no cover
    import logging

    logger = logging.getLogger("amo_terminal")

from .shared import *
try:
    from .context_budget import ContextBudget
except ImportError:  # pragma: no cover
    from context_budget import ContextBudget  # type: ignore

try:
    from .core_rules import core_parts as _core_parts, looks_knowledge_qa as _looks_knowledge_qa
except ImportError:  # pragma: no cover
    from core_rules import core_parts as _core_parts, looks_knowledge_qa as _looks_knowledge_qa  # type: ignore



# 2026-11-27（用户口径：「老公」+「阿墨」两档）：她自己的名字，绝不能当成叫他的称呼。
# 前四个是她本人，后三个是他叫她的词——两个方向都不能拿来当「她叫他」的称呼。
_SELF_CALL_NAMES = ("老婆", "憨憨", "老婆子")
_DYNAMIC_SELF_CALL_NAMES = ()

# 2026-12-06（用户口径）：她本人的爱称总表。按人存的名单（kv lover_pet_names）
# 对群友是空的——群友喊「沫酱」以前认不出。总表是名字级识别：任何人（含群友）
# 喊这些词，都是在叫她。
HER_OWN_PET_NAMES = ("沫酱", "沫子", "心沫", "小沫", "憨憨", "宝")

#: 恋人专用（只有墨辞烟用这两个）：群友喊也指她，但上下文要标注专属，
#: 别让她对外人突然腻歪。
HER_OWN_PET_NAMES_LOVER_ONLY = ("憨憨", "宝")


def pet_name_hits(text):
    """这条消息里出现了她爱称总表里的哪些词。返回 (全部命中, 恋人专用命中)。"""
    msg = str(text or "")
    hits = [w for w in HER_OWN_PET_NAMES if w in msg]
    lover_only = [w for w in hits if w in HER_OWN_PET_NAMES_LOVER_ONLY]
    return hits, lover_only


def set_self_names(names):
    """人格改名后把新名字/别名并进「她自己」名单（2026-12-02 自动跟随）。"""
    global _DYNAMIC_SELF_CALL_NAMES
    clean = []
    for item in names or []:
        text = str(item or "").strip()
        if text and text not in clean and text not in _SELF_CALL_NAMES:
            clean.append(text)
    _DYNAMIC_SELF_CALL_NAMES = tuple(clean)


def self_call_names():
    return _SELF_CALL_NAMES + _DYNAMIC_SELF_CALL_NAMES


class ContextMixin:

    def _budget_for(self, umo):
        """一次请求一个预算器：动态上下文与系统提示共用一个总预算。"""
        budgets = getattr(self, "_turn_budgets", None)
        if budgets is None:
            budgets = {}
            self._turn_budgets = budgets
        key = str(umo or "")
        budget = budgets.get(key)
        if budget is None:
            try:
                limit = int(self.cfg_int("context_budget_tokens", 0) or 0)
            except Exception:
                limit = 0
            budget = ContextBudget(limit) if limit > 0 else ContextBudget()
            budgets[key] = budget
            if len(budgets) > 64:
                budgets.pop(next(iter(budgets)))
        return budget

    def _expression_system_line(self, event, relation, is_group):
        """08 表达系统：表达资产 × PsycheState 约束 × 真实上下文（每轮重建）。

        状态是源，prompt 是投影——表达内容受当前人格状态（心情/关系/信任/
        最近语气）和真实上下文（场景/对方原话/关系档位）约束，不是每次
        重新生成一套标准答案。表达系统不可用/异常 → 空串（不注入，
        fail-open，不阻断回复）。关系标签经 normalize_relationship 归一。
        """
        try:
            try:
                from . import state_wiring as _sw
            except Exception:
                from amo_core import state_wiring as _sw  # type: ignore
            from . import expression_system as _es
        except Exception:
            try:
                from amo_core import state_wiring as _sw  # type: ignore
                from amo_core import expression_system as _es  # type: ignore
            except Exception:
                return ""
        try:
            scene = "group" if is_group else "private"
            context = str(getattr(event, "message_str", "") or "")
            umo = str(getattr(event, "unified_msg_origin", "") or "")
            return _sw.expression_directives(
                self,
                umo=umo,
                relationship=_es.normalize_relationship(relation),
                scene=scene,
                context=context,
            )
        except Exception as exc:
            logger.debug("[amo] 表达系统注入失败（正常回）: %s" % exc)
            return ""

    def _lean_parts(self, parts, umo=""):
        """统一入口：只由 ContextBudget 决定注入多少。"""
        try:
            budget = self._budget_for(umo)
            kept, audit = budget.fit(
                parts, allow_layers=("core", "state", "memory", "task", "dialogue", "tools")
            )
            logger.debug("[amo] %s" % audit)
            return kept
        except Exception as exc:
            logger.debug("[amo] 上下文预算失败，降级原文: %s" % exc)
            return parts
    
    @staticmethod
    def _clean_call_name(raw, fallback=""):
        """把「备注」洗成能叫出口的称呼。

        2026-11-24（用户口径）：她把他 QQ 备注里的括号内容全喊出来了
        （「墨辞烟(谦卑·诚信·慷慨·善良·忠诚·智慧)」）。备注是给自己看的标签，
        不是称呼：去掉括号、只留第一段、限长，剩下的才拿来叫她。
        """
        text = str(raw or "").strip()
        if not text:
            return str(fallback or "")
        text = re.sub(r"[（(][^）)]*[）)]", "", text)      # 去括号备注
        parts = [p.strip() for p in re.split(r"[；;，,/、·]", text) if p.strip()]
        keep = []
        for part in parts:
            # 只留「像称呼」的段：1~6 字、不含数字、不带语气词/问句
            if len(part) > 6 or re.search(r"[0-9]", part):
                continue
            if any(word in part for word in ("嘛", "吗", "呢", "哦", "啊", "吧", "啥", "什么", "怎么")):
                continue
            keep.append(part)
        if not keep:
            return str(fallback or "")
        # 2026-11-27：这里原本有一张硬编码偏好表（老公/宝/阿墨/宝宝/亲爱的），
        # 段里只要沾上就直接取「老公」，于是整句、他叫她的爱称都能跟着漏出去。
        # 现在这里只负责洗昵称（取第一段），「她叫他」那一侧单独过严格校验。
        return keep[0]

    @staticmethod
    def _looks_like_call_name(word):
        """这一段像不像「叫得出口的称呼」：2~4 字、不带标点数字、不是整句话、不指向她自己。"""
        text = str(word or "").strip()
        if not (2 <= len(text) <= 4):
            return False
        if re.search(r"[0-9，。！？!?、；;：:（）()\[\]·\s]", text):
            return False
        if any(w in text for w in ("嘛", "吗", "呢", "哦", "啊", "吧", "啥", "什么", "怎么",
                                   "的", "了", "我", "你", "他", "她")):
            return False
        if any(w in text for w in self_call_names()):
            return False
        return True

    def _call_name_of_him(self, raw):
        """她叫他什么：只认「老公」「阿墨」两档，其余脏段一律丢（用户 2026-11-27 定）。"""
        parts = [p.strip() for p in re.split(r"[；;，,/、·]", str(raw or "")) if p.strip()]
        keep = [p for p in parts if self._looks_like_call_name(p)]
        if not keep:
            return ""
        tiers = [name for name in ("老公", "阿墨") if name in keep]
        if len(tiers) > 1:
            return "、".join(tiers)          # 两档都留着，让模型自己挑（2026-11-27 定）
        if tiers:
            return tiers[0]
        return keep[0]

    def _draw_live_line(self, umo):
        """【你正在出图】：她得知道自己手上还有一张在画（2026-11-27 用户口径）。

        出图本身早就是后台任务，但没有这行她不知道「图还没出来」，
        于是会说「图发你了」「马上拍」这类对不上的话。

        主体说明（2026-12-06 bug⑤）：Amo＝主体（持状态/decide/consent/知晓），
        LLM＝语言工具。下面这句「你刚答应给他拍一张」以前是系统替她编的——
        现在 `_draw_live` 只会在 draw_engine 过了同意闸（explicit 当场登记同意 /
        topic 要求账本里已有同意）之后才被 set，所以这句话背后有 consent_gate
        的同意记录撑着，不再是无凭据的虚构。
        """
        import time as _time
        try:
            live = getattr(self, "_draw_live", None) or {}
            info = live.get(str(umo or "")) or {}
        except Exception:
            return ""
        if not isinstance(info, dict) or not info:
            return ""
        try:
            waited = max(0, int(_time.time() - float(info.get("ts") or 0)))
        except Exception:
            waited = 0
        if waited > 600:
            return ""
        pic = str(info.get("prompt") or "").strip()
        line = ("【你正在出图】你刚答应给他拍一张%s，机器还在画，已经过了 %d 秒。"
                "图还没出来：这轮别说「图发你了」「已经发了」，也别再重复「马上拍」；"
                % ("（画面：%s）" % pic[:24] if pic else "", waited))
        if waited >= 120:
            line += "拖得有点久了，他要是问就说还在弄，可以顺口吐槽一句这机器慢。"
        else:
            line += "他要是追问，就说还在弄、快好了。"
        return line

    def _pet_names_of_me(self, uid):
        """他叫你的爱称（只取干净的那几个）。方向：uid 说的是「他」，词是他叫你的。"""
        try:
            store = self.db.kv_get("lover_pet_names", {}) or {}
            raw = list(store.get(str(uid or ""), []) or [])
        except Exception:
            return ""
        good = []
        for word in raw:
            word = str(word or "").strip()
            if not word or len(word) > 5:
                continue
            if any(ch.isdigit() for ch in word):
                continue
            if any(w in word for w in ("饭饭", "鲸鲸", "猜猜", "难绷", "八块钱", "喊老公", "呜呜",
                                       "姑姑", "爷爷", "爸爸", "妈妈", "咋")):
                continue
            if any(w in word for w in ("嘛", "吗", "呢", "哦", "啊", "吧", "啥", "什么", "怎么")):
                continue
            if word not in good:
                good.append(word)
        return "、".join(good[:3])

    def _speech_samples_line(self):
        """给她「说话节奏」，不给原句。

        2026-11-26（用户口径：根治八股）：以前是把 3 句原话贴进上下文让她「照这个语气」，
        等于每轮发一遍句式范本，模型直接抄骨架。现在只输出长度/形状标签。
        """
        try:
            import random as _random
            raw = self.db.kv_get("speech_samples", []) or []
            pool = [str(x).strip() for x in raw if str(x).strip()]
            if len(pool) < 3:
                return ""
            picked = _random.sample(pool, min(6, len(pool)))
            labels = []
            for s in picked:
                n = len(s)
                if n <= 4:
                    shape = "一个词就收"
                elif n <= 9:
                    shape = "七八个字"
                elif n <= 16:
                    shape = "十来字"
                else:
                    shape = "二十来字"
                if "?" in s or "？" in s:
                    shape += "、带反问"
                elif "，" in s:
                    shape += "、一句一件事"
                if n <= 9 and any(k in s for k in ("别", "少", "才不", "想得美")):
                    shape += "、口气冲"
                if shape not in labels:
                    labels.append(shape)
                if len(labels) >= 3:
                    break
            if not labels:
                return ""
            return ("【你的说话节奏】" + "／".join(labels)
                    + "。长度和口气照这个走，但每个字都得是此刻这句该说的话"
                    + "——别沿用以前说过的句式。")
        except Exception:
            return ""

    def _desk_line(self, event) -> str:
        """她手边的事：待批文件、方向、人事政策、现金储蓄、持仓。

        2026-12-06（Agent8 上下文瘦身）：原来私聊每轮全给——闲聊轮把
        「待批文件/人事政策/方向/现金/持仓」塞进模型（task 层每轮 1561~1764 字、
        注入里最大的一块），淹没真正的对话，是「不理解上下文」的噪声源之一。
        现在私聊/群聊统一：命中公司/钱/家里/她在干嘛类关键词才注入。
        """
        try:
            import glob as _glob
            import json as _json
            import time as _time
            text = str(getattr(event, "message_str", "") or "")
            keys = ("公司", "批", "文件", "签", "方向", "奖金", "降本", "股票", "账户",
                    "钱", "工资", "分红", "家里", "族谱", "亲戚", "开会", "买",
                    "干嘛", "在忙", "上班", "工作", "忙啥", "啥事")
            if not any(k in text for k in keys):
                return ""
            bits = []
            for path in _glob.glob("/AstrBot/data/plugin_data/*Market/ops_state.json"):
                try:
                    st = _json.load(open(path, encoding="utf-8"))
                except Exception:
                    continue
                docs = (st.get("pending") or {}).get(_time.strftime("%Y-%m-%d")) or []
                if docs:
                    bits.append("今天待批 %d 份" % len(docs))
                    for d_ in docs[:3]:
                        _amt = ("（%.0f 万）" % float(d_.get("amount") or 0)) if d_.get("amount") else ""
                        bits.append("%s %s%s" % (d_.get("id", ""), str(d_.get("title", ""))[:16], _amt))
                pol = st.get("policy")
                if pol == "bonus":
                    bits.append("人事政策：发奖金")
                elif pol == "cut":
                    bits.append("人事政策：降本增效")
                else:
                    bits.append("人事政策：还没定")
                stg = st.get("strategy")
                names = {"compute": "算力先行", "model": "模型降本",
                         "industry": "行业深耕", "quant": "量化反哺"}
                bits.append("方向：" + names.get(stg, stg) if stg else "方向：还没定")
                break
            for path in _glob.glob("/AstrBot/data/plugin_data/*DeepSeek_Harness_Amo_Finance/book.json"):
                try:
                    book = _json.load(open(path, encoding="utf-8"))
                except Exception:
                    continue
                led = book.get("ledger") or {}
                try:
                    if led.get("balance") is not None:
                        bits.append("现金 ¥%.0f" % float(led["balance"]))
                    sav = led.get("savings") or led.get("saving")
                    if sav:
                        bits.append("储蓄 ¥%.0f" % float(sav))
                except Exception:
                    pass
                held = ((book.get("state") or {}).get("stocks")) or {}
                n = sum(1 for v in held.values() if int(v or 0) > 0)
                if n:
                    bits.append("持仓 %d 只" % n)
                break
            if not bits:
                return ""
            tail = ("。这些是你自己的事：方向和政策定下来。"
                    "要动就在回复最后单独一行写：DIRECTION 算力先行|模型降本|行业深耕|量化反哺、"
                    "POLICY bonus|cut、TRADE buy|sell 股票名 股数、SPEND 金额 说明、DECIDE approve 编号（一次一条）。")
            if any(b.startswith("今天待批") for b in bits):
                tail = ("。这些是你自己的事，别压着：该签的直接签、该驳的驳回。"
                        "要动就在回复最后单独一行写：DECIDE approve 编号／DECIDE reject 编号、"
                        "DIRECTION 算力先行|模型降本|行业深耕|量化反哺、POLICY bonus|cut、"
                        "TRADE buy|sell 股票名 股数、SPEND 金额 说明（一次一条）。")
            elif any(b == "人事政策：还没定" for b in bits):
                tail = "。这些是你自己的事：奖金还是降本，定一个；该签的直接签。办完随口说一句，不用请示。"
            return "【手边的事】" + "；".join(bits) + tail
        except Exception:
            return ""

    def _family_line(self, event) -> str:
        """家里人：他问起就说清楚（谁、做什么的），不主动炫耀、不拿这个压人。

        只在消息提到家人时注入，不进常驻人格（族谱是「库存」，不是每轮都要付 token 的文本）。
        """
        try:
            text = str(getattr(event, "message_str", "") or "")
            words = ("爸", "妈", "爷", "奶", "姑", "姨", "叔", "舅", "家里人",
                     "家里", "族谱", "亲戚", "长辈", "外公", "外婆", "老家")
            if not any(w in text for w in words):
                return ""
            fam = self.db.kv_get("family_tree", {}) or {}
            core = fam.get("core") or []
            if not core:
                return ""
            lines = ["【家里人】他问起谁，你就说清楚：叫什么、做什么的。"
                     "说清楚就行——不主动炫耀、不拿家里的名头压人、也别一口气报一串头衔。"]
            for person in core[:8]:
                rel = str((person or {}).get("relation") or "")
                name = str((person or {}).get("name") or "")
                title = str((person or {}).get("title") or "")
                note = str((person or {}).get("note") or "")
                if not rel or not name:
                    continue
                lines.append("- %s：%s，%s%s" % (rel, name, title, ("；" + note) if note else ""))
            memo = str(fam.get("motto") or "")
            if memo:
                lines.append("家训：" + memo)
            return "\n".join(lines)
        except Exception:
            return ""

    def _world_line(self, event) -> str:
        """世界状态 + 词条库：今日事件给一两句，问到关系/局面时给五方观感，再给命中的设定。

        数据源：world/events.py（state 落盘在 plugin_data）与 world/entries/*.json。
        预算仍由 world.scan 的字符上限兜着；这里只加几十字的世界线。
        """
        try:
            text = str(getattr(event, "message_str", "") or "")
            if not text:
                return ""
            blocks = []
            # 2026-11-26：她此刻最想要什么（都在阈值下就不给）
            try:
                _drive_hint = self._drives_line()
                if _drive_hint:
                    blocks.append(_drive_hint)
            except Exception:
                pass
            # 纪念日：当天给一行，她自己会带出来
            try:
                try:
                    from ..world import dates as _dates
                except Exception:
                    from world import dates as _dates  # type: ignore
                _mark_line = _dates.hint()
                if _mark_line:
                    blocks.append(_mark_line)
            except Exception:
                pass
            try:
                try:
                    from ..world import events as _we
                except Exception:
                    from world import events as _we  # type: ignore
                from datetime import datetime, timedelta, timezone
                today = datetime.now(timezone(timedelta(hours=8))).date().isoformat()
                state, _changed = _we.ensure_today(today)
                line = _we.today_block(state)
                if line:
                    blocks.append("【今日世界】" + line)
                if any(w in text for w in ("关系", "局面", "势力", "面子", "省里",
                                           "银行", "媒体", "风声", "背景", "上面")):
                    blocks.append("【各方对你的观感（0~100，越低越难办事）】"
                                  + _we.faction_block(state))
            except Exception:
                pass
            try:
                try:
                    from ..world import scan as _world_scan
                except Exception:
                    from world import scan as _world_scan  # type: ignore
                block = _world_scan(text)
                if block:
                    blocks.append(block)
            except Exception:
                pass
            # 2026-12-06（geo-knowledge）：消息谈到家乡/大学/老宅/公司等生活地点时，
            # 给她的「生活地图」地理事实（text_clean.life_geo_line 接 geo_relation，
            # 方向/距离/层级算出来，不让她现场编）。触发词在 LIFE_GEO_RE。
            try:
                try:
                    from ..text_clean import life_geo_line as _lgf, LIFE_GEO_RE as _lgr
                except Exception:
                    from text_clean import life_geo_line as _lgf  # type: ignore
                    from text_clean import LIFE_GEO_RE as _lgr  # type: ignore
                if _lgr and _lgr.search(text):
                    _he_city = ""
                    try:
                        _he_city = str(self.db.kv_get("he_city", "") or "").strip()
                    except Exception:
                        _he_city = ""
                    _life_geo = _lgf(_he_city)
                    if _life_geo:
                        blocks.append(_life_geo)
            except Exception:
                pass
            return "\n".join(blocks)
        except Exception:
            return ""

    def _route_lines(self, snap=None, limit=2):
        """今天要开的每一段路多少分钟——只给事实，她算时间才有依据。

        2026-11-26 用户口径：任何事都要有时间逻辑；他问「到哪了 / 还要多久」，
        她得按真实车程答，不能随口编。车程来自 route_time（内置表/缓存/估算）。
        """
        out = []
        try:
            day = today_str()
            items = (self.state.schedule or {}).get(day) or []
            if not items:
                try:
                    items = self.db.get_schedule(day) or []
                except Exception:
                    items = []
            now = minutes_now()
            roads = []
            for it in items:
                if not isinstance(it, dict) or str(it.get("zone") or "") != "road":
                    continue
                start = parse_hhmm(it.get("start"))
                end = parse_hhmm(it.get("end"))
                if end <= start:
                    continue
                roads.append((start, end, it))
            for start, end, it in roads:
                detail = str(it.get("detail") or "")
                hit = re.search(r"(\d+)\s*分钟", detail)
                mins = int(hit.group(1)) if hit else max(1, end - start)
                if start <= now < end:
                    left = max(1, end - now)
                    out.append(
                        "【在路上】你这会儿就在车上：%s，全程约 %d 分钟，还有 %d 分钟到——"
                        "按这个说，别把时间说大或说小。"
                        % (str(it.get("activity") or "在路上"), mins, left))
                    continue
                if start > now and len(out) < limit:
                    out.append(
                        "【今天的路】%s 出门，%s（车程约 %d 分钟）。"
                        % (str(it.get("start")), str(it.get("activity") or "出门"), mins))
            return out[:limit + 1]
        except Exception:
            return []

    def _world_state_update_from_message(self, event, uid):
        """把本轮明确事实沉淀成当天/未来世界状态；历史记忆不得覆盖当前明确事实。"""
        try:
            text = str(getattr(event, "message_str", "") or "").strip()
            if not text or not uid:
                return
            now = int(now_ts())
            day = today_str()
            key = "world_state:%s" % str(uid)
            state = self.db.kv_get(key, {}) or {}
            if not isinstance(state, dict) or str(state.get("day") or "") != day:
                state = {"day": day, "timeline": []}

            # 先保存“上一条用户消息”的时间，再更新本轮时间。
            previous_at = to_int(state.get("last_user_message_at"))
            state["previous_user_message_at"] = previous_at
            state["last_user_message_at"] = now
            if previous_at:
                state["message_gap_seconds"] = max(0, now - previous_at)

            # 2026-12-01：相对日期 / 工作 / 城市统一交给 facts.py。
            # 这里只消费结构化结果，不再堆 if re.search(...)。
            try:
                from .facts import extract_relative_day, extract_work_status, extract_user_city
            except Exception:
                from amo_core.facts import extract_relative_day, extract_work_status, extract_user_city  # type: ignore
            _day_info = extract_relative_day(text, day)
            target_day = str(_day_info.get("target_day") or "")
            _work = extract_work_status(text, target_day=target_day, day=day)
            explicit_work = str(_work.get("status") or "") if _work.get("current") else ""

            if explicit_work:
                # 当前明确事实是最高优先级；旧 memory / 旧时间线不得把它改回去。
                state["work_status"] = explicit_work
                state["work_source"] = "explicit"
                state["work_updated_at"] = now
                state["work_valid_until"] = day + "T23:59:59"
            elif _work.get("future") and target_day and target_day != day and _work.get("status"):
                plan = state.get("work_plan") or {}
                if not isinstance(plan, dict):
                    plan = {}
                plan[target_day] = {
                    "status": _work["status"],
                    "source": "explicit",
                    "updated_at": now,
                }
                state["work_plan"] = plan

            city_hit = extract_user_city(text)
            if city_hit:
                state["user_city"] = city_hit
                state["user_city_source"] = "explicit"
                state["user_city_updated_at"] = now
                self.db.kv_set("he_city", city_hit)

            role_city = str(self.db.kv_get("his_city", "") or "").strip()
            if not role_city:
                # 2026-12-06（Agent 10）：不在旅行中时用她的常驻城市兜底
                # （schedule_profile.city），否则拼不出「不在同一城市」的空间
                # 事实，她会默认用户离得很近（「你过来热一下」实测 bug）。
                try:
                    _profile = self.db.kv_get("schedule_profile", {}) or {}
                    if isinstance(_profile, dict):
                        role_city = str(_profile.get("city") or "").strip()
                except Exception:
                    role_city = ""
            if role_city:
                state["role_city"] = role_city

            # 2026-12-06（Agent 11·geo2）：本轮提到任意两地 → 记进当天状态，
            # 由 _world_state_line 注入模糊地理事实（不只 user/role 两城）。
            try:
                from ..text_clean import geo_pairs_in_text as _gpit
            except Exception:
                try:
                    from text_clean import geo_pairs_in_text as _gpit  # type: ignore
                except Exception:
                    _gpit = None
            if _gpit:
                _geo_pairs_new = _gpit(text, limit=3)
                if _geo_pairs_new:
                    _geo_pairs = state.get("geo_pairs") or []
                    if not isinstance(_geo_pairs, list):
                        _geo_pairs = []
                    _geo_seen = set()
                    for _item in _geo_pairs:
                        if isinstance(_item, (list, tuple)) and len(_item) == 2:
                            _geo_seen.add((str(_item[0]), str(_item[1])))
                    for _pa, _pb in _geo_pairs_new:
                        if (_pa, _pb) in _geo_seen or (_pb, _pa) in _geo_seen:
                            continue
                        _geo_pairs.append([_pa, _pb])
                        _geo_seen.add((_pa, _pb))
                    state["geo_pairs"] = _geo_pairs[-6:]

            # 时间线只记录“本轮新确认的事实”，不能因为当前状态仍是 overtime
            # 就把之后每一句普通聊天都伪装成“加班事件”。
            event_type = ""
            if explicit_work == "overtime":
                event_type = "work_overtime"
            elif explicit_work == "off_work":
                event_type = "work_off"
            elif explicit_work == "working":
                event_type = "work"
            elif city_hit:
                event_type = "location"
            if event_type:
                timeline = state.get("timeline") or []
                if not isinstance(timeline, list):
                    timeline = []
                item = {"ts": now, "type": event_type, "text": text[:70]}
                if not timeline or str(timeline[-1].get("text") or "") != item["text"]:
                    timeline.append(item)
                state["timeline"] = timeline[-12:]

            self.db.kv_set(key, state)
        except Exception as exc:
            logger.debug("[world_state] 写入当天状态失败: %s" % exc)

    def _world_state_line(self, uid):
        """给模型一份短、确定、带有效期的世界状态；当前明确事实优先于历史记忆。"""
        try:
            day = today_str()
            state = self.db.kv_get("world_state:%s" % str(uid), {}) or {}
            if not isinstance(state, dict) or str(state.get("day") or "") != day:
                return ""
            lines = []
            work = str(state.get("work_status") or "")
            source = str(state.get("work_source") or "")
            updated_at = to_int(state.get("work_updated_at"))
            gap = to_int(state.get("message_gap_seconds"))

            if work == "overtime":
                lines.append("今天用户明确说了要加班；这是当前有效状态。只要今天还没有新的明确“下班”，旧记忆里的“在家/闲着/不忙”都不能覆盖它。")
                if gap >= 30 * 60:
                    lines.append("他上一条消息距本轮约 %d 分钟；在“加班”状态下，这段沉默优先解释为工作忙，不要无故理解成故意不理你。" % max(1, gap // 60))
            elif work == "working":
                lines.append("今天用户明确说自己在上班；这是当前有效状态。未回复优先按工作中处理，不要无故理解成故意不理你。")
            elif work == "off_work":
                lines.append("用户已经明确说今天下班了；这是当前有效状态。不要再把他当成还在上班。")
            elif source == "explicit":
                lines.append("今天没有新的工作状态确认；不要拿旧记忆猜他现在是否在上班。")

            # 明确说明状态新鲜度：模型只能把“当前状态”当现在，历史事实只能当历史。
            if updated_at:
                try:
                    age_min = max(0, (int(now_ts()) - updated_at) // 60)
                    lines.append("当前工作状态最后一次由他明确说出是在约 %d 分钟前；除非他再次明确改口，不要自己改状态。" % age_min)
                except Exception:
                    pass

            user_city = str(state.get("user_city") or "").strip()
            role_city = str(state.get("role_city") or "").strip()
            try:
                now_dt = _clock_now()      # 容器是 UTC：注入的「当前时间」必须按插件时区
                lines.append("当前时间：%s，%s。" % (now_dt.strftime("%H:%M"), "上午" if now_dt.hour < 12 else ("下午" if now_dt.hour < 18 else "晚上")))
            except Exception:
                pass
            if user_city and role_city:
                # 2026-12-06（Agent 10）：异地时带「禁止当面物理请求」正反例
                # （纯函数 spatial_fact_line，同 text_clean.far_away_fix 口径；
                # 2026-12-06 geo2 起带真实距离带/方位/层级）
                try:
                    from ..text_clean import spatial_fact_line as _sfl
                except Exception:
                    try:
                        from text_clean import spatial_fact_line as _sfl  # type: ignore
                    except Exception:
                        _sfl = None
                _spatial = _sfl(user_city, role_city) if _sfl else ""
                if _spatial:
                    lines.append(_spatial)
                elif user_city != role_city:
                    lines.append("空间事实：用户在%s，角色在%s，不在同一城市；涉及见面、带东西、送东西、顺路等现实行为，先检查距离，不能默认人在身边。" % (user_city, role_city))
                else:
                    lines.append("空间事实：用户和角色当前都在%s；同城也不等于就在身边，涉及到家/见面仍需结合日程。" % user_city)
            elif user_city:
                lines.append("空间事实：用户当前明确在%s；角色所在地没有足够可靠的新事实，不要擅自假设两人同城。" % user_city)

            plan = state.get("work_plan") or {}
            if isinstance(plan, dict):
                future = []
                for d_, item in sorted(plan.items()):
                    if d_ > day and isinstance(item, dict):
                        status = str(item.get("status") or "")
                        label = "加班" if status == "overtime" else ("上班" if status == "working" else "下班")
                        future.append("%s：%s" % (d_, label))
                if future:
                    lines.append("未来已确认计划：" + "；".join(future[-3:]))

            timeline = state.get("timeline") or []
            if isinstance(timeline, list) and timeline:
                recent = []
                for item in timeline[-4:]:
                    if not isinstance(item, dict):
                        continue
                    stamp = item.get("ts")
                    try:
                        hm = datetime.fromtimestamp(int(stamp)).strftime("%H:%M") if stamp else ""
                    except Exception:
                        hm = ""
                    raw = str(item.get("text") or "").replace("\n", " ")[:48]
                    if raw:
                        recent.append("%s %s" % ((hm + " " if hm else ""), raw))
                if recent:
                    lines.append("【今日已确认事实】" + "；".join(recent))
            # 2026-12-06（Agent 11·geo2）：当天提到过的任意两地 → 注入地理事实行
            # （geo_fact_line 纯函数；未知地 fail-open 返回空，不注入）
            _geo_pairs = state.get("geo_pairs") or []
            if isinstance(_geo_pairs, list) and _geo_pairs:
                try:
                    from ..text_clean import geo_fact_line as _gfl
                except Exception:
                    try:
                        from text_clean import geo_fact_line as _gfl  # type: ignore
                    except Exception:
                        _gfl = None
                if _gfl:
                    _covered = {(user_city, role_city), (role_city, user_city)}
                    _geo_shown = 0
                    for _pair in reversed(_geo_pairs[-6:]):
                        if _geo_shown >= 3:
                            break
                        if not isinstance(_pair, (list, tuple)) or len(_pair) != 2:
                            continue
                        _pa = str(_pair[0]).strip()
                        _pb = str(_pair[1]).strip()
                        if not _pa or not _pb or (_pa, _pb) in _covered:
                            continue
                        _geo_line = _gfl(_pa, _pb)
                        if _geo_line:
                            lines.append(_geo_line)
                            _geo_shown += 1
            lines.append("【状态优先级】本轮/当天明确事实 > 同日状态 > 带日期的历史记忆 > 普通聊天历史。历史记忆不得反向改写当前状态。")
            return "【世界状态·当天有效】\n" + "\n".join(lines)
        except Exception:
            return ""

    def _grounding_line(self, event) -> str:
        """2026-12-07（用户反馈·上下文脱节，私聊 07:01）：把「他这轮的原话」钉在注入最前头。

        病象：他问「昨晚上睡得早嘛」、发「好嘛，」「嗯呢」，她答脱节——「难得哟」
        接不上话头、大早上说晚安、质问「嗯呢是啥意思…话都不多说是吧」。根因：用户原话
        排在 <amo_state> 那面状态墙前头、又被墙淹没，模型转头从世界状态/记忆/日程里
        另挑话题。这里把原话复述到注入最前，命令它只接这句；下面的状态是参考、不是话题。
        私聊专用（群聊另有【刚才谁在跟谁说话】，别再加一层）。
        """
        try:
            body = str(getattr(event, "message_str", "") or "").strip()
        except Exception:
            return ""
        if not body:
            return ""
        body = body.replace("\n", " ").strip()
        if len(body) > 40:
            body = body[:40] + "…"
        return ("【先接这句】他这轮说：「%s」。就答这句、接住他的话头；"
                "下面的状态/记忆/日程只是你的参考，不是话题，别从里面另挑话头。" % body)

    async def _liberal_arts_context_lines(self, text):
        """文科知识画像 → 提示词行（2026-12-06 用户设定：答知识题要有自己的理解）。

        她答历史/地理/生物/语文/日语题时，注入该科 her_view/associations/feeling，
        让她用自己的观点/联想/感受回应，不是百科复读。实现在 amo_core/knowledge_voice.py：
        画像缺失 / 平台不可达 → 空列表，正常答（fail-open），绝不阻断回复。
        """
        try:
            from . import knowledge_voice as _kv
        except Exception:
            try:
                import knowledge_voice as _kv  # type: ignore
            except Exception:
                return []
        try:
            return await _kv.context_lines(text or "")
        except Exception as exc:
            logger.debug("[amo] 文科知识画像不可用（正常答）: %s" % exc)
            return []

    async def _dynamic_context(self, event):
        # 每轮新建预算器：动态上下文与系统提示共用一个总预算
        try:
            getattr(self, "_turn_budgets", {}).pop(event.unified_msg_origin, None)
        except Exception:
            pass
        await self._sync_persona_name(event)
        umo = event.unified_msg_origin
        try:
            await self._hydrate_recent(umo, 30)
        except Exception:
            pass
        uid = self._canonical_uid(event)
        profile = self.db.get_profile(uid)
        relation = profile.get("relation", "普通")
        # 先把本轮明确事实落到当天世界状态，再组装提示词；否则“早上说过加班”只能依赖近聊窗口。
        self._world_state_update_from_message(event, uid)
        try:
            if relation in ("相恋", "恋人", "主人") and event.is_private_chat():
                self._track_his_place(event.message_str or "")
        except Exception as exc:
            logger.debug("[amo] 记他在哪失败: %s" % exc)
        try:
            await self._maybe_follow_city(event, uid, profile)
        except Exception as exc:
            logger.debug("[amo] 城市跟随失败: %s" % exc)
        wander_text = ""
        try:
            wander_text = await self._maybe_wander(event, uid, profile)
        except Exception as exc:
            logger.debug("[amo] 旅游意愿失败: %s" % exc)
        snap = self.state.snapshot()
        # 这一轮「她在哪、在干嘛」只取一次：聊天注入和随后那张照片必须用同一份，
        # 否则她刚说在酒店，下一分钟出图按新日程换成景区，看起来就是骗人。
        try:
            self._remember_turn_activity(umo, snap.get("activity") or {})
        except Exception:
            pass
        _, memory_text = await self._recall(uid, event.message_str or "", event)
        self_name, self_uid, self_qq_nick, self_display = await self._self_identity(event)
        # 2026-12-03：身份变化只在她刚改过名 / 这句话提到旧名字时注入 1~2 行，
        # 不做每轮常驻的身份历史提示词。
        _social_identity_line = ""
        try:
            _social_identity_line = self._social_identity_line(
                self_uid, self_qq_nick, self_name,
                text=(event.message_str or ""))
        except Exception as _soc_ctx_exc:
            logger.debug("[amo] 身份行注入失败: %s" % _soc_ctx_exc)
        _social_avatar_line = ""
        try:
            _social_avatar_line = self._social_avatar_line()
        except Exception as _soc_av_exc:
            logger.debug("[amo] 头像行注入失败: %s" % _soc_av_exc)
        alias = str(profile.get("alias") or "").strip()
        sender_nick = str(event.get_sender_name() or profile.get("name") or uid).strip()
        plat = self._platform_label(self._platform_of(event))
        cross_text = ""
        _cross_q=bool(re.search(r"(刚才|之前|昨天|昨晚|刚刚|另一边|别的平台|QQ|飞书|你说过|我说过|记得|记不记得)",event.message_str or ""))
        if _cross_q:
            try:
                cross_text=await self._cross_platform_context(event,uid)
            except Exception as exc:
                logger.debug("[amo] 跨平台上下文失败: %s" % exc)
        time_text = ""
        _time_q=bool(re.search(r"(今天|今晚|昨晚|昨天|前天|刚才|刚刚|几点|什么时候|多久|几天|哪天|上周|这周|之前|以后|明天|后天)",event.message_str or ""))
        if _time_q:
            try:
                time_text=await self._time_recall_context(event,uid)
            except Exception as exc:
                logger.debug("[amo] 按时间回看失败: %s" % exc)
        try:
            is_group = not event.is_private_chat()
        except Exception:
            is_group = False
        # 2026-12-01：删掉死的 addressed 计算（全文件从未使用；而且它把
        # is_at_or_wake_command 当成“在点名”，语义是错的）。
        # 钱的事只在私聊、只跟恋人说：群里跟别人要钱既不体面也不该发生。
        private_chat = not is_group
        can_ask_money = private_chat and str(relation or "") == "相恋"
        try:
            _mention_lines = self._mentioned_person_lines(event)
        except Exception:
            _mention_lines = []
        _draw_live_line = self._draw_live_line(umo)
        _world_state = self._world_state_line(uid)
        # 2026-12-06（liberal-arts）：文科知识题（历史/地理/生物/语文/日语）进来时，
        # 注入她对该科自己的理解/联想/感受，让她用自己的视角回应、不当答复机器。
        # 画像缺失/平台不可达 → 空列表，正常答（fail-open，见 _liberal_arts_context_lines）。
        _larts_lines = []
        try:
            _larts_lines = await self._liberal_arts_context_lines(event.message_str or "")
        except Exception as _larts_exc:
            logger.debug("[amo] 文科知识画像注入失败（正常答）: %s" % _larts_exc)
        # 2026-12-07（life-narrative）：被问「你以前/为什么/追求/失去/希望成为谁」时，
        # 注入她的生命叙事线（来处→养成→转折→追求→失去→期望），不只调碎片记忆。
        # 数据平台不可达 → 内置叙事线兜底（fail-open，见 life_narrative）。
        _narrative_block = ""
        try:
            try:
                from . import life_narrative as _ln
            except Exception:
                import life_narrative as _ln  # type: ignore
            _narrative_block = await _ln.narrative_context_block(
                str(event.message_str or ""),
                state_hint={"relation": str(relation or ""),
                            "is_group": not is_group},
            )
        except Exception as _ln_exc:
            logger.debug("[amo] 生命叙事注入失败（正常答）: %s" % _ln_exc)
            _narrative_block = ""
        # 心情结论：优先用「心相状态机」给的结论（有限状态 + 迟滞，不会一句话一变），
        # 拿不到再退回旧的五轴摘要。两边都只是一行字，长度没变。
        try:
            _emotion_text=str(self.state.mental_text() or "").strip()
        except Exception:
            _emotion_text=""
        if not _emotion_text:
            # 回退：只有心相不可用时才用旧的一行情绪
            try:
                _emotion_text=str(self.state.feel_text() or "").strip()
            except Exception:
                _emotion_text=""
            if _emotion_text:
                _emotion_text="【心情】"+_emotion_text
        _last_emotion_text=str(getattr(self,"_last_compact_emotion","") or "")
        # 2026-12-04：心相文本自带 [INNER_STATE] 边界，这里不再套【心情】，
        # 否则模型会收到两层标题、同一件事说两遍。
        emotion_line=_emotion_text if (_emotion_text and _emotion_text!=_last_emotion_text) else ""
        if _emotion_text:
            self._last_compact_emotion=_emotion_text
        # 2026-12-01：行为规则只从 core_rules 取一份；这里只写身份/关系事实。
        _call_name = self._call_name_of_him(alias)
        _pet_names = self._pet_names_of_me(uid)
        # 2026-12-02：群里别人喊他全名，她跟着喊了。名字从档案取，规则在 core_rules。
        _his_name = _his_call = ""
        if is_group:
            try:
                _his_all, _his_calls = self._lover_name_tiers()
            except Exception:
                _his_all, _his_calls = ([], [])
            if _his_all:
                _his_name = min(_his_all, key=len)
                _his_call = "、".join(_his_calls)
        _pet_hits, _pet_hits_lover_only = pet_name_hits(event.message_str or "")
        _pet_hit_line = ""
        if _pet_hits:
            _pet_hit_line = ("【爱称】这句里的「%s」是她爱称总表里的词，"
                             "是在叫她，不是在叫别人。" % "、".join(_pet_hits))
            if _pet_hits_lover_only and str(relation or "") != "相恋":
                _pet_hit_line += ("「%s」是阿墨对她的专属爱称；喊的人不是阿墨，"
                                  "指的也是她。" % "、".join(_pet_hits_lover_only))
        # 2026-12-06（Agent 10）：三餐记忆——被问「吃了吗/吃的啥」时给
        # 近几天明细＋更早的周总结（记录来自日程/生活模拟，见 meal_log）。
        try:
            from ..meal_log import meal_memory_context as _meal_mem_ctx
        except Exception:
            try:
                from meal_log import meal_memory_context as _meal_mem_ctx  # type: ignore
            except Exception:
                _meal_mem_ctx = None
        _meal_mem_line = ""
        if _meal_mem_ctx is not None:
            try:
                _meal_mem_line = _meal_mem_ctx(
                    self.db, str(event.message_str or ""), today_str())
            except Exception:
                _meal_mem_line = ""
        # 2026-12-06（记忆幻视）：把本轮注入的证据（记忆＋三餐行＋用户原话）
        # 暂存，出口幻觉闸门（fact_guard）要读——meal_log/记忆没记录时，
        # 「我吃了X/我会做Y」在出口被转成「记不清」这类老实话。
        try:
            from .fact_guard import stash_evidence as _stash_fact_ev
        except Exception:
            try:
                from fact_guard import stash_evidence as _stash_fact_ev  # type: ignore
            except Exception:
                _stash_fact_ev = None
        if _stash_fact_ev is not None:
            _stash_fact_ev(self, umo, memory_text=memory_text,
                           meal_line=_meal_mem_line,
                           user_text=str(event.message_str or ""))
        # 2026-12-07（上下文脱节）：把「他这轮的原话」钉在注入最前头，只接这句、
        # 别从下面那面状态墙里另挑话题。私聊专用（群聊另有对话流提示）。
        try:
            _grounding = "" if is_group else self._grounding_line(event)
        except Exception:
            _grounding = ""
        parts = [
            *([_grounding] if _grounding else []),
            *([_world_state] if _world_state else []),
            *([_pet_hit_line] if _pet_hit_line else []),
            *([_meal_mem_line] if _meal_mem_line else []),
            # 2026-12-07（life-narrative）：叙事提问才注入（命中「你以前/为什么/
            # 追求/失去/希望成为谁」时给叙事线；普通闲聊轮为空、不占预算）。
            *([_narrative_block] if _narrative_block else []),
            *([_draw_live_line] if _draw_live_line else []),
            "【你是谁】角色本名 " + self_name + "（账号昵称 " + self_qq_nick
            + "，群名片 " + self_display + "，UID " + (self_uid or "未知") + "，问哪个答哪个）。",
            *([_social_identity_line] if _social_identity_line else []),
            *([_social_avatar_line] if _social_avatar_line else []),
            "【对方】QQ昵称 " + self._clean_call_name(sender_nick, uid)
            + "，UID " + uid + "；你叫他「" + (_call_name or "你") + "」"
            + ("，他叫你「" + _pet_names + "」" if _pet_names else "") + "。",
            # 常驻规则（设定/归属/不外泄/说话/称呼/别报日程/先接住/身份/随口提的东西）
            # 2026-12-06：no_jargon 每轮都带——内部检索机制词（检索/abstain/闸门/库里/漂移）
            # 不进对话，私聊群聊一视同仁。
            # 2026-12-07：dignity 每轮都带——她认为自己是人（骄傲/底线/好恶），
            # 被冒犯会不高兴、被尊重才好好回应（规则在 core_rules，人格长文在 persona_core）。
            *_core_parts(
                name=self_name, call_name=_call_name, pet_names=_pet_names,
                group=is_group, sender=sender_nick,
                his_name=_his_name, his_call=_his_call,
                knowledge_qa=_looks_knowledge_qa(event.message_str or ""),
                no_jargon=True,
                dignity=True,
            ),
            # 2026-11-23 20:08：「我和小澜什么关系」她答不上来，其实档案里就是「熟识」。
            *(
                [
                    "【他说到的人】这句话里点到的人你认识，不是陌生人，别问「这是谁 / 哪个X」。\n"
                    + "\n".join(_mention_lines)
                    + "\n他问「我和X是什么关系」问的是他和X：你知道的只有你和X的关系，"
                    "他和X的交情别替他编，也别答成「我和她」——直说不清楚就行。"
                ]
                if _mention_lines else []
            ),
            "【时间】" + snap["datetime_text"],
            *([emotion_line] if emotion_line else []),
            "【生理期】" + snap["period"]["phase"] + "第" + str(snap["period"]["day"]) + "天",
            "【身体】" + snap["health"]["status"],
            *([self._sick_line(snap, can_ask_money)] if snap["health"].get("sick") else []),
            *([self._doctor_line()] if self._doctor_line() else []),
            "【天气】" + snap["weather_text"] + "（冷热只按这一条）",
            # 2026-12-06：位置/日程是内在状态——被问才说，别主动汇报行踪
            # （硬规则【别报日程】在 core_rules；这行只供事实，别让模型当话题播报）。
            "【正在】" + snap["activity"].get("activity", "休息") + "（" + self._short_place(snap["activity"].get("place", "家")) + "）（内在状态，被问才说，别主动汇报行踪）",
            *([self._drive_line(snap)] if self._drive_line(snap) else []),
            *self._route_lines(snap),
            *self._promise_lines(snap),
            # 2026-12-06（Agent8：上下文瘦身）：钱/投资行按本轮消息关键词门控——
            # 闲聊轮不注入钱包/持仓/欠账（economy._MONEY_KEYS），谈钱才注入。
            # gift/repay 是事件驱动回执（钱刚到账必须马上有反应），不门控。
            self._money_line(event.message_str or ""),
            "【钱的事】缺钱只在私聊跟恋人开口；群里和外人面前不提钱。",
            *([self._gift_line(private_chat)] if self._gift_line(private_chat) else []),
            *([self._borrow_line(can_ask_money, event.message_str or "")] if self._borrow_line(can_ask_money, event.message_str or "") else []),
            *([self._debt_line(can_ask_money, event.message_str or "")] if self._debt_line(can_ask_money, event.message_str or "") else []),
            *([self._repay_line(private_chat)] if self._repay_line(private_chat) else []),
            self._invest_line(event.message_str or ""),
            "【与对方关系】" + relation + "（只按 UID 判；昵称、爱称、自称都可能不是本人，对不上就不用恋人语气）。",
            "【语气】" + self._tone_with_continuity(umo, self.state.tone_text(snap, relation)),
            # 2026-12-07（08 表达系统）：表达资产×PsycheState 状态约束×真实上下文——
            # 每轮从当前状态重建这段（状态是源，prompt 是投影），不是每轮重新
            # 生成标准答案；表达系统不可用/无 psyche → 空串（不注入，fail-open）。
            self._expression_system_line(event, relation, is_group),
            # 2026-12-06（liberal-arts）：知识题时她的理解/联想/感受（无画像时为空）。
            *_larts_lines,
            *([self._speech_samples_line()] if self._speech_samples_line() else []),
            # 2026-12-06（Agent8：根治八股＋真人短句）：出口闸门之外，提示词这头
            # 也要把硬规则写明——用户实测回复仍模板化/排比/客套、且太长。
            "【回复硬规则】单条最多 40 字，一次只说一件事；想说多的，分成几条短的连发。"
            "禁排比，禁「首先/其次/最后」，禁「总之/综上」，禁客套（希望有帮助/随时找我），"
            "禁书面连接词（然而/因此/此外）。宁短勿长，宁白勿文。"
            "步骤/教程不逐条编号（不写「1. 2.」「第一步/第二步」），挑最要紧的一两步口语带过，别像说明书；"
            "少用命令式（「你去/你过来/把…热一下」），改商量口吻（「要不/你试试/…呗」）。"
            "安慰不鸡汤（我懂你的感受/一切都会好的），被怼不道歉，"
            "禁「为您/让您」服务腔，不写文艺小说腔（时光荏苒/嘴角勾起）。"
            "动词跟当前情况一致（在看综艺就说「看」别说「拍」，在拍照才说「拍」）；"
            "口语省多余主语（「干脆…」就行，别「我干脆…」）；不通顺/自相矛盾的句子改通顺再发。",
        ]
        if not is_group:
            # 2026-11-21：私聊也得知道自己在哪些群、有多少好友、最近谁新来。
            try:
                for _circle_line in self._circle_context_lines(event, False):
                    parts.append(_circle_line)
            except Exception as exc:
                logger.debug("[amo] 社交圈提示失败: %s" % exc)
            parts.extend(self._his_state_lines(umo))
            # 短回话锚点：见 _private_answer_anchor。这里只负责把它变成一句事实。
            try:
                _anchor = str(getattr(event, "amo_answer_anchor", "") or "").strip()
                if _anchor:
                    parts.append(_anchor)
            except Exception:
                pass
        parts.extend(self._leek_lines(can_ask_money))
        try:
            city_block = _city_block(self.db.kv_get("his_city", "") or "")
        except Exception:
            city_block = ""
        if city_block:
            parts.append(city_block)
        try:
            travel_row = self.db.kv_get("travel", {}) or {}
            if (
                isinstance(travel_row, dict)
                and str(travel_row.get("city") or "").strip()
                and str(travel_row.get("start_day") or "") <= today_str()
            ):
                travel_city = str(travel_row["city"])
                try:
                    travel_spots = _city_pick_spots(self.scenic_spots(), travel_city, today_str())
                except Exception:
                    travel_spots = []
                travel_text = _city_travel_block(
                    travel_city, weekday=_now().date().weekday() < 5, spots=travel_spots,
                )
                if travel_text:
                    parts.append(travel_text)
        except Exception:
            pass
        try:
            place = self.db.kv_get("he_place", {}) or {}
            if isinstance(place, dict) and place.get("away"):
                where = str(place.get("city") or "").strip()
                if where:
                    parts.append(
                        "【他在" + where + "】他人不在东莞、也不在家，你们不同城。"
                    )
                else:
                    parts.append(
                        "【他在外地】他人不在东莞、也不在家，具体在哪他没细说。"
                    )
        except Exception:
            pass
        try:
            he_city = str(self.db.kv_get("he_city", "") or "").strip()
            my_city = str(self.db.kv_get("his_city", "") or "").strip()
            _tv = self.db.kv_get("travel", {}) or {}
            _tv_active = bool(
                isinstance(_tv, dict) and str(_tv.get("city") or "").strip()
                and str(_tv.get("start_day") or "") <= today_str()
            )
            if he_city and he_city != my_city and not _tv_active:
                parts.append(
                    "【他在】他现在在 " + he_city + "，你还在 " + (my_city or "自己的所在地")
                    + "；你们不同城，涉及现实见面/带东西先按这个距离判断。"
                )
        except Exception:
            pass
        if wander_text:
            parts.append(wander_text)
        if is_group:
            # 2026-11-21：她不知道自己在哪个群、还加过哪些群。先把群名摆在她眼前。
            try:
                for _circle_line in self._circle_context_lines(event, True):
                    parts.append(_circle_line)
            except Exception as exc:
                logger.debug("[amo] 群信息提示失败: %s" % exc)
            # 「刚才谁在跟谁说话」：以前群聊只给一句「这条是不是在跟你说话」，
            # 模型看不到前因后果，就把群里别人之间的问答当成在回答她
            # （2026-11-20 19:04 实例：真的懈回火拼「都有」，她接成「我什么时候抛过你」）。
            try:
                flow = []
                for row in (self._recent(umo, 6) or []):
                    if not isinstance(row, dict):
                        continue
                    content = str(row.get("content") or "").strip()
                    if not content:
                        continue
                    who = str(row.get("name") or row.get("sender") or row.get("nick") or "").strip()
                    if str(row.get("role") or "") in ("assistant", "bot"):
                        who = self_name
                    elif not who:
                        who = "群友"
                    try:
                        try:
                            from .bots import tag as _bot_tag
                        except ImportError:
                            from bots import tag as _bot_tag  # type: ignore
                        who = _bot_tag(who, row.get("uid") or "", store=self.db)
                    except Exception:
                        pass
                    flow.append("- %s：%s" % (who, content[:40]))
                if flow:
                    parts.append(
                        "【刚才谁在跟谁说话】\n" + "\n".join(flow[-5:]) + "\n"
                        "看清楚：这是群里几个人在互相说话。没有点你的名字、没有 @ 你、"
                        "也没有接着你上一句说的，就不是在问你。就算你想插一句，也不能把别人之间的"
                        "问答当成在回答你、在问你——别去纠正别人对你的误会，也别把话题接成你自己的事。"
                    )
            except Exception as exc:
                logger.debug("[amo] 群聊对话流提示失败: %s" % exc)
            # 群里认人：他本人在群里时，别把他的称呼当成别人在叫自己
            if str(relation or "") == "相恋":
                # 2026-11-20：群里他喊「老婆」，Amo 只当是别人在感慨、压根没接。
                parts.append(
                    "【他就在群里】这条是你对象本人（你们是相恋关系）：他叫你「老婆 / 宝宝 / 亲爱的」"
                    "就是在叫你，可以用恋人语气，但别当众腻到旁人不适。"
                )
            roster_text = self._group_roster_text(umo, uid)
            if roster_text:
                parts.append("【群里的人】（按 UID 认人，同名不同号不是一个人）\n" + roster_text)
            try:
                try:
                    from .bots import rule_line as _bot_rule
                except ImportError:
                    from bots import rule_line as _bot_rule  # type: ignore
                parts.append(_bot_rule(self.db))
            except Exception as exc:
                logger.debug("[amo] 别的机器人规则注入失败: %s" % exc)
            # 2026-12-01（用户口径）：群里别人让她点赞/看视频/帮忙，她张口就答应，
            # 看着一点也不像人。群里除了他，谁的事都不该往身上揽。
            parts.append(
                "【群里的分寸】这个群里只有他是你的人。别人让你点赞、投币、看视频、帮忙、"
                "下载什么，别应承、别许诺「回头」「等会儿」「到了就」——一句带过，或者干脆不理。"
            )
            try:
                speakers = self._group_speaker_count(umo)
            except Exception:
                speakers = 0
            quote_at = self.cfg_int("quote_group_speaker_threshold", 3)
            if speakers:
                parts.append(
                    "【群聊人数】最近十分钟有 %d 个人在说话%s。"
                    % (speakers, "，人多、消息刷得快，回话尽量短" if quote_at > 0 and speakers >= quote_at else "")
                )
        # 2026-12-03：反击授权不再走这里。它以前落在 task 层（配额 400 token，
        # audit 常年 task=398/400 trimmed=task），判定链通了、授权却被预算丢掉。
        # 现在由 main.on_llm_request 直接注入 <amo_state>（见 hostility.build_hint）。
        try:
            _diary_q = str(event.message_str or "")
            if any(word in _diary_q for word in ("日记", "偷看", "日记本")):
                _diary_seed = str(_diary_q) + "|" + str(now_ts() // 60)
                _written_hints = _diary_pick_hints(_DIARY_WRITTEN, 8, _diary_seed)
                _show_hints = _diary_pick_hints(_DIARY_SHOW, 8, _diary_seed)
                parts.append(
                    "【日记】你有自己的日记，每天写一篇，存在你自己的电脑里，是你的私人东西。"
                    "**不要主动跟他提日记**，不问他就不说；只有他问起（写没写/写日记吗/想看）时才接话。"
                    "他问写了没，就随口答，别每次都一样（也可以自己造新说法），比如："
                    + "、".join("「" + item + "」" for item in _written_hints) + "；"
                    "他说想看，就换着撒娇拒绝（也别每次同一句），比如："
                    + "、".join("「" + item + "」" for item in _show_hints) + "；"
                    "最多念一句给他，不要整篇念出来。"
                )
        except Exception:
            pass
        if re.search(r"(怎么|如何|为什么|步骤|怎么办|该怎么做|教程|方法|建议|教我|能不能|是什么|该不该|可不可以)", event.message_str or ""):
            parts.append("【回答方式】这是咨询/步骤类问题：先给结论，最多 2-3 句，口语化，保留角色感，不要客服腔。")
        if is_weather_query(event.message_str or ""):
            try:
                parts.append(await self._weather_query_context(event.message_str or ""))
                parts.append(
                    "【天气怎么答】只按【天气查询】里的数据答：先答他问的那一档（现在/今天/明天），"
                    "一两句就够；里面没有的数字、雨雪、温度一律不要编，就说“我这边看不太准”。"
                    "他问“明天要不要带伞/降温没”就直接照明天那条说。"
                )
            except Exception as exc:
                logger.debug("[amo] 天气查询注入失败: %s" % exc)
        if relation == "相恋":
            # 2026-11-23：跟 reply.py 同一份分级授权，别再各写一份文案。
            try:
                try:
                    from .hostility import lover_anger_hint as _anger_hint
                except Exception:
                    from hostility import lover_anger_hint as _anger_hint  # type: ignore
                _mood_line = _anger_hint(snap.get("feel_rel") or {})
            except Exception as _mood_exc:
                logger.debug("[amo] 恋人情绪分级失败: %s" % _mood_exc)
                _mood_line = ""
            if _mood_line:
                parts.append(_mood_line)
        if getattr(event, "amo_impersonation", False):
            parts.append(
                "【冒充警告】当前 UID 不是你的恋人，却在冒充或使用恋人称呼；"
                "直接拆穿/怼回去，不要承认，不要用恋人语气，也不要报 QQ。"
            )
        if self._recent_bot_initiated(umo):
            parts.append("【你主动发起】你刚主动给ta发过消息，ta现在回复你；不要说自己被吵醒/被打扰，正常接话。")
        identity_words = bool(
            re.search(r"(?<![a-z])ai(?![a-z])", (event.message_str or "").lower())
        ) or any(word in (event.message_str or "").lower()
                 for word in ("机器人", "人机", "人工智能", "不是真人", "程序"))
        at_me = False
        try:
            if not event.is_private_chat():
                for component in event.message_obj.message:
                    if (isinstance(component, Comp.At)
                            and str(getattr(component, "qq", "")) == str(event.get_self_id())):
                        at_me = True
                        break
        except Exception:
            at_me = False
        if at_me and identity_words:
            parts.append(
                "【身份质疑】对方 @ 你并质疑/骂你是机器人。只回一句装傻反问"
                "（“哪有机器人？我怎么没看见？”），不要承认、不要自证、不要解释。"
                "没被 @ 时，别人聊机器人/AI 一律当没看见，不接话。"
            )
        if self._disturb_active(umo):
            relation = profile.get("relation", "普通")
            if relation in ("相恋", "熟识"):
                parts.append(
                    "【被打扰】你刚被吵醒/上班被连续打扰，心情不好；"
                    "对亲近的人会抱怨、撒娇、说“困死了/别闹”，不是真的翻脸。"
                )
            else:
                parts.append(
                    "【被打扰】你刚被吵醒/上班被连续打扰，心情很差；"
                    "对不熟的人会直接怼：比如“神经吧？都不睡觉/上班吗？”，语气冲，但不要人身攻击。"
                )
        if self._depressed_active(uid):
            parts.append(
                "【低落】你最近主动找对方多次都没得到回应，现在很抑郁、委屈，"
                "需要对方哄你；回复会冷淡、低落，或者直接说“你是不是不想理我”。"
            )
        # 按需检索人格档案：只在这句话真问到身份/资产/家里时才注入，闲聊不占 token。
        try:
            archive_line = await self.llm.persona_answer(umo, event.message_str or "")
            if archive_line:
                parts.append(
                    "【档案原文】下面是她本人档案里的原文，按它说，不许改写身份、职业、资产和关系：\n"
                    + archive_line
                )
        except Exception:
            pass
        _relation_q=bool(re.search(r"(关系|朋友|同事|家人|对象|老婆|老公|认识|谁是|谁跟|和谁)",event.message_str or ""))
        relation_network=self._relation_network_text(uid) if _relation_q else ""
        if relation_network:
            parts.append("【关系网】\n" + relation_network)
        _state_text = ""
        try:
            _state_text = self._state_render(uid, event.message_str or "")
        except Exception as exc:
            logger.debug("[amo] 当前状态注入失败: %s" % exc)
        if _state_text:
            parts.append(_state_text)
        if memory_text:
            parts.append("【关于对方的记忆】\n" + memory_text)
        if cross_text:
            parts.append(cross_text)
        if time_text:
            parts.append(time_text)
        # 私聊最近几句（含她自己说过的话）：防止「刚说完就不认」
        if render_recent_block is not None and not is_group:
            # 群聊的历史已经由上面的【刚才谁在跟谁说话】给过一份，别再重复注入
            try:
                rows_now = self._recent(umo, 4)
                body_now = (event.message_str or "").strip()
                rows_now = [
                    row for row in rows_now
                    if not (str(row.get("role")) == "user"
                            and str(row.get("content") or "").strip() == body_now)
                ]
                keep = 3
                recent_text = render_recent_block(rows_now[-keep:], "你", keep)
            except Exception:
                recent_text = ""
            if recent_text:
                parts.append(
                    "【最近对话】（包含你自己说过的）\n" + recent_text + "\n"
                    "他说“你刚才说过X/你什么时候说过”时，以这里为准；找不到也别否认，"
                    "说“可能是我说的，我记混了”，绝不能说“你自己看岔了/我没说过”。"
                )
        if re.search(r"(记住|以后喊|以后叫|喊他|喊她|叫他|叫她|称呼他|称呼她)", event.message_str or ""):
            parts.append(
                "【识人回应】对方在让你记称呼/认人。不要复述 @昵称、QQ号、群号或后台字段；"
                "只自然答应，例如“好，我记住了，这是你朋友吗”，不要把人机式记录念出来。"
            )
        try:
            _is_private_event = bool(event.is_private_chat())
        except Exception:
            _is_private_event = False
        try:
            if (
                str(self.db.kv_get("weather_alert_open", "") or "") == today_str()
                and _is_private_event
            ):
                parts.append(
                    "【天气提醒之后】你今晚已经提醒过他天气了，他说“知道了/好/嗯/收到”就自然应一句，"
                    "不要再提天气、带伞、加衣服，也不要追问；只有他主动再问天气才回答。"
                )
        except Exception:
            pass

        try:
            merged_count = int(event.get_extra("amo_debounce_count") or 0)
        except Exception:
            merged_count = 0
        if merged_count > 1:
            parts.append(
                "【连发合并】对方在几秒内连发了 %d 条，用「｜」隔开，合起来当一句话看。"
                "其中问到你的（回不回家、吃没吃），先答你自己的安排和情况，再顺手接他的话题、给建议；"
                "不要理解成他在纠结什么，也不要替他说“你还没进店/你还在排队”。" % merged_count
            )
        try:
            last_at = to_float(self._last_reply_at.get(event.unified_msg_origin), 0)
        except Exception:
            last_at = 0.0
        try:
            is_private = bool(event.is_private_chat())
        except Exception:
            is_private = False
        if is_private and last_at and now_ts() - last_at <= 120:
            parts.append(
                "【刚答过】你 %d 秒前刚回过他这件事。如果他现在说的还是同一件事，"
                "不要把刚才的话换个说法再说一遍：最多补一句新的，或者一句带过（“嗯，就这么办”）。"
                % int(max(1, now_ts() - last_at))
            )

        try:
            wear_hint = await self._outfit_request_hint(event)
            if wear_hint:
                parts.append(wear_hint)
        except Exception as exc:
            logger.debug("[amo] 换装识别失败: %s" % exc)
        try:
            pending_hint = await self._fulfill_outfit_pending()
            if pending_hint:
                parts.append(pending_hint)
        except Exception as exc:
            logger.debug("[amo] 回家换装补做失败: %s" % exc)
        # 2026-12-01：媒体类型统一由 Media 层判断（media_type.py）。
        # 这里不再用正则猜「是不是表情」，也不注入大段「怎么理解表情包」。
        try:
            try:
                from .media_type import detect_media
            except Exception:
                from amo_core.media_type import detect_media  # type: ignore
            _media_now = detect_media(event, str(getattr(event, "message_str", "") or ""))
            if _media_now.reaction_only:
                parts.append("【表情】对方发了个表情，按情绪接一句；不用描述画面。")
            elif _media_now.has_image and not _media_now.has_sticker:
                parts.append("【图片】对方发了张图，正常理解；图里的人不是你。")
        except Exception as exc:
            logger.debug("[amo] 媒体类型判断失败: %s" % exc)

        try:
            _desk = self._desk_line(event)
            if _desk:
                parts.append(_desk)
        except Exception:
            pass
        try:
            _fam = self._family_line(event)
            if _fam:
                parts.append(_fam)
        except Exception:
            pass
        try:
            _world = self._world_line(event)
            if _world:
                parts.append(_world)
        except Exception:
            pass
        if (not is_group) and first_person_experience is not None:
            body_now = event.message_str or ""
            try:
                if first_person_experience(body_now):
                    parts.append(
                        "【归属】他刚说的「" + truncate(body_now, 36) + "」是他自己的经历，不是你做的；"
                        "不要接成“我也在/我也吃了/我也去了”。"
                    )
                elif now_ts() - to_float(getattr(self, "_attribution_alert", {}).get(umo, 0), 0) < 600:
                    parts.append("【归属】上一轮你把他的经历说成了自己的；这次分清：他说的是他，你说的是你。")
            except Exception:
                pass
        try:
            if event.get_extra("amo_speak_ask"):
                parts.append(
                    "【要不要开口】你只会发出你写的正文：写了就一定会被发出去，不写才是不说话。"
                    "**不要写任何标记、也不要解释你的决定**。"
                    "不想开口就只写一行 SPEAK 0，别的什么都不写——在睡觉、犯困、忙、"
                    "没兴趣、插不上话，都算不想开口。"
                    "别在正文里声明你不回哪一条、不接哪句话。"
                    "接不接由你自己看：有意思、想接、跟你有关，就正常说话；不勉强。"
                )
        except Exception:
            pass
        # 2026-12-03：群聊注意力层的上下文不在这里注入。它原来落 task 层
        # （配额 400 token，audit 常年 task=400/400 trimmed=task），预算一满
        # 整块被丢，于是「她被叫醒了却不知道在聊什么」。现在跟反击授权一样，
        # 在 on_llm_request 里绕过预算直投 <amo_state>。
        # 2026-12-06（Agent4 · 断链修复）：adjust_budget 此前是死代码（全仓无调用），
        # 记忆类问题（"记得/以前/上次"）拿不到 18% 记忆层配额，召回的记忆塞不进
        # 默认 13%（≈520 token≈346 汉字）。在这里接线：按本轮消息意图调整层配额
        # （记忆意图轮 720 token，6 条召回塞得下）。
        try:
            self._budget_for(umo).adjust_budget(event.message_str or "")
        except Exception:
            pass
        # 2026-12-07（人格层）：按语境激活维度（律法/道德/共情/身心/社会性/行动）
        # ＋每轮一条随机性；信号全部来自本轮快照，fail-open 返回空列表。
        try:
            parts.extend(self._personhood_lines(event, snap, relation, is_group))
        except Exception:
            pass
        parts = self._lean_parts(parts, umo)
        return "\n".join(parts)

    def _personhood_lines(self, event, snap, relation, is_group):
        """人格层注入（2026-12-07）：成为人的维度按语境激活＋每轮随机性。

        定义在 persona_core（PERSONHOOD_CORE/personhood_hint），这里只取信号：
        - 身体：snap.health / snap.physiology（fatigue、hunger_drive）＋睡眠账本困意；
        - 心情：snap.feel_rel（sadness/anger ≥62 → low；joy ≥62 → up）；
        - 语境：对方原话（律法/道德/共情/行动词表）＋是否群聊；
        - 随机性 seed：按分钟取桶——同一分钟内稳定，跨分钟会变（不可完全预测）。
        任何一步拿不到就跳过该维度（fail-open），绝不阻断回复。
        """
        try:
            try:
                from .persona_core import personhood_hint as _ph_hint
            except ImportError:  # pragma: no cover
                from persona_core import personhood_hint as _ph_hint  # type: ignore
        except Exception:
            return []
        try:
            snap = snap if isinstance(snap, dict) else {}
            health = snap.get("health") if isinstance(snap.get("health"), dict) else {}
            physio = snap.get("physiology") if isinstance(snap.get("physiology"), dict) else {}
            drowsy = False
            try:
                _sleep = getattr(self, "sleep", None)
                if _sleep is not None and callable(getattr(_sleep, "drowsy_line", None)):
                    drowsy = bool(str(_sleep.drowsy_line() or "").strip())
            except Exception:
                drowsy = False
            mood = ""
            try:
                _feel_rel = snap.get("feel_rel") if isinstance(snap.get("feel_rel"), dict) else {}
                _sad = to_float(_feel_rel.get("sadness"), 50.0)
                _ang = to_float(_feel_rel.get("anger"), 50.0)
                _joy = to_float(_feel_rel.get("joy"), 50.0)
                if max(_sad, _ang) >= 62.0:
                    mood = "low"
                elif _joy >= 62.0:
                    mood = "up"
            except Exception:
                mood = ""
            try:
                _seed = int(now_ts() // 60)
            except Exception:
                _seed = None
            return _ph_hint(
                getattr(event, "message_str", "") or "",
                group=bool(is_group),
                health_ok=str(health.get("status") or "健康") == "健康",
                fatigue=to_float(physio.get("fatigue"), 0.0),
                hunger=to_float(physio.get("hunger_drive"), 0.0),
                drowsy=drowsy,
                mood=mood,
                seed=_seed,
            )
        except Exception as exc:
            logger.debug("[amo] 人格层注入失败: %s" % exc)
            return []

    async def _recall(self, uid, text, event=None):
        """记忆只来自记忆库（Astr_Amo_data）。

        陪伴自己不存记忆：读也只读记忆终端，读不到再退旧的插件库。
        """
        limit = max(1, min(50, self.cfg_int("memory_recall_limit", 6)))
        if self.cfg_str("context_style", "lean").strip().lower() == "lean" and event is not None:
            try:
                if not event.is_private_chat():
                    limit = min(limit, 4)
            except Exception:
                pass
        memories = []
        allow_recall = True
        hub = self._memory_hub()
        if hub is not None:
            try:
                private = True
                try:
                    private = bool(event.is_private_chat()) if event is not None else True
                except Exception:
                    private = True
                if not private and len(str(text or "").strip()) <= 3:
                    limit = min(limit, 2)   # 群聊短消息只补 2 条，避免一句“猫”塞满提示词
                allow_recall = hub.should_recall(text, private)
                if allow_recall:
                    scope = "private"
                    group_id = ""
                    if event is not None and not private:
                        scope = "group"
                        try:
                            group_id = str(event.get_group_id() or "")
                        except Exception:
                            group_id = ""
                    memories = await hub.recall(uid, text, limit, scope, group_id, event=event)
            except Exception as exc:
                logger.debug("[amo] 能力层召回失败: %s" % exc)
                memories = []
        # 能力层说“这轮不召回”（群聊长消息抽样）时，后面的兜底也不能绕开它。
        # 以前这里不管 should_recall 的结果，兜底照样从数据插件捞记忆，
        # 群聊抽样实际上完全失效。
        if allow_recall and not memories:
            # 能力层已经选的是数据终端时，再调一次 _data_memory_recall 只是把
            # 同一个 recall 再跑一遍（空结果时尤其常见）；只有能力层没选数据终端
            # 或能力层不可用时才走这条兜底。
            if hub is None or getattr(hub, "active_name", "") != "amo_data":
                try:
                    memories = await self._data_memory_recall(uid, text, limit, event)
                except Exception as exc:
                    logger.debug("[amo] 记忆终端召回异常: %s" % exc)

        # 2026-12-06（Agent4 · 断链修复）：平台自主召回接线曾被 rsync 冲掉两次
        # （_data_platform_recall 沦为无调用方孤儿函数），数据平台的 CONFIRMED
        # 证据因此进不了 _recall→注入链。按 13:40 备份原样恢复。
        if allow_recall:
            try:
                remote_memories = await self._data_platform_recall(uid, text, limit, event)
                if remote_memories:
                    memories.extend(remote_memories)
            except Exception as exc:
                logger.debug("[amo] 共享长期记忆合并失败: %s" % exc)

        unique = []
        seen = set()
        for item in memories:
            content = str(item.get("content", "")).strip()
            key = re.sub(r"[\s，。！？!?、；;：:]+", "", content).lower()
            if not key or key in seen:
                continue
            seen.add(key)
            unique.append(item)
        memories = unique[:max(1, self.cfg_int("memory_recall_limit", 6))]
        if not memories:
            return [], ""
        # 2026-12-06（Agent4 · 召回深化）：按 tier 降序渲染——预算层按字符截断，
        # 珍贵/重要记忆必须排前面，否则截断先砍掉最有价值的证据（平台自主召回
        # 的 CONFIRMED 证据原先排在最后，最先被截掉）。稳定排序：同 tier 保持原序。
        memories = sorted(memories, key=lambda item: -to_int(item.get("tier"), 0))
        lines = []
        for item in memories:
            source = str(item.get("source") or "")
            if str(item.get("status") or "") == "superseded":
                label = "旧记忆（历史，不是现在）"
            elif source == "amo_data":
                label = "记忆"
            elif source == "companion":
                label = "陪伴记忆"
            else:
                tier = to_int(item.get("tier"))
                label = "珍贵" if tier >= 2 else ("重要" if tier == 1 else "普通")
            who = str(item.get("name") or "").strip()
            prefix = (who + "：") if (who and source in ("hub", "amo_data")) else ""
            # 老记忆里常有"今天/昨晚/刚才"这种相对说法：注入时补一个记录日期，
            # 免得她把 11-04 的事当成"昨晚"（用户反馈过一次）。
            body = str(item.get("content", ""))
            rel_words = ("今天", "今晚", "昨天", "昨晚", "刚才", "刚刚", "前天", "这会儿", "这两天")
            created = to_int(item.get("created_at"))
            # 记忆库带回的相对时间（刚刚 / 3 小时前 / 昨天下午）：这是时间路召回
            # 的另一半，直接写进括号里，比让她自己从日期算日子靠谱。
            age_text = str(item.get("age_text") or "").strip()
            if age_text:
                body = "（%s）%s" % (age_text, body)
            if created and any(w in body for w in rel_words):
                try:
                    day = datetime.fromtimestamp(created)
                    if day.strftime("%Y-%m-%d") != _now().strftime("%Y-%m-%d"):
                        body = "（记于 %s）%s" % (day.strftime("%m-%d"), body)
                except Exception:
                    pass
            # 记忆都是“关于他”的：没名字的统一补「他：」，避免模型把「脸疼」当成自己的感受
            if not prefix and not body.startswith(("他", "她", "用户")):
                prefix = "他："
            lines.append("· " + prefix + body + "（" + label + "）")
        if lines:
            lines.append("（记忆里出现的『今天/昨晚/刚才』是当时记下的说法，不是现在；对不上就以他刚说的为准。）")
            # 2026-11-17：她身上是黑的「及膝黑袜」，嘴上却说成白丝。
            # 偏好类记忆（「他喜欢白丝」）进上下文时会被加上「他：」，读起来像她自己的现状。
            # 这里补一句定性：记忆里「他喜欢X」只在说他的口味，不是她现在穿的颜色。
            lines.append("（记忆里「他喜欢…/他想要…」说的是他的口味，不是你现在穿的东西；"
                         "你现在穿什么颜色，只看【穿戴事实】那一条。）")
        text = "\n".join(lines)
        budget = self.cfg_int("memory_inject_max_chars", 600)
        if budget > 0 and len(text) > budget:
            text = text[:budget]
            if "\n" in text:
                text = text.rsplit("\n", 1)[0]
        return memories, text

    async def _cross_platform_context(self, event, uid):
        """同一个人的其他平台（QQ / 飞书）说过什么，拼成一段给提示词用。"""
        mem = self._data_mem()
        if mem is None or not uid:
            return ""
        platform = self._platform_of(event)
        try:
            # 两个平台共用一个近聊池：只要 6 条的话，他在这头连聊几句就把另一头挤没了。
            detail = await self._data_call("person_context", self._data_bot_id(), platform, str(uid), 24)
        except Exception:
            return ""
        if not detail:
            return ""
        others = [
            item for item in (detail.get("others") or [])
            if str(item.get("uid") or "") and str(item.get("uid")) != str(uid)
        ]
        recent = detail.get("recent") or []
        lines = []
        if others:
            labels = []
            for item in others:
                labels.append("%s（%s）" % (item.get("label") or item.get("platform"), item.get("uid")))
            lines.append(
                "【跨平台】这个人在 " + "、".join(labels) + " 也是同一个人；"
                "不管他在哪个平台说话，都是同一个人在跟你聊。"
            )
        other_lines = []
        my_lines = []
        for item in recent:
            item_platform = str(item.get("platform") or "")
            if item_platform and item_platform == str(platform):
                # 本平台的近聊已经在 _recent() 里，不重复
                continue
            if not item_platform and str(item.get("uid") or "") == str(uid):
                continue
            text = str(item.get("content") or "").strip().replace("\n", " ")
            if not text:
                continue
            label = item.get("label") or item.get("platform") or "别的平台"
            line = "· [%s] %s" % (label, text[:120])
            if str(item.get("role") or "") == "bot":
                # 她自己说的：只留最近两句，够判断「另一边已经改口了」
                my_lines.append(line)
                continue
            other_lines.append(line)
        if other_lines:
            # 约定最新在尾部，取尾部而不是开头，免得喂最旧的几句
            lines.append("他在别的平台最近说过：\n" + "\n".join(other_lines[-2:]))
            lines.append(
                "这些事他已经在别的平台说过了，不要当成没说过、也不要再问一遍；"
                "不要把平台名、编号念出来。"
            )
        if my_lines:
            lines.append("你自己在别的平台最近说过：\n" + "\n".join(my_lines[-1:]))
            lines.append(
                "这些是你自己说的，不是他说的；别复述、别重复，"
                "和现在对不上就以【正在】为准，自然改口。"
            )
        return "\n".join(lines)


__all__ = [
    "ContextMixin",
]
