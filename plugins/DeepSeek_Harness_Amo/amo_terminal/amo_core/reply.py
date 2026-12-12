# -*- coding: utf-8 -*-
"""Amo 终端 · 回复组装（ReplyMixin）

从 main.py 的 HumanCorePlugin 整块搬出来的方法，方法体逐行未改。
由 HumanCorePlugin(..., ReplyMixin, Star) 混入，self.* 照旧可用。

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
    from .core_rules import core_parts as _core_parts, looks_knowledge_qa as _looks_knowledge_qa
    from .core_rules import asks_about_activity as _asks_activity
    from .core_rules import strip_unasked_where_broadcast as _strip_where
except ImportError:  # pragma: no cover
    from core_rules import core_parts as _core_parts, looks_knowledge_qa as _looks_knowledge_qa  # type: ignore
    from core_rules import asks_about_activity as _asks_activity  # type: ignore
    from core_rules import strip_unasked_where_broadcast as _strip_where  # type: ignore
except Exception:  # pragma: no cover - 规则模块缺失也不许阻塞回复
    def _asks_activity(_text):  # type: ignore
        return False   # 规则模块缺失时按「没被问」处理，位置/日程别注入
    def _strip_where(_text):  # type: ignore
        return _text   # 剥不动就原样发，别阻塞回复
try:
    from .emotion_interpreter import EmotionInterpreter
except ImportError:
    try:
        from emotion_interpreter import EmotionInterpreter
    except Exception:
        EmotionInterpreter = None
try:
    from .grammar_guard import guard_reply as _guard_reply
except ImportError:  # pragma: no cover
    try:
        from grammar_guard import guard_reply as _guard_reply  # type: ignore
    except Exception:
        _guard_reply = None

# 2026-11-30：导入上下文预算器
try:
    from .context_budget import ContextBudget
except ImportError:
    try:
        from context_budget import ContextBudget  # type: ignore
    except Exception:
        ContextBudget = None

STYLE_HINTS = {
    "soft": "整体语气温柔、软一点。",
    "cool": "整体语气清淡、克制一点。",
    "lively": "整体语气活泼、有精神。",
    "mature": "整体语气成熟、稳一点。",
}


def attach_quote_to_segment(chain, quote_id, idx):
    """多段回复：引用只挂第 1 段，后面几条不挂（真人不会句句引用）。

    2026-12-04 生产热修（用户口径：群聊引用接回来、私聊不引用）的落点。
    返回 True 表示这次往链首插了 Comp.Reply；链构造异常交给调用方兜。
    """
    if not quote_id or idx != 0:
        return False
    chain.insert(0, Comp.Reply(id=str(quote_id)))
    return True


def attach_quote_to_chain(chain, quote_id):
    """单段回复：引用挂在 result.chain 链首；链里已有引用就不重复挂。"""
    if not quote_id:
        return False
    if any(isinstance(comp, Comp.Reply) for comp in chain):
        return False
    chain.insert(0, Comp.Reply(id=str(quote_id)))
    return True


# 2026-12-06（Agent8）：v4 情绪代码 → 一句自然中文（data 平台 persona_state 的词表）。
# persona_client 若直接回中文就原样用，这张表只兜英文代码。
_EMOTION_ZH = {
    "joy": "轻快，可以自然打趣",
    "affection": "软下来，会撒娇但不缠人",
    "calm": "平静自然，直接说重点",
    "annoyance": "略带刺，傲娇但仍在乎",
    "sadness": "低一些、慢一些，句子变短",
    "anxiety": "有点坐立不安，会反复确认",
    "guilt": "诚恳，不绕开责任",
    "proud": "自信，会小小得意一下",
    "fear": "有点慌",
    "anger": "在气头上",
    "surprise": "有点意外",
    "disgust": "嫌弃",
}


class ReplyMixin:

    def _ledger_path(self):
        """注入账本放插件数据目录，和人格档案缓存同级。"""
        try:
            archive_path = self.llm._archive_path()
        except Exception:
            archive_path = ""
        if not archive_path:
            return ""
        import os as _os
        return _os.path.join(_os.path.dirname(archive_path), "turn_ledger.jsonl")

    async def _v4_expression_line(self, subject=""):
        """v4 人格客户端（amo_core/persona_client.py）：取本轮表达倾向
        get_expression_hint(subject)={tone,warmth,pacing,...} 与当前情绪
        get_emotion_state(subject)={emotion,intensity,...}，压成一行提示词注入。

        fail-open：client 未安装 / 路由不可达 / 超时 / 返回不认识 → 返回空串，
        回退现有【语气】与人格，绝不阻断回复生成。只取表达倾向，不机械 dump 状态。
        """
        _pc = None
        try:
            from . import persona_client as _pc
        except Exception:
            try:
                import persona_client as _pc  # type: ignore
            except Exception:
                _pc = None
        if _pc is None:
            return ""
        hint, emo = {}, {}
        for _fname, _store in (
            ("get_expression_hint", hint),
            ("get_emotion_state", emo),   # v4 客户端实际函数名（persona_client.py）
            ("get_emotion", emo),         # 旧名兜底
        ):
            try:
                _fn = getattr(_pc, _fname, None)
                if not callable(_fn):
                    continue
                try:
                    _res = _fn(subject) if subject else _fn()
                except TypeError:
                    _res = _fn()          # 客户端不认 subject 参数：无参再试一次
                if inspect.isawaitable(_res):
                    _res = await asyncio.wait_for(_res, timeout=3.0)
                if isinstance(_res, dict):
                    _store.update(_res)
            except Exception as _pc_exc:
                logger.debug("[amo] v4 %s 不可达，用中性默认: %s" % (_fname, _pc_exc))
        # persona_client 的 get_emotion_state 把情绪嵌在 {"emotion": {...}} 里；
        # 平铺到顶层再读，兼容两种返回形状。
        _inner = emo.get("emotion")
        if isinstance(_inner, dict):
            emo = {**emo, **_inner}
        if not hint and not emo:
            return ""
        # 全中性（v4 服务没起/现在就是 calm·基线风格）→ 不注入，基础人设本就覆盖，
        # 别每轮复读一句「语气自然放松」凑数。calm 是基线状态，强度多高都不注入。
        # 2026-12-06（V4-1 深化）：数据平台的表达风格现在按「情绪×关系」适配
        # （calm·intimate → 「自然松弛，有一搭没一搭」等），不再恒为 "natural"；
        # 以「自然」开头的适配风格同属基线，同样视为中性。
        _style_now = str(hint.get("style") or "natural")
        _neutral = (
            (_style_now == "natural" or _style_now.startswith("自然"))
            and "自然" in str(hint.get("tone") or "")
            and str(emo.get("emotion") or "calm").lower() == "calm"
        )
        if _neutral:
            return ""
        bits = []
        _tone = str(hint.get("tone") or "").strip()
        if _tone:
            # 数据平台的 tone 有的自带「语气」开头（「语气低一些、慢一些」），别叠成「语气语气」
            bits.append(_tone if _tone.startswith("语气") else "语气" + _tone)
        _emo_key = str(emo.get("emotion") or "").strip()
        if _emo_key:
            _emo_zh = _EMOTION_ZH.get(_emo_key.lower(), _emo_key)
            try:
                _intensity = float(emo.get("intensity") or 0.0)
            except (TypeError, ValueError):
                _intensity = 0.0
            _emo_zh += "，情绪比较强" if _intensity >= 0.75 else ""
            bits.append("当前情绪" + _emo_zh)
        _temp = hint.get("temperature")
        try:
            _temp = float(_temp) if _temp is not None else None
        except (TypeError, ValueError):
            _temp = None
        if _temp is not None:
            if _temp < 0.35:
                bits.append("温度低一点，话更省")
            elif _temp > 0.7:
                bits.append("温度高一点，更热络")
        _rhythm = str(hint.get("rhythm") or hint.get("pacing") or "").strip()
        if _rhythm and _rhythm != "自然节奏":   # 「自然节奏」是中性值，不进提示词凑数
            bits.append(_rhythm)
        if not bits:
            return ""
        return ("【此刻表达】" + "；".join(bits)
                + "。让这点状态自然透在措辞和节奏里，别念出来，也别解释状态本身。")

    async def _compose_reply(self, event, text, snap, profile, memories, memory_text, group, note=""):
        logger.info("[amo] _compose_reply 被调用了，text=%s..." % (text[:30] if text else ""))
        umo = event.unified_msg_origin
        uid = self._canonical_uid(event)
        name = profile.get("alias") or profile.get("name") or event.get_sender_name() or "对方"
        relation = profile.get("relation", "普通")
        persona = await self.llm.persona(umo)
        world = self.state.worldview_text()
        # 2026-12-06（记忆幻视）：延迟补话这条组装链也暂存本轮证据，
        # 出口幻觉闸门（fact_guard）按 umo 读，没证据的「我吃了X」转老实话。
        try:
            from .fact_guard import stash_evidence as _stash_fact_ev
        except Exception:
            try:
                from fact_guard import stash_evidence as _stash_fact_ev  # type: ignore
            except Exception:
                _stash_fact_ev = None
        if _stash_fact_ev is not None:
            _stash_fact_ev(self, umo, memory_text=memory_text, user_text=text)
        # 2026-12-06：【别报日程】硬规则「被问才说」的检出侧——词表在
        # core_rules 只留一份（回家没/到家了吗这类行踪问法也在内）。
        asked_activity = _asks_activity(text)
        state_text = self.state.prompt_text(snap, with_activity=asked_activity)
        # 融合内分泌生理摘要
        physio_snap = snap.get("physiology") or {}
        physiology_text = ""
        if hasattr(self.state, "physiology") and self.state.physiology is not None:
            try:
                physiology_text = self.state.physiology.prompt_summary(physio_snap)
            except Exception as exc:
                logger.debug("[amo] 生理摘要生成降级: %s" % exc)
        if not physiology_text:
            physiology_text = "身体状态良好，精力充沛。\n无明显疾病。"
        tone = self._tone_with_continuity(umo, self.state.tone_text(snap, relation))
        style = STYLE_HINTS.get(self.cfg_str("reply_style", "soft"), "")
        consult = bool(re.search(r"(怎么|如何|为什么|步骤|怎么办|该怎么做|教程|方法|建议|教我|能不能|是什么|该不该|可不可以)", text or ""))
        self_name, self_uid, self_qq_nick, self_display = await self._self_identity(event)
        sender_nick = str(event.get_sender_name() or profile.get("name") or uid).strip()
        plat = self._platform_label(self._platform_of(event))
        recent = self._recent(umo, 10)
        lines = []
        current_uid = self._canonical_uid(event)
        current_place = str((snap.get("activity") or {}).get("place") or "")
        for item in recent:
            content = str(item.get("content") or "")
            role = str(item.get("role") or "")
            item_uid = str(item.get("uid") or "")
            # 当前明明在家/公司时，不把历史里“酒店/开车/逛景区”的旧幻觉再喂回模型。
            if (
                role != "user"
                and current_place in ("家", "公司", "工位")
                and not self.state._state_on_trip()
                and re.search(r"(酒店|咖啡店|咖啡|开着车|在开车|逛完|旅游|景区)", content)
            ):
                continue
            if role == "user":
                if item_uid and item_uid != current_uid:
                    who = (str(item.get("name") or "群友") + "（另一位群友）")
                else:
                    who = sender_nick or name
            else:
                # 她自己的话用角色本名标：谁说的写死，不给模型留推断空间
                who = self_name
            lines.append(who + "：" + truncate(content, 100))
        transcript = "\n".join(lines[-8:])
        # 身份/关系是事实；行为规则只从 core_rules 取一份（2026-12-01）
        system_parts = [
            persona,
            "【身份】本名 " + self_name + "，QQ昵称 " + self_qq_nick
            + "，群名片 " + self_display + "，UID " + (self_uid or "未知")
            + "；同名同昵称也按 UID 分（你 " + (self_uid or "未知") + "，对方 " + uid + "）。",
            "【对方】" + plat + " 昵称：" + sender_nick + "；UID：" + uid + "；你平时称呼：" + name,
            "【关系】你和" + name + "的关系是「" + relation + "」。",
            *_core_parts(
                name=self_name,
                call_name=self._call_name_of_him(profile.get("alias")),
                pet_names=self._pet_names_of_me(uid),
                group=bool(group),
                sender=sender_nick,
                his_name=(min(self._lover_name_tiers()[0], key=len)
                          if (group and self._lover_name_tiers()[0]) else ""),
                his_call="、".join(self._lover_name_tiers()[1]) if group else "",
                knowledge_qa=_looks_knowledge_qa(text or ""),
                no_jargon=True,
                # 2026-12-07（自尊人格）：她认为自己是人——骄傲/底线/好恶，
                # 被冒犯会不高兴、被尊重才好好回应（规则唯一来源 core_rules.dignity）。
                dignity=True,
            ),
        ]
        if world and not str(world).startswith("还没有生成"):
            system_parts.append("【世界观】\n" + str(world))
        if state_text:
            system_parts.append("【此刻状态】" + str(state_text).replace("\n", "；"))
        if physiology_text:
            system_parts.append("【身体状态】" + str(physiology_text).replace("\n", "；"))
        outfit = str((snap.get("activity") or {}).get("outfit") or "").strip()
        if outfit:
            try:
                colors = str(self.state._outfit_colors(outfit) or "")
            except Exception:
                colors = ""
            system_parts.append(
                "【穿戴事实】你现在身上就是这套：" + outfit + "。"
                + (("这套的颜色是：" + colors + "。") if colors else "")
                + "说衣服、袜子颜色时只能按这套说，不许换成别的颜色。"
            )
        if tone or style:
            system_parts.append("【语气】" + (tone or "") + " " + (style or ""))
        # 2026-12-06（Agent8）：与 _dynamic_context 的【回复硬规则】同一口径——
        # 这条组装链（延迟补话用）也要短句、禁八股。
        system_parts.append(
            "【回复硬规则】单条最多 40 字，一次只说一件事；想说多的分成几条短的。"
            "禁排比、禁「首先/其次/最后」、禁「总之/综上」、禁客套、禁书面连接词。"
            "步骤不逐条编号、不像说明书；少用命令式（「你去/你过来」），改商量口吻（「要不/你试试/…呗」）。"
            "安慰不鸡汤，被怼不道歉，禁「为您/让您」服务腔，不写文艺腔。"
            "动词跟当前情况一致（在看综艺说「看」别说「拍」）；口语省多余主语（「干脆…」别「我干脆…」）；"
            "不通顺/自相矛盾的句子改通顺再发。"
        )
        # 2026-12-06（Agent8）：v4 人格/情绪 → 本轮表达倾向（external hint，不 dump 状态）。
        # client 没装/不可达时 _v4_expression_line 内部 fail-open 返回空串，不阻断。
        try:
            _v4_subject = ""
            try:
                _v4_subject = self._data_bot_id()
            except Exception:
                _v4_subject = ""
            _v4_line = await self._v4_expression_line(_v4_subject)
        except Exception as _v4_exc:
            logger.debug("[amo] v4 表达倾向注入失败: %s" % _v4_exc)
            _v4_line = ""
        if _v4_line:
            system_parts.append(_v4_line)
        # 2026-12-07（08 表达系统）：表达资产×PsycheState 状态约束×真实上下文——
        # 这条组装链（延迟补话）也注入当前状态的表达约束，与
        # context._expression_system_line 同源。表达系统不可用 → 空串
        # （不注入，fail-open，不阻断回复生成）。
        try:
            try:
                from . import state_wiring as _sw_expr
                from . import expression_system as _es_expr
            except Exception:
                from amo_core import state_wiring as _sw_expr  # type: ignore
                from amo_core import expression_system as _es_expr  # type: ignore
            _expr_line = _sw_expr.expression_directives(
                self,
                umo=str(getattr(event, "unified_msg_origin", "") or ""),
                relationship=_es_expr.normalize_relationship(relation),
                scene="group" if group else "private",
                context=str(getattr(event, "message_str", "") or ""),
            )
        except Exception as _expr_exc:
            logger.debug("[amo] 表达系统注入失败（正常回）: %s" % _expr_exc)
            _expr_line = ""
        if _expr_line:
            system_parts.append(_expr_line)
        # 2026-12-06（knowledge_voice，rsync 灾害后重建）：这条组装链（延迟补话/主回复）
        # 也注入知识题画像——她答历史/地理/生物/语文/日语题时带自己的观点/联想/感受，
        # 不当答复机器。与 _dynamic_context 同一 knowledge_voice 模块；
        # 画像缺失/不可达 → 空列表，正常答（fail-open）。
        try:
            try:
                from . import knowledge_voice as _kv
            except Exception:
                import knowledge_voice as _kv  # type: ignore
            _larts_lines = await _kv.context_lines(text or "")
        except Exception as _larts_exc:
            logger.debug("[amo] 文科知识画像注入失败（正常答）: %s" % _larts_exc)
            _larts_lines = []
        for _larts_line in _larts_lines:
            system_parts.append(_larts_line)
        # 2026-12-07（人格层）：这条组装链（延迟补话）也注入人格层——按语境激活
        # 维度＋每轮一条随机性，跟 _dynamic_context 同源（persona_core.personhood_hint，
        # 信号取法见 context._personhood_lines）。任何失败 → 空列表，正常回。
        try:
            _ph_lines = self._personhood_lines(event, snap, relation, bool(group))
        except Exception as _ph_exc:
            logger.debug("[amo] 人格层注入失败（正常回）: %s" % _ph_exc)
            _ph_lines = []
        for _ph_line in _ph_lines:
            system_parts.append(_ph_line)
        # 2026-12-07（life-narrative）：这条组装链（延迟补话）也注入生命叙事线——
        # 被问「你以前/为什么/追求/失去/希望成为谁」时给叙事线（来处→养成→转折→
        # 追求→失去→期望），跟 _dynamic_context 同源（life_narrative，fail-open）。
        try:
            try:
                from . import life_narrative as _ln
            except Exception:
                import life_narrative as _ln  # type: ignore
            _narrative_block = await _ln.narrative_context_block(
                text or "",
                state_hint={"relation": str(relation or ""),
                            "is_group": bool(group)},
            )
        except Exception as _ln_exc:
            logger.debug("[amo] 生命叙事注入失败（正常回）: %s" % _ln_exc)
            _narrative_block = ""
        if _narrative_block:
            system_parts.append(_narrative_block)
        if group:
            roster_text = self._group_roster_text(
                umo, uid, 6 if self.cfg_str("context_style", "lean").strip().lower() == "lean" else 8
            )
            if roster_text:
                system_parts.append(
                    "【群里的人】（按 UID 认人，同名不同号不是一个人）\n" + roster_text
                )
            system_parts.append("【怎么回】" + self._group_reply_guide(relation, name))
        if consult:
            system_parts.append("【回答方式】咨询/步骤类问题：先给结论，只挑最要紧的一两步，2-3 句口语带过；不逐条编号、不说明书腔、不客服腔。")
        if relation == "相恋":
            # 2026-11-23：按怒气分档授权，见 hostility.lover_anger_hint()。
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
                system_parts.append(_mood_line)
            # 2026-12-07（slang-memes 补完）：亲密语境笑骂——恋人开黄腔/撩她时给
            # 「笑骂调侃而非正式威胁」的授权，跟 main.on_llm_request 同一份
            # hostility.intimate_tease_hint（一处规则一处写）。没命中返回空串。
            try:
                try:
                    from .hostility import intimate_tease_hint as _tease_hint
                except Exception:
                    from hostility import intimate_tease_hint as _tease_hint  # type: ignore
                _tease_line = _tease_hint(text or "").strip()
            except Exception as _tease_exc:
                logger.debug("[amo] 亲密笑骂注入失败: %s" % _tease_exc)
                _tease_line = ""
            if _tease_line:
                system_parts.append(_tease_line)
        if getattr(event, "amo_impersonation", False):
            system_parts.append("【冒充警告】当前 UID 不是你的恋人，却在冒充/使用恋人称呼；直接拆穿/怼回去，不要用恋人语气。")
        if self._recent_bot_initiated(umo):
            system_parts.append("【你主动发起】你刚主动给ta发过消息，ta现在回复你；不要说自己被吵醒/被打扰，正常接话。")
        if re.search(r"(记住|以后喊|以后叫|喊他|喊她|叫他|叫她|称呼他|称呼她)", text or ""):
            system_parts.append(
                "【识人回应】这是让你记称呼，自然答应一句就好，例如“好，我记住了，这是你朋友吗”。"
            )
        if relation == "相恋":
            system_parts.append("你可以亲昵、撒娇、用昵称。")
        if bool(re.search(r"(?<![a-z])ai(?![a-z])", (text or "").lower())) or any(word in (text or "").lower() for word in ("机器人", "人机", "人工智能", "不是真人", "程序")):
            system_parts.append(
                "【身份质疑】先判断对方是不是在说你/叫你/试探你；是的话直接回怼，不要承认；"
                "如果只是在聊其他机器人或普通话题，就正常聊，不要抢着认领。"
            )
        if self._disturb_active(umo):
            relation_now = profile.get("relation", "普通")
            if relation_now in ("相恋", "熟识"):
                system_parts.append(
                    "【被打扰】你刚被吵醒/上班被打扰，对亲近的人会抱怨、撒娇，说“困死了/别闹”，不是真翻脸。"
                )
            else:
                system_parts.append(
                    "【被打扰】你刚被吵醒/上班被打扰，对不熟的人直接怼，比如“神经吧？都不睡觉/上班吗？”，语气冲但不要人身攻击。"
                )
        if self._depressed_active(uid):
            system_parts.append(
                "【低落】你最近主动找对方多次都没得到回应，很抑郁、委屈，需要哄；"
                "回复冷淡低落，可以说“你是不是不想理我”。"
            )
        relation_network = self._relation_network_text(uid)
        if relation_network:
            system_parts.append("【关系网】\n" + relation_network)
        # 2026-12-06（Agent8 清理）：系统侧记忆块死代码删除——唯一调用方
        # （presence._schedule_delayed_reply）恒传空 memory_text，这段永不生效。
        # 记忆统一由 _dynamic_context 的【关于对方的记忆】+ ContextBudget memory 层注入。
        # memory_text/memories 形参保留，调用方位置传参不破。
        if note:
            # 延迟补话的说明放在系统侧，不能混进“对方刚刚说”里
            system_parts.append("【这次的情况】" + note)
        # 预算：系统提示与动态上下文共用同一个 ContextBudget（超出逐层裁）
        budget = None
        try:
            budget = self._budget_for(umo)
        except Exception:
            try:
                budget = ContextBudget() if ContextBudget is not None else None
            except Exception:
                budget = None
        if budget is not None:
            try:
                system_parts, audit = budget.fit(system_parts)
                transcript = budget.trim_text(transcript, "dialogue")
                logger.info("[amo] %s" % audit)
            except Exception as exc:
                logger.debug("[amo] 系统提示预算失败，按原文发送: %s" % exc)
        system = "\n\n".join(system_parts)
        # 每轮注入账本：分区块 + 重复规则统计（重复规则应恒为 0）
        try:
            try:
                from .turn_ledger import TurnLedger
            except ImportError:
                from turn_ledger import TurnLedger  # type: ignore
            ledger = TurnLedger(self._ledger_path())
            ledger.add_layers(system_parts)
            ledger.log(logger, umo=umo, extra=ledger.duplicate_extra(system_parts))
        except Exception as exc:
            logger.debug("[amo] 注入账本失败: %s" % exc)
        if group:
            prompt = (
                "以下是群聊最近的对话：\n" + transcript + "\n\n"
                + name + "刚刚说：" + text + "\n"
                "群里正在聊天，你决定插一句，1-2 句。"
            )
        else:
            prompt = (
                "以下是你们最近的私聊：\n" + transcript + "\n\n"
                + name + "刚刚说：" + text + "\n"
                "以你自己的身份自然回应。"
            )
        try:
            getattr(self, "_turn_budgets", {}).pop(umo, None)
        except Exception:
            pass
        reply = await self.llm.chat(
            umo, system, prompt, limit=self.cfg_int("max_reply_chars", 220)
        )
        if reply:
            reply = self._trim_reply(reply)
            _act = snap.get("activity") or {}
            reply = self._guard_self_location(reply, _act.get("place"))
            try:
                reply = self._guard_driver_fact(reply, _act)
            except Exception:
                pass
            # 2026-12-06（用户反馈）：【别报日程】出口兜底——他没问行踪，开篇的
            # 纯行踪播报（「我在车上头，刚上车，快到家了」＋答案正文）剥掉只留正文。
            # 词表/剥法在 core_rules 一份；剥完没正文就不剥，宁多留不剥碎。
            if not asked_activity:
                try:
                    reply = _strip_where(reply)
                except Exception as _wr_exc:
                    logger.debug("[amo] 行踪播报剥离失败，用原文: %s" % _wr_exc)
            # 2026-12-06：出口病句闸门——主谓宾/语序错乱就重写一次，二次仍乱降级。
            if _guard_reply is not None:
                try:
                    reply, _g_info = await _guard_reply(
                        reply, text or "",
                        rewrite=lambda t, r, i: self.llm.rewrite_grammar(umo, t, r, i),
                        group=bool(group),
                    )
                except Exception as _gg_exc:
                    logger.debug("[amo] 病句闸门失败，用原文: %s" % _gg_exc)
            # 2026-12-07（用户口径）：拍照元话兜底——发照片就发照片，模型若仍带
            # 「给你拍的」这类元话，确定性剥掉（photo_meta.strip_photo_meta，fail-open）。
            try:
                from .amo_core.photo_meta import strip_photo_meta as _spm
            except Exception:
                try:
                    from amo_core.photo_meta import strip_photo_meta as _spm  # type: ignore
                except Exception:
                    _spm = None
            if _spm is not None:
                try:
                    _pm_reply, _pm_hits = _spm(reply)
                    if _pm_hits and _pm_reply.strip():
                        reply = _pm_reply
                        logger.debug("[amo] 剥拍照元话（%s）" % "、".join(_pm_hits[:2]))
                except Exception as _pm_exc:
                    logger.debug("[amo] 拍照元话剥离失败，用原文: %s" % _pm_exc)
        return reply

    async def _incoming_self_lines(self, req) -> str:
        """他发来的图片：先认人，再把事实给她。返回要注入的一段（可能为空）。"""
        star = self._self_face_plugin()
        if star is None:
            return ""
        urls = list(getattr(req, "image_urls", None) or [])
        if not urls:
            return ""
        hits = []
        for source in urls[:4]:
            try:
                row = await asyncio.to_thread(star.self_face_match, source)
            except Exception as exc:
                logger.debug("[amo] 自我形象比对异常: %s" % exc)
                row = {}
            if isinstance(row, dict) and row:
                hits.append(row)
        lines = []
        getter = getattr(star, "self_face_identity", None)
        if callable(getter):
            try:
                lines.append(str(getter() or ""))
            except Exception:
                pass
        if hits:
            build = getattr(star, "self_face_remember", None)
            for row in hits:
                text = ""
                if callable(build):
                    try:
                        text = str(build(row) or "")
                    except Exception:
                        text = ""
                if text:
                    lines.append(text)
                logger.debug("[amo] 认出他发来的照片是自己的：%s %s"
                            % (row.get("date"), row.get("outfit") or ""))
                if not self.cfg_bool("self_face_memory", True):
                    continue
                try:
                    uid = self._primary_uid()
                    if uid:
                        # 事件记忆（会淡）：长相本身靠永久事实和档案，不靠这条
                        await self._write_memory_checked(
                            uid,
                            "【他发回来了】他把 %s 拍的那张%s发回来给我看，我一眼认出那是我自己。"
                            % (row.get("date") or "以前", row.get("label") or "照片"),
                            kind="event", tier=0)
                except Exception as exc:
                    logger.debug("[amo] 认人记忆写入失败: %s" % exc)
        else:
            lines.append(
                "【认人】他这轮发了图片。先看清画面里的人是不是你自己（长相见上一条事实）："
                "是你，就当成「他把我拍的照片发回来」自然反应（认自己不用犹豫，"
                "也别说「快认不出来了 / 差点没认出来」）；不是你，再按别人来聊。"
                "不要问「这是谁」。「前置摄像头/镜像」这类细节别较真。"
            )
            recent = getattr(star, "self_face_recent", None)
            if callable(recent):
                try:
                    rows = recent(4) or []
                except Exception:
                    rows = []
                if rows:
                    bits = []
                    for row in rows:
                        if not isinstance(row, dict):
                            continue
                        one = str(row.get("date") or "")
                        if row.get("age"):
                            one += "（" + str(row.get("age")) + "）"
                        if row.get("outfit"):
                            one += " 穿" + str(row.get("outfit"))
                        if row.get("place"):
                            one += "（" + str(row.get("place")) + "）"
                        if one:
                            bits.append(one)
                    if bits:
                        lines.append("【你最近拍过的】" + "；".join(bits)
                                     + "。这些都不旧；画面和其中某一张对得上，那就是你自己那张。")
        lines = [line.strip() for line in lines if line and line.strip()]
        return ("\n" + "\n".join(lines)) if lines else ""


__all__ = [
    "STYLE_HINTS",
    "ReplyMixin",
    "attach_quote_to_segment",
    "attach_quote_to_chain",
]
