# -*- coding: utf-8 -*-
"""自主改昵称：校验 → 查实际昵称 → 写 pending → 调 QQ → 重查确认 → 落库。

开发方案里的失败处理逐条对应：

- QQ 接口失败：当前昵称不动，事件留 pending（同步任务会重查）；
- 接口超时：pending，下次 sync 以「QQ 实际昵称」为准恢复；
- 返回成功但昵称没变：verify_failed，本地不动；
- 重复执行：request_id 唯一，第二次直接返回同一条事件；
- 进程重启：pending 事件在库里，IdentitySync.recover_pending() 接着处理。
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass
from typing import Any, Optional

from ..storage.identity_repository import (
    EVENT_NICKNAME_CHANGED,
    STATUS_DONE,
    STATUS_FAILED,
    STATUS_PENDING,
    STATUS_VERIFY_FAILED,
)

logger = logging.getLogger("amo_social")

_INVISIBLE = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff"), None)
_SPACE_RE = re.compile(r"\s+")
_NAME_RE = re.compile(r"^[\u4e00-\u9fa5A-Za-z0-9·•_\-—\s]+$")
_CONTACT_RE = re.compile(r"(https?://|www\.|@[A-Za-z0-9_]{3,}|\d{6,})", re.I)
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")

#: 这些词不禁止（她本来就可能叫「小机器人」），只挡住明显冒充官方的名字
RESERVED_WORDS = ("官方", "客服", "管理员", "腾讯", "微信支付", "支付宝客服")

NAME_MIN, NAME_MAX = 2, 16


@dataclass(frozen=True)
class NicknameResult:
    ok: bool
    status: str
    old_nickname: str = ""
    new_nickname: str = ""
    qq_nickname: str = ""
    reason: str = ""
    event_id: Optional[int] = None
    changed: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "status": self.status,
            "old_nickname": self.old_nickname,
            "new_nickname": self.new_nickname,
            "qq_nickname": self.qq_nickname,
            "reason": self.reason,
            "event_id": self.event_id,
            "changed": self.changed,
        }


_RENAME_RE = re.compile(
    r"(?:把|给)?(?:你(?:自己)?|你的(?:名字|昵称))?(?:改|换)(?:个|一个)?(?:名字|昵称|名)?"
    r"(?:叫|成|为|做)\s*([^\s，。！？,.!?；;：:]{1,16})"
)
_TRAIL_PARTICLES = "吧啊呀哦嘛呗哈呢"


def normalize_nickname(name) -> str:
    # 只去零宽字符和首尾空白：换行/制表符要留给 _CONTROL_RE 去拒绝。
    # 之前折成空格，「沫\n沫」会变成「沫 沫」混过校验。
    return str(name or "").translate(_INVISIBLE).strip()


def parse_rename_request(text) -> str:
    """从他的一句话里取目标昵称；取不到或名字不合法就返回空串。

    只认「改名叫X / 改成X / 换个昵称叫X」这种明确说法，
    「改天叫上他」这类不会命中。
    """
    body = normalize_nickname(text)
    if not body:
        return ""
    match = _RENAME_RE.search(body)
    if not match:
        return ""
    name = normalize_nickname(match.group(1)).rstrip(_TRAIL_PARTICLES).strip()
    ok, _why = NicknameManager.validate(name)
    return name if ok else ""


class NicknameManager:
    #: pending 超过这么久还没生效就判失败，避免永远挂着
    PENDING_TTL = 600.0

    def __init__(self, manager, client, *, verify_attempts=3, verify_interval=0.8,
                 pending_ttl=None):
        self.manager = manager
        self.repo = manager.repo
        self.client = client
        self.verify_attempts = max(1, int(verify_attempts))
        self.verify_interval = max(0.0, float(verify_interval))
        self.pending_ttl = float(pending_ttl if pending_ttl is not None else self.PENDING_TTL)
        self._lock = asyncio.Lock()

    # ---------- 校验 ----------
    @classmethod
    def validate(cls, name) -> tuple[bool, str]:
        text = normalize_nickname(name)
        if not text:
            return False, "昵称不能为空"
        if len(text) < NAME_MIN or len(text) > NAME_MAX:
            return False, "昵称要 %d~%d 个字" % (NAME_MIN, NAME_MAX)
        if _CONTROL_RE.search(text):
            return False, "昵称里不能有换行/控制字符"
        if not _NAME_RE.match(text):
            return False, "昵称只能有中文、字母、数字和 · _ -"
        if not re.search(r"[\u4e00-\u9fa5A-Za-z0-9]", text):
            return False, "昵称至少要有一个中文/字母/数字"
        if _CONTACT_RE.search(text):
            return False, "昵称里不要放链接、@ 或长串数字"
        for word in RESERVED_WORDS:
            if word in text:
                return False, "昵称不能冒充官方（含「%s」）" % word
        return True, ""

    # ---------- 读 QQ 实际昵称 ----------
    async def read_qq_nickname(self) -> tuple[str, str]:
        try:
            return await self.client.get_login_info()
        except Exception as exc:
            # 启动瞬间反向 WS 可能还没连上，这是正常现象，别报 WARNING。
            logger.debug("[social] 读取 QQ 昵称失败: %s: %r", type(exc).__name__, exc)
            return "", ""

    async def _verify(self, target: str) -> Optional[str]:
        """重查实际昵称；读不到返回 None（按未知处理，不判失败）。"""
        last = None
        for index in range(self.verify_attempts):
            if index and self.verify_interval:
                await asyncio.sleep(self.verify_interval)
            _uid, nickname = await self.read_qq_nickname()
            if nickname:
                last = nickname
            if nickname == target:
                return nickname
        return last

    # ---------- 改名 ----------
    async def change(self, account_id, new_nickname, *, source="self_initiated",
                     reason="", request_id=None) -> NicknameResult:
        new_nickname = normalize_nickname(new_nickname)
        valid, why = self.validate(new_nickname)
        if not valid:
            return NicknameResult(False, "invalid", new_nickname=new_nickname, reason=why)

        async with self._lock:
            identity = self.manager.identity(account_id, refresh=True)
            if identity is None:
                return NicknameResult(False, "unavailable", new_nickname=new_nickname,
                                      reason="本地还没有这个身份，先同步一次")
            uid, actual = await self.read_qq_nickname()
            if not uid:
                return NicknameResult(False, "unavailable", old_nickname=identity.current_nickname,
                                      new_nickname=new_nickname,
                                      reason="OneBot 连不上，读不到 QQ 昵称")
            if actual == new_nickname:
                if identity.current_nickname != actual:
                    change = self.repo.apply_external_change(
                        account_id, actual, source="qq_profile",
                        reason="准备改名时发现账号已经是这个名字")
                    self.manager.emit_change(change, source="external_change")
                return NicknameResult(True, "noop", old_nickname=identity.current_nickname,
                                      new_nickname=new_nickname, qq_nickname=actual,
                                      reason="QQ 上已经是这个名字")

            if request_id:
                existing = self.repo.find_event_by_request(request_id)
                if existing and existing.get("status") == STATUS_DONE:
                    return NicknameResult(
                        False, "duplicate", old_nickname=str(existing.get("old_value") or ""),
                        new_nickname=str(existing.get("new_value") or ""),
                        qq_nickname=actual, reason="这个请求已经执行过",
                        event_id=int(existing["id"]),
                    )

            event = self.repo.begin_change(
                account_id, new_nickname, source=source, reason=reason,
                request_id=request_id, event_type=EVENT_NICKNAME_CHANGED,
            )
            event_id = int(event["id"])
            if event.get("status") == STATUS_DONE:
                return NicknameResult(False, "duplicate", old_nickname=str(event.get("old_value") or ""),
                                      new_nickname=new_nickname, qq_nickname=actual,
                                      reason="这个请求已经执行过", event_id=event_id)

            try:
                await self.client.set_nickname(new_nickname)
            except Exception as exc:
                # 不判死：QQ 可能已经改了只是响应超时，留给 sync 重查
                logger.warning("[social] 改昵称调用失败（保留 pending）: %s", exc)
                return NicknameResult(False, STATUS_PENDING, old_nickname=identity.current_nickname,
                                      new_nickname=new_nickname, qq_nickname=actual,
                                      reason="调用失败：%s" % exc, event_id=event_id)

            actual_after = await self._verify(new_nickname)
            if actual_after is None:
                return NicknameResult(False, STATUS_PENDING, old_nickname=identity.current_nickname,
                                      new_nickname=new_nickname, qq_nickname=actual,
                                      reason="改完读不到实际昵称，等下次同步重查",
                                      event_id=event_id)
            if actual_after == new_nickname:
                change = self.repo.finish_change(event_id, status=STATUS_DONE,
                                                 actual_nickname=new_nickname,
                                                 reason=reason or "改名成功")
                self.manager.emit_change(change, source=source, reason=reason)
                logger.info("[social] 昵称已改：%s → %s（v%s）",
                            change.old_nickname, change.new_nickname, change.identity_version)
                return NicknameResult(True, "changed", old_nickname=change.old_nickname,
                                      new_nickname=change.new_nickname, qq_nickname=actual_after,
                                      reason=reason, event_id=event_id, changed=change.changed)

            self.repo.finish_change(
                event_id, status=STATUS_VERIFY_FAILED,
                reason="QQ 实际昵称仍是「%s」，没改成「%s」" % (actual_after, new_nickname))
            logger.warning("[social] 改昵称没生效：目标是 %s，实际 %s", new_nickname, actual_after)
            return NicknameResult(False, STATUS_VERIFY_FAILED,
                                  old_nickname=identity.current_nickname,
                                  new_nickname=new_nickname, qq_nickname=actual_after,
                                  reason="QQ 返回成功但实际昵称没变", event_id=event_id)

    # ---------- 恢复 ----------
    async def recover_pending(self, account_id) -> list[NicknameResult]:
        pending = self.repo.pending_events(account_id)
        if not pending:
            return []
        _uid, actual = await self.read_qq_nickname()
        if not actual:
            return []
        results = []
        now = time.time()
        for event in pending:
            target = str(event.get("new_value") or "")
            event_id = int(event["id"])
            if target and actual == target:
                change = self.repo.finish_change(event_id, status=STATUS_DONE,
                                                 actual_nickname=actual,
                                                 reason="重启/重连后重查确认")
                self.manager.emit_change(change, source=str(event.get("source") or "recover"))
                results.append(NicknameResult(True, "recovered", old_nickname=change.old_nickname,
                                              new_nickname=actual, qq_nickname=actual,
                                              reason="重查确认已生效", event_id=event_id,
                                              changed=change.changed))
                continue
            created_ts = float(event.get("created_ts") or 0)
            # created_ts=0 是「不知道什么时候创建的」，按最老处理；
            # 以前写成 `if created_ts and ...`，这类事件永远不判超时。
            if (now - created_ts) > self.pending_ttl:
                self.repo.finish_change(
                    event_id, status=STATUS_FAILED,
                    reason="超时未生效（QQ 实际昵称：%s）" % actual)
                results.append(NicknameResult(False, STATUS_FAILED,
                                              new_nickname=target, qq_nickname=actual,
                                              reason="超时未生效", event_id=event_id))
        return results
