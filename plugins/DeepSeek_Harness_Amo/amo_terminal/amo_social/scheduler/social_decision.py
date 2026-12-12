# -*- coding: utf-8 -*-
"""让模型只做一个判断，返回严格 JSON；解析失败一律当成「不做」。

为什么不让模型直接调用接口：

- 模型会编 action 名和参数；
- 模型不擅长判重、预算、隐私这些硬约束；
- 这些都在 SocialScheduler / Publisher / Manager 里用确定性代码做。
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any, Callable

logger = logging.getLogger("amo_social")

#: 2026-12-04：主模型是 Claude，直接让它「你就是某某」会触发身份拒绝
#: （日志里出现过 “I'm Claude, made by Anthropic. I can't roleplay…” 直接整段不回 JSON）。
#: 改成「替角色代笔」的第三人称写法，它只当一个写作任务处理。
SYSTEM = ("你在为一部小说里的角色代笔，替她做日常小决定。"
          "只输出一个 JSON 对象，不要解释，不要 Markdown 代码块，"
          "不要讨论你自己的身份或能力。")


@dataclass(frozen=True)
class Decision:
    action: str = "skip"
    content: str = ""
    reason: str = ""
    confidence: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {"action": self.action, "content": self.content,
                "reason": self.reason, "confidence": self.confidence}


@dataclass(frozen=True)
class NicknameDecision:
    change: bool = False
    nickname: str = ""
    reason: str = ""
    confidence: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {"change": self.change, "nickname": self.nickname,
                "reason": self.reason, "confidence": self.confidence}


def parse_json_object(text) -> dict:
    """从模型输出里抠出第一个完整的 JSON 对象；抠不到返回 {}。"""
    body = str(text or "")
    start = body.find("{")
    while start != -1:
        depth = 0
        for index in range(start, len(body)):
            char = body[index]
            if char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    try:
                        data = json.loads(body[start:index + 1])
                        return data if isinstance(data, dict) else {}
                    except Exception:
                        break
        start = body.find("{", start + 1)
    return {}


def _confidence(value) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(1.0, number))


class SocialDecision:
    def __init__(self, llm_call: Callable):
        self.llm_call = llm_call

    async def _ask(self, kind, prompt) -> dict:
        try:
            raw = await self.llm_call(kind, SYSTEM, prompt)
        except Exception as exc:
            logger.debug("[social] 决策模型调用失败: %s", exc)
            return {}
        return parse_json_object(raw)

    async def decide_publish(self, identity, life_lines) -> Decision:
        name = str(getattr(identity, "current_nickname", "") or "")
        life = "\n".join("- " + str(item) for item in (life_lines or [])) or "- （今天没什么特别的）"
        prompt = (
            "角色「" + name + "」今天的生活切片：\n" + life + "\n\n"
            "她要不要发一条 QQ 空间说说？\n"
            "规则：\n"
            "- 只有今天确实有值得分享的小事、见闻或心情才发；没有就 skip。大多数时候都该 skip。\n"
            "- 1~2 句，第一人称，口语，不提钱、住址、联系方式、别人的隐私，不复述私聊内容。\n"
            "- 不写链接，不带话题标签，不用「今天又是元气满满的一天」这种模板句。\n"
            '只输出：{"action":"publish" 或 "skip","content":"说说正文","reason":"一句话原因","confidence":0.0}'
        )
        data = await self._ask("social_publish", prompt)
        action = str(data.get("action") or "skip").strip().lower()
        content = str(data.get("content") or "").strip()
        if action not in ("publish", "skip"):
            action = "skip"
        if action == "publish" and not content:
            action = "skip"
        return Decision(action, content[:500], str(data.get("reason") or ""),
                        _confidence(data.get("confidence")))

    async def decide_interaction(self, feed, identity) -> Decision:
        self_name = str(getattr(identity, "current_nickname", "") or "她")
        name = str((feed or {}).get("nickname") or "好友")
        content = str((feed or {}).get("content") or "").strip()[:160]
        prompt = (
            "角色「" + self_name + "」看到好友「" + name + "」发了一条空间动态：\n" + content + "\n\n"
            "她要不要点个赞，或者留一句评论？\n"
            "规则：\n"
            "- 只有真的有意思、或者想说一句才动；拿不准就 skip。\n"
            "- 评论只写一句自然的话，不提问、不套近乎、不提隐私、不复述对方原话。\n"
            '只输出：{"action":"like" 或 "comment" 或 "skip","content":"评论正文（like/skip 留空）","reason":"一句话原因","confidence":0.0}'
        )
        data = await self._ask("social_interact", prompt)
        action = str(data.get("action") or "skip").strip().lower()
        comment = str(data.get("content") or "").strip()
        if action not in ("like", "comment", "skip"):
            action = "skip"
        if action == "comment" and not comment:
            action = "skip"
        return Decision(action, comment[:120], str(data.get("reason") or ""),
                        _confidence(data.get("confidence")))

    async def decide_nickname(self, identity, life_lines, days_since=None) -> NicknameDecision:
        name = str(getattr(identity, "current_nickname", "") or "")
        alias_text = "、".join([str(item) for item in (getattr(identity, "aliases", []) or [])][:6])
        life = "\n".join("- " + str(item) for item in (life_lines or [])) or "- （没有什么特别的事）"
        if days_since is None:
            since = ""
        elif days_since < 1:
            since = "（你今天刚换过）"
        else:
            since = "（上次换昵称是 %s 天前）" % days_since
        prompt = (
            "角色「" + name + "」，别人平时叫她：" + (alias_text or name) + "。\n"
            "她最近的生活：\n" + life + "\n\n"
            "她在想要不要换掉自己的 QQ 昵称" + since + "。\n"
            "昵称就是个昵称，跟名字不一样，本来就能随时换，不用等理由，也不用攒着。\n"
            "想换就给新名字，不想换就 false。改了别人那边立刻看得见。\n"
            "规则：\n"
            "- 新昵称 2~12 个字，只能中文/字母/数字，不能有链接、@、长串数字、官方字样。\n"
            '只输出：{"change":true 或 false,"nickname":"新昵称","reason":"一句话原因","confidence":0.0}'
        )
        data = await self._ask("social_nickname", prompt)
        change = bool(data.get("change"))
        nickname = str(data.get("nickname") or "").strip()
        if not change or not nickname:
            change = False
        return NicknameDecision(change, nickname[:20], str(data.get("reason") or ""),
                                _confidence(data.get("confidence")))
