# -*- coding: utf-8 -*-
"""Amo 终端 · llm_service

从 main.py 平移而来（阶段 1 拆分），函数体与原文逐行一致，不要在这里改行为。
"""
from __future__ import annotations

import asyncio
import difflib
import hashlib
import inspect
import io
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

from .deps import *  # noqa: F401,F403  用到：_pg_analyze_rows, _pg_compose_task, _pg_near_duplicate, logger
from .text import *  # noqa: F401,F403  用到：clean_reply, json_extract, json_extract_list, truncate
from .timeutil import *  # noqa: F401,F403  用到：now_ts, today_str
from .util import *  # noqa: F401,F403  用到：other_platform_bot_lines, to_int

#: 插件名：人格档案缓存落在 plugin_data/<这个名字>/ 下（和 amo_forever.db 同级）
PLUGIN_NAME = "DeepSeek_Harness_Amo_Terminal"
__all__ = [
    "LLMService",
]

# 辅助任务（机械活）**不写死任何 provider id**：一律看配置 `aux_provider_<kind>`。
#
# 2026-11-28（用户口径）：写死的那几条全删了。原因很实在——11-27 一天里三个 provider
# 被删、11-28 主模型也换了，写死的 id 只带来两个后果：日志里天天刷 "provider not found"，
# 辅助调用悄悄退化成主模型还不自知。
#
# 现在的规则：
# - 配置 `aux_provider_polish` / `aux_provider_judge` / `aux_provider_extract`
#   可以写逗号分隔的多个 id，按顺序取第一个可用的；
# - **留空就走主模型**（写作类本来就该走主模型：一天一两次，省不出钱还会写平）；
# - 换模型、删供应商都不用改代码。
AUX_KINDS = ("polish", "judge", "extract")

#: 世界观 JSON 的字段规格（规范 5.6：不合格就丢，不写进记忆）
WORLDVIEW_JSON_SPEC = {"city": "str?", "hobbies": "list?",
                       "daily_life": "str?", "world_rules": "str?",
                       "summary": "str?"}

#: 只把「同一件事的不同叫法」归到上面三类，别把写作类也塞进来
AUX_ALIASES = {
    "rewrite": "polish", "humanize": "polish", "voice": "polish",
    "fact": "extract", "facts": "extract",
}

