# -*- coding: utf-8 -*-
"""Amo 终端 · 记忆读写（MemoryOpsMixin）

从 main.py 的 HumanCorePlugin 整块搬出来的方法，方法体逐行未改。
由 HumanCorePlugin(..., MemoryOpsMixin, Star) 混入，self.* 照旧可用。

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


# Agent4（§2.5 自主召回升级）：新召回路返回此哨兵 = 新路由不存在（404，旧服务端），
# 调用方降级旧 /v1/context/retrieve；其余失败一律空结果（fail-open，不双重延迟）。
_AGENT4_LEGACY_FALLBACK = object()



class MemoryOpsMixin:

    async def _write_memory_checked(self, uid, content, kind="fact", tier=1, scope="private", group_id="", metadata=None):
        """写一条记忆并返回是否真的成功；失败打 warning，调用方据此决定要不要标记。

        scope/group_id 必须一路传到数据终端：群聊写入 private、群聊却按 group 读，
        就会表现为“群里聊过但她完全不记得”。
        """
        if _mem_prepare is not None:
            try:
                allowed, fixed, why = _mem_prepare(self.db, str(uid), content, _now(), now_ts())
            except Exception:
                allowed, fixed, why = True, content, "guard_error"
            if not allowed:
                logger.debug("[amo] 记忆没写（%s）: %s" % (why, str(content)[:40]))
                return False
            content = fixed
        # mining：撤回过的消息不写记忆（recall_registry 登记簿；fail-open，
        # metadata 里带 message_id/umo 时生效，没带就照常写）。
        try:
            from .recall_registry import get_registry as _recall_get_registry
            _meta = metadata if isinstance(metadata, dict) else {}
            _msg_id = str(_meta.get("message_id") or "")
            if _msg_id and _recall_get_registry().is_recalled(_msg_id, str(_meta.get("umo") or "")):
                logger.debug("[amo] 消息已撤回，跳过记忆写入: %s" % str(content)[:40])
                return False
        except Exception:
            pass
        # 外置 Module-database 是长期记忆主库；本地 MemoryHub 只作低延迟缓存/回退。
        remote_written = await self._data_platform_write_memory(
            uid, content, kind, tier, scope, group_id, metadata=metadata,
        )
        hub = self._memory_hub()
        level = to_int(tier, 1)
        importance = 0.75 if level >= 2 else (0.55 if level == 1 else 0.35)
        if hub is not None and hub.writable():
            try:
                result = await hub.remember(str(uid), content, str(kind or "fact"), importance, scope, group_id)
            except Exception as exc:
                logger.warning("[amo] 本地记忆缓存写入异常: %s" % exc)
                result = {"ok": False}
            if isinstance(result, dict) and result.get("ok"):
                self._memory_committed(uid, content)
                self._knowledge_observe(uid, content, kind, scope, group_id, metadata=metadata)
                return True
            logger.warning(
                "[amo] 本地记忆缓存未写入（%s）: %s" % ((result or {}).get("reason", "?"), str(content)[:40])
            )
        if self._data_mem() is not None:
            try:
                result = await self._data_memory_write(uid, content, kind, tier, scope, group_id)
            except Exception:
                result = False
            if result:
                self._memory_committed(uid, content)
                self._knowledge_observe(uid, content, kind, scope, group_id, metadata=metadata)
                return True
        if remote_written:
            self._memory_committed(uid, content)
            self._knowledge_observe(uid, content, kind, scope, group_id, metadata=metadata)
            return True
        return False

    async def _data_platform_write_memory(
        self, uid, content, kind="fact", tier=1, scope="private", group_id="", metadata=None
    ):
        """把成功筛选的长期记忆写入 PostgreSQL 主库；本地存储不再是唯一副本。"""
        try:
            from .knowledge.data_platform import AmoDataGateway

            gateway = AmoDataGateway.from_env(logger=logger, timeout=1.2)
            if not gateway.enabled:
                return False
            body = str(content or "").strip()
            if not body:
                return False
            meta = dict(metadata) if isinstance(metadata, dict) else {}
            kind_key = str(kind or "fact").strip().lower()
            domain_map = {
                "health": "life_history.health",
                "medical": "life_history.health",
                "education": "life_history.education",
                "school": "life_history.education",
                "relationship": "life_history.relationships",
                "family": "life_history.family",
                "career": "life_history.career",
                "work": "life_history.career",
                "skill": "life_history.skills",
                "interest": "life_history.interests",
                "friendship": "life_history.friendships",
            }
            domain = str(meta.get("domain") or domain_map.get(kind_key) or "life_history.daily_life")
            category_map = {
                "health": ("HEALTH_DEVELOPMENT", "HEALTH"),
                "medical": ("HEALTH_DEVELOPMENT", "HEALTH"),
                "education": ("EDUCATION", "EDUCATION_TRANSITION"),
                "school": ("EDUCATION", "EDUCATION_TRANSITION"),
                "relationship": ("RELATIONSHIPS", "RELATIONSHIP"),
                "family": ("FAMILY_HOME", "FAMILY"),
                "career": ("WORK_INDEPENDENCE", "WORK"),
                "work": ("WORK_INDEPENDENCE", "WORK"),
                "skill": ("INTERESTS_SKILLS", "SKILL"),
                "interest": ("INTERESTS_SKILLS", "INTEREST"),
                "friendship": ("FRIENDS_SOCIAL", "FRIENDSHIP"),
            }
            life_track, event_category = category_map.get(
                kind_key, ("DAILY_LIFE", "DAILY_LIFE")
            )
            meta.setdefault("domain", domain)
            meta.setdefault("memory_type", str(kind or "fact")[:60])
            meta.setdefault("importance", 75 if to_int(tier, 1) >= 2 else (55 if to_int(tier, 1) == 1 else 35))
            meta.setdefault("life_track", life_track)
            meta.setdefault("event_category", event_category)
            meta.setdefault("clarity", "CLEAR")
            meta.setdefault("visibility", "RELATIONSHIP" if str(scope).lower() == "private" else "GROUP")
            entry = {
                "content": body,
                "category": domain,
                "title": str(meta.get("title") or body.splitlines()[0])[:300],
                "summary": str(meta.get("summary") or body[:500])[:2000],
                "status": "active",
                "verification_level": str(meta.get("verification_level") or "UNCONFIRMED"),
                "confidence": meta.get("confidence", 0.65),
                "metadata": meta,
            }
            stable_material = "\\0".join((
                str(uid or ""), str(scope or "private"), str(group_id or ""),
                str(kind or "fact"), body,
            ))
            stable_ref = "terminal:memory:" + hashlib.sha256(
                stable_material.encode("utf-8")
            ).hexdigest()
            scope_entity_id = str(group_id or "") if str(scope).lower() == "group" else str(uid or "")
            result = await asyncio.wait_for(
                gateway.create_memory(
                    entry,
                    scope_type=str(scope or "private"),
                    source_ref=stable_ref,
                    scope_entity_id=scope_entity_id,
                ),
                timeout=1.8,
            )
            return bool(isinstance(result, dict) and (result.get("id") or result.get("ok")))
        except Exception as exc:
            logger.debug("[amo] 外置长期记忆写入失败（保留本地缓存）: %s" % exc)
            return False

    def _knowledge_observe(self, uid, content, kind="fact", scope="private", group_id="",
                           screener="", metadata=None):
        """AKC 旁路学习：把「可能有长期价值的知识」丢进知识库线程，立刻返回。

        - 开关、规则筛（人物事实/太短/问题）、写入全部在 knowledge_bridge 里；
        - 这里只负责「喊一声」，任何异常都吞掉——记忆已经写成功了，知识库不该反过来
          影响聊天。
        """
        try:
            from .knowledge_bridge import observe_memory
            observe_memory(self, {
                "content": content,
                "kind": kind,
                "uid": str(uid),
                "scope": scope,
                "group_id": str(group_id or ""),
                "screener": str(screener or ""),
                "metadata": dict(metadata) if isinstance(metadata, dict) else {},
            })
        except Exception as exc:
            logger.debug("[amo] AKC 观察失败（忽略）: %s" % exc)

    def _knowledge_observe_text(self, uid, text, scope="private", group_id=""):
        """聊天原文里「像知识」的句子也收一份进 AKC。

        2026-12-04（用户：装了一两天什么都没学）：以前知识库只吃
        ``extract_facts`` 的产出——「他上班」「他计划二月回去参加相亲节目」——
        这些按设计全是人物事实，规则筛一律拒，所以两天只写进去 2 条餐饮记录。
        这里补上「原文」入口：只有像知识/技术的句子才进队列，人物事实仍然被筛掉。
        """
        body = str(text or "").strip()
        if not (12 <= len(body) <= 400):
            return
        try:
            try:
                from .knowledge.classifier import is_question, looks_like_knowledge
            except ImportError:
                from knowledge.classifier import is_question, looks_like_knowledge  # type: ignore
            if is_question(body) or not looks_like_knowledge(body):
                return
        except Exception:
            return
        self._knowledge_observe(uid, body, "message", scope, group_id,
                                screener="chat_message")

    async def _data_memory_recall(self, uid, text, limit=6, event=None):
        """从「记忆终端」（Astr_Amo_data）取回这个人的记忆。

        陪伴自己不存记忆：装了就只问它要，没装才退回外挂记忆插件。
        """
        mem = self._data_mem()
        if mem is None or not uid:
            return []
        recall = getattr(mem, "recall", None)
        if not callable(recall):
            return []
        scope = "private"
        group_id = ""
        try:
            if event is not None and not event.is_private_chat():
                scope = "group"
                group_id = str(event.get_group_id() or "")
        except Exception:
            pass
        try:
            rows = await recall(
                self._data_bot_id(), str(uid), str(text or ""),
                max(1, to_int(limit, 6)), scope, group_id,
            )
        except Exception as exc:
            logger.debug("[amo] 记忆终端召回失败: %s" % exc)
            return []
        items = []
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            content = re.sub(r"\s+", " ", str(row.get("content") or "")).strip()
            if len(content) < 2:
                continue
            importance = to_float(row.get("importance"), 0.5)
            items.append({
                "content": content[:500],
                "tier": 2 if importance >= 0.72 else (1 if importance >= 0.42 else 0),
                "kind": str(row.get("kind") or "fact"),
                "source": "amo_data",
                "memory_type": str(row.get("kind") or ""),
                "created_at": row.get("created_at", 0),
                "hits": 0,
                "expires_at": None,
            })
        return items

    @staticmethod
    def _data_platform_domains(query):
        text = str(query or "").lower()
        domains = []
        routes = (
            (("婚礼", "结婚", "婚姻", "恋爱", "伴侣", "丈夫", "妻子", "夫妻", "青梅竹马", "关系"), 
             ("life_history.relationships", "life_history.wedding")),
            (("学校", "小学", "中学", "高中", "大学", "老师", "同学", "同桌", "班主任", "校园", "留学", "御茶水", "专业", "读书", "入学", "毕业", "考试", "课程",
              # 2026-12-06 geo-knowledge：大学生活地点 → life_history.education 召回
              "东京", "日本", "母校", "御茶水女子大学"),
             ("life_history.education",)),
            (("父母", "爸爸", "妈妈", "爷爷", "奶奶", "外公", "外婆", "亲戚", "亲属", "家人", "家庭", "家族", "村子", "老家",
              # 2026-12-06 geo-knowledge：家乡具体地名 → life_history.family 召回
              "家乡", "德江", "铜仁", "复兴", "贾家村"),
             ("life_history.family",)),
            (("日语", "语言", "阅读", "书", "兴趣", "技能", "爱好", "运动", "做饭"),
             ("life_history.skills", "life_history.interests")),
            (("公司", "集团", "创业", "创立", "产品", "软件", "读不舍手", "工作",
              # 2026-12-06 geo4：工作地专名也触发职业记忆（智慧幻方科技集团）
              "智慧幻方", "幻方科技"),
             ("life_history.career", "life_history.product")),
            (("性格", "习惯", "语气", "怎么说话", "人格", "原则"),
             ("persona", "style")),
        )
        for keywords, targets in routes:
            if any(word in text for word in keywords):
                domains.extend(targets)
        return list(dict.fromkeys(domains))[:12]

    async def _data_platform_autonomous_recall(self, gateway, uid, text, scope, group_id, limit):
        """§2.5 自主召回：POST /v1/memory/retrieve（证据包 + abstain）。

        返回：
        - list[dict]：证据条目（abstain/无证据时为空列表——拒答是合法结果，不降级）；
        - _AGENT4_LEGACY_FALLBACK：新路由 404（旧服务端），调用方降级旧接口；
        - 其他失败（超时/5xx/网络）→ 空列表，fail-open 保留本地结果。
        """
        try:
            payload = {
                "query": str(text or "")[:4000],
                "scope_type": "GROUP" if scope == "group" else "PRIVATE",
                "limit": max(1, min(12, to_int(limit, 6))),
            }
            if scope == "group":
                # 群聊以已注册的群实体 UUID 作锚点；解析失败按无证据处理。
                try:
                    payload["owner_entity_id"] = gateway._resolve_group_entity_id(group_id)
                except Exception:
                    return []
            else:
                # PRIVATE 必须锚定唯一 owner；不能把空 owner 交给服务端做全域召回。
                owner_entity_id = str(getattr(gateway, "owner_entity_id", "") or "").strip()
                if not owner_entity_id:
                    logger.warning("[amo] 私有记忆召回跳过：AMO_DATA_OWNER_ENTITY_ID 未配置")
                    return []
                payload["owner_entity_id"] = owner_entity_id
            try:
                async with gateway._client() as client:
                    result = await asyncio.wait_for(
                        client._request("POST", "/v1/memory/retrieve", json=payload),
                        timeout=2.0,
                    )
            except asyncio.TimeoutError:
                logger.debug("[amo] 自主召回超时（放弃本轮远程证据）")
                return []
            except Exception as exc:
                if getattr(exc, "status_code", None) == 404:
                    return _AGENT4_LEGACY_FALLBACK
                logger.debug("[amo] 自主召回失败（保留本地结果）: %s" % exc)
                return []
            if not isinstance(result, dict):
                return []
            evidence = result.get("evidence") or {}
            abstain = evidence.get("abstain") or {}
            if abstain.get("abstain"):
                # §2.5 第 8 步：证据不足 → 空证据包，不凭空补齐，也不降级旧接口。
                logger.debug("[amo] 自主召回 abstain: %s" % (abstain.get("reason") or "?"))
                return []
            items = evidence.get("items") or []
            return items if isinstance(items, list) else []
        except Exception as exc:
            logger.debug("[amo] 自主召回异常（保留本地结果）: %s" % exc)
            return []

    @staticmethod
    def _map_platform_items(rows, *, autonomous):
        """把平台召回结果统一成插件内部记忆条目（legacy / autonomous 两种形态）。"""
        items = []
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            body = re.sub(r"\s+", " ", str(row.get("body") or row.get("content") or "")).strip()
            if len(body) < 2:
                continue
            verification = str(row.get("verification") or "UNCONFIRMED").upper()
            if autonomous:
                epistemic = str(row.get("epistemic_status") or "").upper()
                corroboration = int(row.get("corroboration") or 0)
                # 互证加分：≥2 条独立来源互证的证据按珍贵档处理。
                tier = 2 if epistemic in {"CONFIRMED", "OBSERVED"} or corroboration >= 2 else 1
                confidence = row.get("confidence")
                try:
                    confidence = float(confidence) if confidence is not None else None
                except (TypeError, ValueError):
                    confidence = None
                importance = confidence if confidence is not None else (0.85 if tier >= 2 else 0.6)
                kind = "fact"
                created_at = 0
                raw_recorded = row.get("recorded_at")
                if isinstance(raw_recorded, str) and raw_recorded:
                    try:
                        created_at = int(
                            datetime.fromisoformat(raw_recorded.replace("Z", "+00:00")).timestamp()
                        )
                    except Exception:
                        created_at = 0
                source_uri = str(row.get("source_uri") or "")
                lifecycle_state = str(row.get("lifecycle_state") or "ACTIVE").upper()
                lifecycle_prefix = {
                    "STALE": "【历史记忆：有效期已过】",
                    "QUARANTINED": "【待核实/存在争议：不得当作确定事实】",
                    "SEALED": "【已封存：不得当作当前事实】",
                }.get(lifecycle_state, "")
                # 注入体量控制：平台证据正文可达 700 字，520 token 配额只塞得下
                # 1 条；截到 150 字（完整证据仍在 source_uri 溯源链里），让预算层
                # 能装下 2-3 条完整记忆。
                content = body if len(body) <= 150 else body[:150].rstrip() + "…"
                content = lifecycle_prefix + content
                items.append({
                    "content": content[:700],
                    "title": str(row.get("title") or "")[:120],
                    "tier": tier,
                    "importance": importance,
                    "kind": kind,
                    "source": "amo_data_platform",
                    "status": "active",
                    "verification": verification,
                    "epistemic_status": epistemic,
                    "lifecycle_state": lifecycle_state,
                    "source_ref": source_uri,
                    "source_uri": source_uri,
                    "corroboration": corroboration,
                    "query_coverage": row.get("query_coverage", 0),
                    "conflict_with": list(row.get("conflict_with") or []),
                    "life_stage": "UNKNOWN",
                    "life_track": "",
                    "created_at": created_at,
                    "hits": 0,
                    "expires_at": None,
                })
            else:
                importance = to_float(row.get("importance"), 0.7)
                items.append({
                    "content": body[:700],
                    "title": str(row.get("title") or "")[:120],
                    "tier": 2 if verification in {"CONFIRMED_BY_USER", "OBSERVED"} or importance >= 0.8 else 1,
                    "importance": importance,
                    "kind": str(row.get("memory_type") or row.get("event_category") or "fact"),
                    "source": "amo_data_platform",
                    "status": str(row.get("status") or "active"),
                    "verification": verification,
                    "source_ref": str(row.get("source_ref") or ""),
                    "life_stage": str(row.get("life_stage") or "UNKNOWN"),
                    "life_track": str(row.get("life_track") or ""),
                    "created_at": row.get("created_at", 0),
                    "hits": 0,
                    "expires_at": None,
                })
        return items

    async def _data_platform_recall(self, uid, text, limit=6, event=None):
        """共享 PostgreSQL 长期记忆：自主召回（证据包＋abstain）优先；
        仅当新路由不存在（404，旧服务端）时降级旧 /v1/context/retrieve。"""
        try:
            from .knowledge import AmoDataGateway
            gateway = AmoDataGateway.from_env(logger=logger, timeout=1.2)
            if not gateway.enabled:
                return []
            # Fail closed: without a trustworthy message event, do not assume a private scope.
            if event is None:
                return []
            try:
                is_private = bool(event.is_private_chat())
                scope = "private" if is_private else "group"
                group_id = "" if is_private else str(event.get_group_id() or "")
            except Exception:
                return []
            if scope == "group" and not group_id:
                return []

            remote_items = await self._data_platform_autonomous_recall(
                gateway, uid, text, scope, group_id, limit,
            )
            if remote_items is not _AGENT4_LEGACY_FALLBACK:
                return self._map_platform_items(remote_items, autonomous=True)

            # 旧服务端降级：保留原 visibility 裁决与旧接口映射。
            relationship_uid = str(os.environ.get("AMO_DATA_RELATIONSHIP_UID") or "").strip()
            visibility = ["GROUP", "PUBLIC"] if scope == "group" else ["PUBLIC"]
            if scope == "private" and relationship_uid and str(uid or "") == relationship_uid:
                visibility = ["PRIVATE", "RELATIONSHIP", "PUBLIC"]
            remote = await asyncio.wait_for(
                gateway.retrieve_context(
                    str(text or ""), domains=self._data_platform_domains(text),
                    scope_type=scope,
                    scope_entity_id=group_id if scope == "group" else str(uid or ""),
                    visibility=visibility,
                    limit=max(1, min(12, to_int(limit, 6))),
                    include_proposed=False,
                ),
                timeout=1.35,
            )
            return self._map_platform_items((remote or {}).get("items"), autonomous=False)
        except Exception as exc:
            logger.debug("[amo] 共享长期记忆召回失败（保留本地结果）: %s" % exc)
            return []

    async def _record_episode_turn(self, event, uid, user_text, reply_text):
        """§2.1 情景记忆钩子：把本轮对话（why/过程/感受）记为情景记忆。

        fail-open：不可达/异常一律跳过，绝不阻断回复链路。
        由 main.py on_llm_response 以 create_task 后台调用。
        """
        try:
            user_text = str(user_text or "").strip()
            reply_text = str(reply_text or "").strip()
            if not user_text or not reply_text:
                return {"ok": False, "reason": "empty_turn"}
            # mining：撤回过的消息也不记情景记忆（fail-open，见 recall_registry）。
            try:
                from .recall_registry import get_registry as _recall_get_registry
                _raw = getattr(getattr(event, "message_obj", None), "raw_message", None)
                _msg_id = str(_raw.get("message_id") or "") if isinstance(_raw, dict) else ""
                if _msg_id and _recall_get_registry().is_recalled(
                    _msg_id, str(getattr(event, "unified_msg_origin", "") or "")
                ):
                    return {"ok": False, "reason": "recalled"}
            except Exception:
                pass
            from .episodic_client import record_episode

            scope = "private"
            group_id = ""
            try:
                if event is not None and not event.is_private_chat():
                    scope = "group"
                    group_id = str(event.get_group_id() or "")
            except Exception:
                pass
            # why：规则式意图启发（不调模型）。
            why = "question" if ("？" in user_text or "?" in user_text) else (
                "request" if re.search(r"帮我|帮忙|给我|查一下|看一下|来一张|画", user_text)
                else "chat"
            )
            process = "用户：%s → 回复：%s" % (user_text[:200], reply_text[:200])
            feelings = ""
            try:
                snap = self.state.feel_snapshot() or {}
                if isinstance(snap, dict) and snap:
                    named = str(
                        snap.get("dominant") or snap.get("primary") or snap.get("feel") or ""
                    ).strip()
                    if named:
                        feelings = named[:200]
                    else:
                        # 数值读数（心相镜像）：取前三维记成「维度=值」。
                        numeric = [
                            (str(k), v) for k, v in snap.items()
                            if isinstance(v, (int, float)) and not isinstance(v, bool)
                        ]
                        numeric.sort(key=lambda kv: -float(kv[1]))
                        feelings = ",".join("%s=%s" % (k, v) for k, v in numeric[:3])[:200]
            except Exception:
                pass
            result = await record_episode(
                user_message=user_text,
                bot_reply=reply_text,
                why=why,
                process=process,
                feelings=feelings,
                uid=str(uid or ""),
                umo=str(getattr(event, "unified_msg_origin", "") or ""),
                group_id=group_id,
                scope=scope,
            )
            if not (isinstance(result, dict) and result.get("ok")):
                reason = result.get("reason") if isinstance(result, dict) else "?"
                logger.debug("[amo] 情景记忆未记录（忽略）: %s" % reason)
            return result if isinstance(result, dict) else {"ok": False, "reason": "bad_result"}
        except Exception as exc:
            logger.debug("[amo] 情景记录钩子异常（忽略）: %s" % exc)
            return {"ok": False, "reason": "hook_error"}

    def _normalize_memories(self, rows):
        """把各家插件返回的记忆统一成 {content, tier, name, kind, ...}。"""
        items = []
        for row in rows or []:
            if isinstance(row, dict):
                content = str(row.get("content") or row.get("memory") or "").strip()
                importance = to_float(row.get("importance"), 0.5)
                name = str(row.get("name") or row.get("who") or "").strip()
                kind = str(row.get("kind") or row.get("memory_type") or "fact")
                created_at = row.get("created_at", 0)
            else:
                memory = getattr(row, "memory", None) or row
                content = str(getattr(memory, "content", "") or "").strip()
                importance = to_float(getattr(memory, "importance", 0.5), 0.5)
                name = str(getattr(memory, "name", "") or "").strip()
                kind = str(getattr(memory, "memory_type", "") or "fact")
                created_at = getattr(memory, "created_at", 0)
            if len(content) < 2:
                continue
            # mining：老记忆按遗忘曲线软化重要性（只降不升；created_at 认不出
            # 就原样透传，fail-open）。tier 用软化后的值重算，老记忆自然沉底。
            try:
                from .memory_lifecycle import apply_decay_to_importance
                importance = apply_decay_to_importance(importance, created_at)
            except Exception:
                pass
            items.append({
                "content": content[:500],
                "tier": 2 if importance >= 0.72 else (1 if importance >= 0.42 else 0),
                "importance": importance,
                "kind": kind,
                "name": name,
                "source": "hub",
                "created_at": created_at,
                "hits": 0,
                "expires_at": None,
            })
        return items

    def _memory_runtime(self):
        star = self

        class _Runtime:
            logger = logger

            @staticmethod
            def cfg(key, default=None):
                try:
                    data = star.config
                    if isinstance(data, dict):
                        return data.get(key, default)
                except Exception:
                    pass
                return default

            @staticmethod
            def bot_id():
                return star._data_bot_id()

            @staticmethod
            def get_plugin(names):
                # 内嵌记忆不是按 AstrBot 插件名注册的：按通用名字找不到时，
                # 必须退回 _data_plugin()（它还会试 self._embedded_data_plugin()），
                # 否则 MemoryHub 永远拿不到 provider，每轮都报「记忆来源 none」。
                wanted = {str(n).lower() for n in names}
                if wanted & {"astr_amo_data", "astrbot_plugin_amo_data", "astramodata"}:
                    plugin = star._data_plugin()
                    if plugin is not None:
                        return plugin
                return star._plugin_by_names(names)

            @staticmethod
            def normalize_memories(rows):
                return star._normalize_memories(rows)

        return _Runtime()

    async def _hydrate_recent(self, umo, limit=30):
        """从记忆终端把这个会话最近的话捞回内存，重启后也有上下文。"""
        umo = str(umo or "")
        if not umo:
            return
        if str(umo) in getattr(self, "_ctx_hydrated", set()):
            return
        rows = []
        hub = self._memory_hub()
        if hub is not None:
            try:
                rows = await hub.recent(umo, "", max(1, int(limit))) or []
            except Exception as exc:
                logger.debug("[amo] 能力层取上下文失败: %s" % exc)
                rows = []
        if not rows:
            mem = self._data_mem()
            lister = getattr(mem, "list_messages", None) if mem is not None else None
            if callable(lister):
                try:
                    rows = await lister(self._data_bot_id(), umo, max(1, int(limit))) or []
                except Exception as exc:
                    logger.debug("[amo] 从记忆终端取上下文失败: %s" % exc)
                    rows = []
        if not rows:
            try:
                rows = self.db.recent_messages(umo, max(1, int(limit)))
            except Exception:
                rows = []
        if not rows:
            return
        ordered = sorted(rows, key=lambda item: to_float(item.get("created_at"), 0))
        if hub is not None:
            try:
                hub.buffer.hydrate(umo, ordered[-self.CONTEXT_BUFFER_LIMIT:])
            except Exception:
                pass
        self._ctx_hydrated = getattr(self, "_ctx_hydrated", set())
        self._ctx_hydrated.add(str(umo))

    async def _recent_by_uid(self, uid, limit=20, umo=""):
        """取近聊：优先按会话，其次按 uid；都没有再退回缓冲/本地缓存。"""
        uid = str(uid or "")
        size = max(1, int(limit or 20))
        mem = self._data_mem()
        lister = getattr(mem, "list_messages", None) if mem is not None else None
        if callable(lister) and umo:
            # 按会话取：bot 行的 uid 是字面量 "bot"，按 uid 过滤会把她说的话全滤掉
            try:
                rows = await lister(self._data_bot_id(), str(umo), size) or []
            except Exception as exc:
                logger.debug("[amo] 读最近消息失败: %s" % exc)
                rows = []
            if rows:
                return sorted(rows, key=lambda item: to_float(item.get("created_at"), 0))[-size:]
        if callable(lister):
            try:
                rows = await lister(self._data_bot_id(), "", size, uid=uid) or []
            except Exception:
                rows = []
            if rows:
                return sorted(rows, key=lambda item: to_float(item.get("created_at"), 0))[-size:]
        merged = []
        hub = self._memory_hub()
        if hub is not None:
            try:
                merged = hub.buffer.by_uid(uid, size)
            except Exception:
                merged = []
        if merged:
            return sorted(merged, key=lambda item: to_float(item.get("created_at"), 0))[-size:]
        try:
            return self.db.messages_by_uid(uid, size)
        except Exception:
            return []

    async def _time_recall_context(self, event, uid):
        """按时间回看：他问"昨天下午/前天/上周三"时，去记忆终端取那段时间的聊天。"""
        if not self.cfg_bool("time_recall_enabled", True):
            return ""
        text = str(getattr(event, "message_str", "") or "")
        if not _looks_like_time_query(text):
            return ""
        mem = self._data_mem()
        if mem is None or not callable(getattr(mem, "recall_messages", None)):
            return ""
        try:
            umo = str(getattr(event, "unified_msg_origin", "") or "")
            # 配 0 / 负数时以前会「请求 4 条、只渲染 1 条」，两边都按同一档位收敛
            limit = max(1, min(40, self.cfg_int("time_recall_limit", 6)))
            result = await self._data_call(
                "recall_messages", self._data_bot_id(), query=text, umo=umo,
                uid=str(uid), limit=min(limit * 2, 40),
            )
        except Exception as exc:
            logger.debug("[amo] 时间回看失败: %s" % exc)
            return ""
        if not isinstance(result, dict):
            return ""
        messages = result.get("messages") or []
        label = str(result.get("label") or "")
        if not label:
            return ""
        return _render_time_block(label, messages, max_lines=max(1, int(limit)))

    def _embedded_data_plugin(self):
        """内嵌记忆：找不到独立记忆插件时，在进程内起一份。

        用的是同一个 Context、同一份 plugin_data/Astr_Amo_data/amo_data.db，
        对外接口（plugin.mem）与独立插件完全一致，所以上层代码不用改。
        """
        cached = getattr(self, "_embedded_data", None)
        if cached is not None:
            return cached
        if getattr(self, "_embedded_data_failed", False):
            return None
        try:
            from ..mem.mem_main import AmoDataPlugin as _EmbeddedData
        except Exception:
            try:
                from mem.mem_main import AmoDataPlugin as _EmbeddedData  # type: ignore
            except Exception as exc:
                self._embedded_data_failed = True
                logger.error("[amo] 内嵌记忆导入失败（记忆功能不可用）: %s" % exc)
                return None
        try:
            plugin = _EmbeddedData(self.context, self._embedded_data_config())
            self._embedded_data = plugin
            try:
                if getattr(plugin, "mem", None) is not None:
                    # 兄弟插件（影音/医疗/金融）找终端时要能拿到记忆门面
                    self.mem = plugin.mem
            except Exception:
                pass
            logger.debug("[amo] 内嵌记忆已启动（融合模式，%s）" % getattr(plugin, "db_path", ""))
            return plugin
        except Exception as exc:
            self._embedded_data_failed = True
            logger.error("[amo] 内嵌记忆启动失败（记忆功能不可用）: %s" % exc)
            return None


__all__ = [
    "MemoryOpsMixin",
]