def _ago_cn(seconds):
    """多久以前（给主动决策看：他那句到底是「刚说」还是「两小时前」）。"""
    try:
        value = float(seconds or 0)
    except Exception:
        value = 0.0
    if value < 90:
        return "刚刚"
    if value < 3600:
        return "%d 分钟前" % int(value // 60)
    if value < 86400:
        return "%d 小时前" % int(value // 3600)
    return "%d 天前" % int(value // 86400)


class LLMService:
    def __init__(self, plugin):
        self.p = plugin
        self.context = plugin.context
        self._persona_cache = {}
        #: 人格档案（原始模板的字段索引）：300 秒内复用，解析结果同时落盘一份
        self._archive_cache = {}

    # ------------------------------------------------------------ 人格档案
    def _archive_path(self):
        """档案缓存落在插件数据目录：`plugin_data/<插件名>/persona_archive.json`。"""
        try:
            from astrbot.core.utils.astrbot_path import get_astrbot_data_path
            base = get_astrbot_data_path()
        except Exception:
            base = ""
        if base:
            return os.path.join(base, "plugin_data", PLUGIN_NAME, "persona_archive.json")
        try:  # 拿不到框架路径时按插件目录上跳两级算（和 config_guard 同一套算法）
            try:
                from ..config_guard import fallback_data_dir
            except ImportError:
                from config_guard import fallback_data_dir  # type: ignore
            return os.path.join(
                fallback_data_dir(getattr(self.p, "plugin_dir", ""), PLUGIN_NAME),
                "persona_archive.json")
        except Exception:
            return ""

    async def persona_template(self, umo=""):
        """权威模板原文：配置的模板文件 > AstrBot 人格 > 空。返回 (原文, 来源)。"""
        path = str(self.p.cfg_str("persona_template_path", "") or "").strip()
        if path:
            try:
                with io.open(path, encoding="utf-8") as handle:
                    text = handle.read()
                if text.strip():
                    return text, "user_template_file"
            except Exception as exc:
                logger.warning("[amo] 人格模板文件读不了（%s）：%s" % (path, exc))
        manager = getattr(self.context, "persona_manager", None)
        if manager is not None:
            try:
                persona = await manager.get_default_persona_v3(umo or None)
                text = (persona.get("prompt") or "") if isinstance(persona, dict) \
                    else (getattr(persona, "prompt", "") or "")
                if str(text).strip():
                    return str(text), "user_template"
            except Exception as exc:
                logger.debug("[amo] 读取 AstrBot 人格失败: %s" % exc)
        return "", ""

    async def persona_archive(self, umo=""):
        """把权威模板解析成字段档案（不是改写过的散文）。拿不到就退上次缓存，再不行返回 None。"""
        key = umo or "default"
        cached = self._archive_cache.get(key)
        if cached and now_ts() - cached[0] < 300:
            return cached[1]
        try:
            from .persona_archive import parse, load_cache
        except ImportError:
            from persona_archive import parse, load_cache  # type: ignore

        text, source = await self.persona_template(umo)
        if text:
            archive = parse(text, source=source)
            if archive.names():
                path = self._archive_path()
                if path:
                    archive.save_cache(path)
                if archive.errors:
                    logger.warning("[amo] 人格档案里的空字段：%s" % ",".join(archive.errors))
                self._archive_cache[key] = (now_ts(), archive)
                return archive
        path = self._archive_path()
        archive = load_cache(path) if path else None
        if archive is not None:
            logger.warning("[amo] 人格模板读不到，用上次的解析缓存（%d 个字段）" % len(archive.names()))
            self._archive_cache[key] = (now_ts(), archive)
            return archive
        logger.warning("[amo] 人格档案不可用：没有模板也没有缓存，只能用最小身份")
        return None

    async def persona_answer(self, umo, text, budget=700):
        """按需检索：这句话问到的档案字段原文；没问到就返回空（不注入、不占 token）。"""
        try:
            archive = await self.persona_archive(umo)
        except Exception:
            return ""
        if archive is None:
            return ""
        try:
            answer = archive.answer(text, budget=budget)
        except Exception:
            return ""
        if answer:
            # 可观测性（规范第十一节）：哪几个字段被注入、占了多少字，一眼能查
            try:
                names = [name for name, _word in archive.match(text)]
            except Exception:
                names = []
            logger.info("[amo] 档案注入 %d 字：%s" % (len(answer), "/".join(names) or "?"))
        return answer

    async def persona(self, umo=""):
        """每轮常驻的短核心（约 200 字）+ 可选 persona_extra。

        2026-11-28 规范：完整档案不再每轮注入（原来每轮白烧 3k 字 prefill）。
        详细字段走 `persona_answer()` 按需检索；档案拿不到时才退回完整核心。
        """
        key = umo or "default"
        cached = self._persona_cache.get(key)
        if cached and now_ts() - cached[0] < 300:
            return cached[1]

        extra = ""
        try:
            extra = str(self.p.cfg_str("persona_extra", "") or "").strip()
        except Exception:
            pass

        archive = None
        try:
            archive = await self.persona_archive(umo)
        except Exception as exc:
            logger.debug("[amo] 取人格档案失败: %s" % exc)

        if archive is not None:
            prompt = archive.resident_core()
            if extra:
                prompt += "\n" + extra[:400]
        else:
            # 模板和缓存都没有：用完整核心保底，绝不退回「普通女孩」这类通用模板
            try:
                try:
                    from .persona_core import build_persona
                except ImportError:
                    from persona_core import build_persona  # type: ignore
                prompt = build_persona(
                    extra,
                    getattr(self.p, "bot_name", ""),
                    getattr(self.p, "bot_aliases", []),
                )
            except Exception:
                _me = str(getattr(self.p, "bot_name", "") or "").strip() or "她"
                prompt = (
                    "你叫%s。你是智慧幻方科技集团总裁，墨辞烟是你的丈夫，" % _me
                    + "你有自己的生活、事业、情绪和判断。以第一人称自然交流，"
                    "不要把自己理解为AI助手或正在扮演角色；不知道的不编。"
                )
        self._persona_cache[key] = (now_ts(), prompt)
        return prompt

    async def provider(self, umo=""):
        try:
            if hasattr(self.context, "get_using_provider_async"):
                return await self.context.get_using_provider_async(umo or None)
            return self.context.get_using_provider(umo or None)
        except Exception as exc:
            logger.warning("[amo] 获取对话模型失败: %s" % exc)
            return None

    async def _provider_by_id(self, provider_id):
        getter = getattr(self.context, "get_provider_by_id", None)
        if not callable(getter):
            return None
        try:
            result = getter(str(provider_id))
            if hasattr(result, "__await__"):
                result = await result
            return result
        except Exception as exc:
            logger.debug("[amo] 取模型 %s 失败: %s" % (provider_id, exc))
            return None

    def _aux_ids(self, kind):
        """某个用途在配置里指定了哪些候选模型；没配返回空元组（= 用主模型）。"""
        try:
            conf = str(self.p.cfg_str("aux_provider_" + str(kind), "") or "").strip()
        except Exception:
            return ()
        return tuple(x.strip() for x in conf.replace("，", ",").split(",") if x.strip())

    def _router_obj(self):
        """辅助模型路由（健康缓存 + 选择理由）；拿不到就退化成「只用配置」。"""
        router = getattr(self, "_router", None)
        if router is None:
            try:
                from .provider_router import ProviderRouter
            except ImportError:
                from provider_router import ProviderRouter  # type: ignore
            router = ProviderRouter()
            self._router = router
        return router

    async def _aux_provider(self, kind):
        """按用途挑小模型：配置候选 → 近期失败的跳过 → 都没有就走主模型（返回 None）。

        规矩见 amo_core/provider_router.py：不写死任何 id，选择/跳过都留理由。
        """
        try:
            provider, reason = await self._router_obj().pick(self.p, kind, self._provider_by_id)
        except Exception as exc:
            logger.debug("[amo] 辅助模型路由失败（%s）: %s" % (kind, exc))
            return None
        logger.debug("[amo] 辅助模型 %s：%s" % (kind, reason))
        return provider

    async def probe_all(self):
        """启动时探一遍辅助模型配置（缺了就在日志里说，不用等触发）。"""
        results = {}
        for kind in AUX_KINDS:
            ids = self._aux_ids(kind)
            if not ids:
                logger.info("[amo] 辅助模型 %-8s 未配置 → 走主模型" % kind)
                continue
            for pid in ids:
                if pid in results:
                    continue
                results[pid] = (await self._provider_by_id(pid)) is not None
        for pid, ok in sorted(results.items()):
            logger.info("[amo] 模型可用性 %-30s %s" % (pid, "OK" if ok else "缺失"))
        return results

    async def _probe_aux_once(self, kind):
        """第一次用到某个辅助用途时，把候选模型逐个探一遍，日志里能立刻看出缺谁。"""
        if getattr(self, "_aux_probed", None) is None:
            self._aux_probed = set()
        if kind in self._aux_probed:
            return
        self._aux_probed.add(kind)
        ids = self._aux_ids(kind)
        if not ids:
            logger.info("[amo] 辅助模型 %s：未配置，走主模型" % kind)
            return
        for pid in ids:
            provider = await self._provider_by_id(pid)
            logger.info("[amo] 辅助模型 %s（%s）-> %s" % (
                pid, kind, "OK" if provider is not None else "缺失"))

    async def chat_raw(self, umo, system, prompt, contexts=None, kind="other"):
        route = AUX_ALIASES.get(str(kind), str(kind))
        if route in AUX_KINDS:
            try:
                await self._probe_aux_once(route)
            except Exception:
                pass
        # 模型路由本身也可能抛出框架级错误（例如 “All chat models failed”
        # / “client has been closed”）。这类错误绝不能冒泡到聊天链路，更不能被
        # 当成正常回复继续进入记忆、润色或发送阶段。
        try:
            provider = await self._aux_provider(route)
            using_aux = provider is not None
            if provider is None:
                provider = await self.provider(umo)
        except Exception as exc:
            try:
                from .llm_guard import classify_error_detail, log_llm_blocked
            except Exception:
                classify_error_detail = None
                log_llm_blocked = None
            try:
                if log_llm_blocked is not None:
                    log_llm_blocked(exc, provider="router", model="unknown", route=str(kind))
                else:
                    logger.warning("[amo] LLM 路由异常已拦截：%s", exc)
            except Exception:
                pass
            return ""
        if provider is None:
            return ""
        try:
            response = await provider.text_chat(
                # AstrBot 4.29.4：不传就是 0，会被兜成 1 还打 WARN；这里显式给 2
                request_max_retries=2,
                prompt=prompt,
                system_prompt=system,
                contexts=contexts or [],
            )
        except Exception as exc:
            _kind = "unknown"
            try:
                try:
                    from .provider_router import classify_error
                except ImportError:
                    from provider_router import classify_error  # type: ignore
                _kind = classify_error(exc)
            except Exception:
                pass
            # 规范 5.3：错误要分类，不许一律变成空字符串
            logger.error("[amo] LLM 调用失败（%s）: %s" % (_kind, exc))
            if not using_aux:
                return ""
            fallback = await self.provider(umo)
            if fallback is None or fallback is provider:
                return ""
            try:
                response = await fallback.text_chat(
                    request_max_retries=2,
                    prompt=prompt,
                    system_prompt=system,
                    contexts=contexts or [],
                )
                logger.info("[amo] 小模型失败，回退主模型（kind=%s）" % kind)
                provider = fallback
            except Exception as exc2:
                logger.error("[amo] 回退主模型也失败: %s" % exc2)
                return ""
        # 第一层/底层响应守卫：拦截任何异常对象、错误码、错误文本
        try:
            from .llm_guard import is_llm_error_response, log_llm_blocked
        except Exception:
            try:
                from amo_core.llm_guard import is_llm_error_response, log_llm_blocked
            except Exception:
                is_llm_error_response = None
        if is_llm_error_response and is_llm_error_response(response):
            try:
                _p_id = getattr(provider, "id", "") or getattr(provider, "name", "") or "unknown"
                _m_id = getattr(provider, "model", "") or "unknown"
                log_llm_blocked(response, provider=_p_id, model=_m_id, route=str(kind))
            except Exception:
                pass
            return ""

        self.p._record_tokens(kind, provider, response)
        try:
            from .response_content import extract_user_visible_content as _visible
        except Exception:
            from response_content import extract_user_visible_content as _visible  # type: ignore
        text = _visible(response)
        if is_llm_error_response and is_llm_error_response(text):
            return ""
        return text

    async def chat(self, umo, system, prompt, contexts=None, limit=300, kind="other"):
        return clean_reply(await self.chat_raw(umo, system, prompt, contexts, kind=kind), limit)

    async def rewrite_grammar(self, umo, text, reasons, incoming=""):
        """病句重写一次：只改主干和语序，话题不换。失败/不合格返回空串。

        2026-12-06：出口病句闸门（grammar_guard）命中后调用。约束写在
        ``grammar_guard.rewrite_prompt`` 里——「主谓宾通顺、先定主干再扩句」。
        走 ``kind="polish"`` 路由（和八股重写同一条辅助通道），不占主模型。
        """
        try:
            try:
                from .grammar_guard import REWRITE_SYSTEM, rewrite_prompt
            except Exception:
                from grammar_guard import REWRITE_SYSTEM, rewrite_prompt  # type: ignore
        except Exception:
            return ""
        ask = rewrite_prompt(text, reasons or [], incoming)
        try:
            out = await self.chat(umo, REWRITE_SYSTEM, ask, limit=40, kind="polish")
        except Exception as exc:
            logger.debug("[amo] 病句重写调用失败: %s" % exc)
            return ""
        return str(out or "").strip()

    async def decide(self, umo, question, state):
        service = getattr(self.context, "decision", None)
        if service is not None:
            try:
                return bool(await service.yes_no(
                    question=question, state=state, threshold=0.5, default=None
                ))
            except Exception as exc:
                logger.debug("[amo] Decision 判断不可用: %s" % exc)
        answer = await self.chat(
            umo, "你是一个判断器，只输出 yes 或 no。",
            question + "\n只输出 yes 或 no。", limit=8, kind="judge",
        )
        if not answer:
            return None
        answer = answer.strip().lower()
        return answer.startswith("y") or answer.startswith("是") or answer.startswith("对")

    async def gen_worldview(self, umo, persona):
        system = "你是一个世界观设定师。只输出 JSON，不要输出其他文字。"
        # 2026-11-28 规范第七节：世界观生成器**只能生成可变生活补充**。
        # 姓名/年龄/职业/资产/丈夫/家庭背景一律由人格档案提供，模型不许碰。
        prompt = (
            "根据下面的人格设定，补充这个角色**可变的生活背景**（不要写身份）。\n"
            "人格设定：\n" + truncate(persona, 1500) + "\n\n"
            "输出 JSON 对象，只有这些字段：city(所在城市), hobbies(字符串数组), "
            "daily_life(日常作息与生活习惯，一段话), summary(50字内总结), "
            "world_rules(这个世界的基本规则，一段话)。\n"
            "禁止输出或改写：姓名、年龄、生日、职业、工作单位、资产、车房、丈夫、家庭背景、"
            "性格标签——这些已有权威设定，你写的一律作废。"
        )
        raw = await self.chat_raw(umo, system, prompt)
        data = json_extract(raw)
        if not isinstance(data, dict):
            return None
        try:
            try:
                from .json_guard import validate, clean
            except ImportError:
                from json_guard import validate, clean  # type: ignore
            ok, problems = validate(data, WORLDVIEW_JSON_SPEC)
            data = clean(data, WORLDVIEW_JSON_SPEC)
            if not ok:
                logger.warning("[amo] 世界观 JSON 不合格（%s），只留合格字段" % "；".join(problems))
            if not data:
                logger.warning("[amo] 世界观 JSON 全是废字段，丢弃")
                return None
        except Exception as exc:
            logger.debug("[amo] 世界观 JSON 校验失败（按原样用）: %s" % exc)
        hobbies = data.get("hobbies")
        if not isinstance(hobbies, list):
            hobbies = [str(hobbies)] if hobbies else []
        # 身份字段不从这里出（模型给的 name/occupation/personality 一律丢弃），
        # 由 human_state.ensure_worldview() 从人格档案回填。
        return {
            "city": str(
                data.get("city")
                or self.p.cfg_str("weather_city_name", "")
                or self.p.cfg_str("weather_city", "")
            ),
            "hobbies": [str(item)[:20] for item in hobbies[:5]],
            "daily_life": str(data.get("daily_life") or ""),
            "world_rules": str(data.get("world_rules") or ""),
            "summary": str(data.get("summary") or ""),
        }

    async def gen_proactive(self, umo, profile, snap, kind):
        name = profile.get("alias") or profile.get("name") or "你"
        relation = profile.get("relation", "普通")
        system = (
            await self.persona(umo) + "\n\n"
            + self.p.state.prompt_text(snap, with_activity=True) + "\n"
            + self.p.state.tone_text(snap, relation) + "\n"
            "规则：你就是角色本人，只输出要发出去的消息。\n"
            "此刻在做什么以上面「你此刻在…」为准；和之前说的不一样就自然改口（「会开完了」）。\n"
            # 2026-12-07（bagu2 根治）：主动消息的提示词原来没有禁八股规则
            # （聊天回复链路的【回复硬规则】这里漏了），模型在主动消息里
            # 照样吐转折模板/排比/书面腔。与回复链路同一口径。
            "【回复硬规则】单条最多 40 字，一次只说一件事，口语短句。"
            "禁排比、禁「首先/其次/最后」、禁「总之/综上」、禁客套转折腔（不过嘛/话说回来）、"
            "禁书面腔和 AI 腔（值得注意的是/作为…）、禁客套收尾（希望帮到你）。宁短勿长，宁白勿文。"
        )
        try:
            rows = self.p._recent(umo, 12)
        except Exception:
            rows = []
        analysis = _pg_analyze_rows(rows, now=now_ts()) if _pg_analyze_rows else {
            "context_text": "",
            "unanswered_text": "",
            "unanswered_seconds": 0.0,
            "unanswered_at": 0.0,
            "recent_bot_texts": [],
        }
        # 她刚在另一个平台（QQ / 飞书）说过的话也带上：只看本会话的话，
        # 另一边早就改口了，这边还在接上一场开会。
        other_bot = []
        uid = str(profile.get("uid") or "")
        if uid:
            try:
                other_bot = other_platform_bot_lines(
                    await self.p._recent_by_uid(uid, 12, ""), umo,
                    platform=str(umo).split(":", 1)[0],
                )
            except Exception as exc:
                logger.debug("[amo] 取跨平台近聊失败: %s" % exc)
                other_bot = []
        if other_bot:
            analysis["recent_bot_texts"] = list(analysis.get("recent_bot_texts") or []) + list(other_bot)
            system = system + (
                "\n【你刚在别的平台说过】\n"
                + "\n".join("· " + str(item)[:120] for item in other_bot)
                + "\n（这些是你在另一个平台刚说的话，不是他说的，别复述、别重复；"
                "和此刻状态对不上就以此刻为准。）"
            )
        window = max(0, self.p.cfg_int("proactive_unanswered_window_minutes", 30)) * 60
        limit = self.p.cfg_int("max_reply_chars", 220)
        # 记忆只来自记忆库（Astr_Amo_data）；主动消息也带上，免得她说得像个陌生人
        # 主动消息只带当前状态 + 近期事件，不把整段记忆再塞一遍
        try:
            uid = str(profile.get("uid") or "")
            _state_text = self.p._state_render(uid, "最近")
            if _state_text:
                system = system + "\n" + _state_text
        except Exception:
            pass
        # 2026-12-02：他的近况（群里说过的话也算）必须进主动消息，
        # 否则刚在群里说「吃了」、这边还在问「要不要吃饭」。
        try:
            try:
                from .he_context import render as _hc_render
            except Exception:
                from amo_core.he_context import render as _hc_render  # type: ignore
            _hc_text = _hc_render(self.p.db, uid)
            if _hc_text:
                system = system + "\n" + _hc_text
        except Exception as _hc_exc:
            logger.debug("[amo] 主动消息注入近况失败: %s" % _hc_exc)
        try:
            his_lines = self.p._his_state_lines(umo)
        except Exception:
            his_lines = []
        if his_lines:
            system = system + "\n" + "\n".join(his_lines)
        try:
            presence = self.p._his_presence_line(str(profile.get("uid") or ""), umo)
        except Exception:
            presence = ""
        if presence:
            system = system + "\n" + presence
        try:
            relation_network = self.p._relation_network_text(str(profile.get("uid") or ""))
        except Exception:
            relation_network = ""
        if relation_network:
            system = system + "\n【关系网】\n" + relation_network
        try:
            trip = self.p.db.kv_get("wander_trip", {}) or {}
            if (
                isinstance(trip, dict) and trip.get("city") and not trip.get("announced")
                and str(trip.get("day") or "") <= today_str() <= str(trip.get("return_day") or "")
            ):
                spots = trip.get("spots") or []
                spot = str(spots[0]) if spots else ""
                system = system + (
                    "\n【旅游中】你现在一个人在 " + str(trip["city"]) + " 旅游"
                    + ("，今天去了" + spot if spot else "")
                    + "。主动跟他分享今天看到的、吃到的、天气；别报集团/上班，也别编景点。"
                )
        except Exception:
            pass

        def build_task(duplicate_hint=""):
            if not _pg_compose_task:
                return "你突然想起" + name + "，想主动发一条消息。"
            event_text = ""
            if kind == "share":
                try:
                    event_text = self.p.state.interesting_event()
                except Exception:
                    event_text = ""
            try:
                avoid_work = bool(self.p._his_state_flags(umo).get("away"))
            except Exception:
                avoid_work = False
            return _pg_compose_task(
                kind=kind,
                name=name,
                unanswered_text=analysis["unanswered_text"],
                unanswered_seconds=analysis["unanswered_seconds"],
                window_seconds=window,
                recent_bot_texts=analysis["recent_bot_texts"],
                interesting_event=event_text,
                duplicate_hint=duplicate_hint,
                avoid_work_questions=avoid_work,
            )

        def build_prompt(task):
            prompt = "这是私聊。请以角色身份主动发一条消息，" + task + " 1 到 2 句，口语化。"
            if analysis["context_text"]:
                prompt = "最近私聊记录：\n" + analysis["context_text"] + "\n\n" + prompt
            # 2026-12-01：这一段是旧版残留，memory_text 从来没定义过——
            # 每次主动消息都在这里 NameError，整条被「后台任务异常」吞掉。
            # 上面的注释也写明了：主动消息只带当前状态 + 近期事件，不塞整段记忆。
            return prompt

        text = await self.chat(umo, system, build_prompt(build_task()), limit=limit)
        if not _pg_near_duplicate or not self.p.cfg_bool("proactive_dedupe_enabled", True):
            return text
        threshold = self.p.cfg_float("proactive_dedupe_threshold", 0.62)
        hit = _pg_near_duplicate(text, analysis["recent_bot_texts"], threshold)
        if not hit:
            return text
        retry = await self.chat(
            umo, system, build_prompt(build_task(duplicate_hint=hit[0])), limit=limit,
        )
        if retry and not _pg_near_duplicate(retry, analysis["recent_bot_texts"], threshold):
            return retry
        logger.debug("[amo] 主动消息和最近的发言重复，跳过本次：%s" % str(text or retry or "")[:60])
        return ""

    async def decide_proactive(self, umo, profile, snap):
        """她自己决定：现在要不要找他、说点什么。

        2026-12-02 用户口径：主动问候不能再是「到点必发 / 按日程硬发」，
        也不一定问吃饭。返回 {"send", "kind", "text", "why"}；
        任何异常都返回 send=False —— 宁可不发，也不发模板凑数。
        """
        name = str(profile.get("alias") or profile.get("name") or "他")
        uid = str(profile.get("uid") or "")
        now = _now()
        weekday = "一二三四五六日"[now.weekday()]
        activity = str((snap.get("activity") or {}).get("activity") or "待着")
        place = str((snap.get("activity") or {}).get("place") or "")
        try:
            his_lines = self.p._his_state_lines(umo) or []
        except Exception:
            his_lines = []
        try:
            presence = self.p._his_presence_line(uid, umo) or ""
        except Exception:
            presence = ""
        # 近聊必须走记忆库：插件本地 messages 表早就停在 11-09，
        # 只看它的话，主动决策会以为「最近没说过话」。
        try:
            rows = await self.p._recent_by_uid(uid, 10, umo=umo)
        except Exception:
            rows = []
        convo = []
        last_who = ""
        for row in rows or []:
            text = str(row.get("content") or "").strip()
            if not text:
                continue
            who = "我" if str(row.get("role") or "") == "bot" else name
            # 2026-12-03：每句都带「多久以前」。不带时间，模型会把一小时前的
            # 「你那边下班了？」当成「他刚回了我」，然后自问自答怼一句「你才傻瓜」。
            _age = max(0.0, now_ts() - to_float(row.get("created_at"), 0))
            convo.append("%s（%s）：%s" % (who, _ago_cn(_age), text[:80]))
            last_who = who
        try:
            try:
                from .he_context import render as _hc_render
            except Exception:
                from amo_core.he_context import render as _hc_render  # type: ignore
            hc_text = _hc_render(self.p.db, uid)
        except Exception:
            hc_text = ""
        last = {}
        try:
            try:
                from . import state_wiring as _sw_pending
            except ImportError:
                from amo_core import state_wiring as _sw_pending  # type: ignore
            last = _sw_pending.social_pending(self.p, uid)
        except Exception:
            last = {}
        last_line = ""
        if isinstance(last, dict) and last.get("text"):
            gap = max(0, int((now_ts() - to_float(last.get("sent_at"), 0)) // 60))
            last_line = "上一条是 %d 分钟前：「%s」；他%s。" % (
                gap, str(last.get("text"))[:60],
                "回过了" if to_float(profile.get("last_seen"), 0) > to_float(last.get("sent_at"), 0) else "还没回",
            )
        # 2026-12-06（Agent8：主动消息距离门·生成侧）：异地时提示模型别生成
        # 「你来一趟/来我这」类当面邀请；出口侧 _send_to_umo 还有 far_away_fix 兜底。
        try:
            _proactive_far = bool(self.p._far_away_now())
        except Exception:
            _proactive_far = False
        far_hint = (
            "你俩异地：别发「你来一趟/来我这」这类当面邀请；要说当面做的事，"
            "就说「等我回去/视频里/你那边」。\n"
        ) if _proactive_far else ""
        system = (
            await self.persona(umo) + "\n\n"
            + self.p.state.prompt_text(snap, with_activity=True) + "\n"
            + self.p.state.tone_text(snap, str(profile.get("relation") or "普通")) + "\n"
            + far_hint
            + "现在不是回复他，是你自己拿主意：要不要主动找他说话。\n"
            "你是个活人，有自己的事和情绪：忙、累、没话找话、怕打扰他，都可以是「不找」的理由。\n"
            "硬规则：\n"
            "1. 只输出 JSON，不要解释、不要 Markdown。\n"
            "2. send=false 很正常，不欠他一条消息；不用为了「每日问候」硬发。\n"
            "3. 要发就 1~2 句，像突然想起他那样；别用「今天过得怎么样」这种模板。\n"
            "4. 别问他刚说过已经做过的事（吃了没/醒了没/在干嘛），【他刚说过的话】优先于你的猜测。\n"
            "5. 他上一句你还没回，先回他，别另起新话题。\n"
            "6. 【最近你们说过的】每句后面都标了多久以前：几分钟前才叫「刚」，\n"
            "   一小时前不是。最后一条是「我」说的＝他还没回你，别写成「他刚回了我」，\n"
            "   也别自问自答（没人接的话就换个话题，或者干脆不发）。\n"
            "7. 动词跟你此刻的情况一致（在看综艺就说「看」别说「拍」，在拍照才说「拍」），\n"
            "   别写自相矛盾的话；口语省多余的「我」（「干脆…」就行）；不通顺的句子改通顺再发。\n"
        )
        prompt = (
            "现在是 %s 星期%s。你此刻在：%s%s。\n" % (
                now.strftime("%Y-%m-%d %H:%M"), weekday, activity,
                ("（%s）" % place) if place else "")
            + ("\n".join(his_lines) + "\n" if his_lines else "")
            + (presence + "\n" if presence else "")
            + (hc_text + "\n" if hc_text else "")
            + (("最近你们说过的：\n" + "\n".join(convo) + "\n") if convo else "你们最近还没说过话。\n")
            + (("（上面最后一条是%s说的。）\n" % last_who) if convo else "")
            + (last_line + "\n" if last_line else "")
            + "自己判断：现在要不要找他？要就写你要发的那 1~2 句；不要就 false。\n"
            '只输出 JSON：{"send": true/false, "kind": "greet|share|care|miss|ask|tease|comfort", '
            '"text": "要发的话", "why": "一句话理由"}'
        )
        try:
            raw = await self.chat_raw(umo, system, prompt, kind="judge")
        except Exception as exc:
            logger.debug("[amo] 主动决策调用失败: %s" % exc)
            return {"send": False, "why": "调用失败"}
        data = json_extract(raw)
        if not isinstance(data, dict):
            logger.debug("[amo] 主动决策没给出 JSON，按不找处理：%s" % str(raw)[:80])
            return {"send": False, "why": "没有 JSON"}
        text = str(data.get("text") or "").strip()
        send = bool(data.get("send")) and len(text) >= 1
        if str(data.get("send")).lower() in ("false", "0", "no"):
            send = False
        out = {
            "send": send,
            "kind": str(data.get("kind") or "greet")[:16],
            "text": text[:220],
            "why": str(data.get("why") or "")[:80],
        }
        logger.info("[amo] 主动决策：%s | %s | %s" % (
            "找" if out["send"] else "不找", out["why"], out["text"][:40]))
        return out

    async def extract_state_changes(self, umo, current_state, lines, today=""):
        """从最近聊天里抽「当前状态变化」；不是长期事实，也不是记忆追加。

        只输出明确的状态变更；模型拿不准就返回空，调用方保留旧状态。
        走 kind="extract"：配置了 aux_provider_extract 就用便宜模型。
        """
        try:
            from .memory_state import STATE_EXTRACT_SYSTEM as system, build_state_prompt
        except ImportError:
            from memory_state import STATE_EXTRACT_SYSTEM as system, build_state_prompt  # type: ignore
        prompt = build_state_prompt(current_state, lines, today=today)
        raw = await self.chat_raw(umo, system, prompt, kind="extract")
        data = json_extract(raw)
        if isinstance(data, dict):
            if data.get("no_change"):
                return []
            updates = data.get("updates")
            if isinstance(updates, list):
                return [item for item in updates if isinstance(item, dict)][:20]
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)][:20]
        return []

    async def extract_facts(self, umo, name, lines):
        system = "你是记忆提取器。只输出 JSON 数组。"
        prompt = (
            "从下面的聊天里提取关于用户“" + name + "”的长期事实。\n"
            "每行带说话人：[他] 是用户说的，[我] 是角色自己说的。只从 [他] 的行提取。\n"
            "值得长期记的：名字、生日、喜好、厌恶、居住地、工作或学校、宠物、年龄、计划、经历。\n"
            "位置写「他现在在X」；他说了搬/住/定居才写「他住在X」。\n"
            "content 用「他」开头（写「他脸疼」，不写「我脸疼」），不省主语。\n"
            "输出 JSON 数组，每项 content / kind(name,birthday,preference,place,work,pet,age,event) / "
            "tier(0 普通,1 重要,2 珍贵)；没有就输出 []。\n\n"
            "聊天记录：\n" + "\n".join(lines[-20:])
        )
        raw = await self.chat_raw(umo, system, prompt)
        data = json_extract_list(raw)
        if not isinstance(data, list):
            return []
        result = []
        for item in data:
            if not isinstance(item, dict):
                continue
            content = str(item.get("content", "")).strip()
            if len(content) < 2:
                continue
            # 兜底：模型偶尔仍会写成「我脸疼」/「被扇了耳光」这种没有主语或第一人称的句子，
            # 这种记忆注入后会被当成角色自己的经历（就是"幻视"）。这里统一补成第三人称。
            if content.startswith(("我", "你")):
                content = "他" + content[1:]
            elif not content.startswith(("他", "她", "用户", name or "\u0000")):
                content = "他" + content
            result.append({
                "content": content[:80],
                "kind": str(item.get("kind", "fact"))[:20],
                "tier": to_int(item.get("tier"), 1),
            })
        return result[:8]
