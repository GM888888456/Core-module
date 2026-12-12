# -*- coding: utf-8 -*-
"""本地身份 ↔ QQ 实际资料的对账。

输入只有两个真源：``get_login_info``（QQ 昵称）和 AstrBot 人格名（角色本名）。
本地库是记忆，不是猜测：QQ 昵称被别处改了，这里记一次 external_change；
本地有 pending 的改名，先重查确认，再决定成功/失败。
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import time
from typing import Any, Optional

from ..storage.identity_repository import EVENT_EXTERNAL_CHANGE, STATUS_DONE

logger = logging.getLogger("amo_social")


class QQProfileClient:
    """OneBot 资料接口的薄封装。action 名照 NapCat 实际实现，不自己编。"""

    def __init__(self, client_provider, *, timeout=10.0):
        self._provider = client_provider
        self.timeout = float(timeout)

    async def _client(self):
        client = self._provider() if callable(self._provider) else self._provider
        if inspect.isawaitable(client):
            client = await client
        return client

    async def call(self, action, **params):
        client = await self._client()
        if client is None:
            raise RuntimeError("OneBot 连接不可用")
        func = getattr(client, "call_action", None)
        if not callable(func):
            raise RuntimeError("当前客户端没有 call_action")
        result = func(str(action), **params)
        if inspect.isawaitable(result):
            result = await asyncio.wait_for(result, timeout=self.timeout)
        if isinstance(result, dict):
            retcode = result.get("retcode")
            if retcode not in (None, 0):
                raise RuntimeError("%s 失败（retcode=%s）：%s" % (
                    action, retcode, result.get("message") or result.get("wording") or ""))
            if "data" in result:
                return result.get("data")
        return result

    async def get_login_info(self) -> tuple[str, str]:
        data = await self.call("get_login_info")
        if not isinstance(data, dict):
            return "", ""
        return str(data.get("user_id") or ""), str(data.get("nickname") or "").strip()

    async def get_nickname(self) -> str:
        return (await self.get_login_info())[1]

    async def set_nickname(self, nickname) -> Any:
        return await self.call("set_qq_profile", nickname=str(nickname))

    async def set_avatar(self, file) -> Any:
        """NapCat set_qq_avatar：file 收「路径 / URL / base64://」，其它格式它会报错。"""
        return await self.call("set_qq_avatar", file=str(file))


class IdentitySync:
    #: 默认 10 分钟对一次账；插件配置可以改
    MIN_INTERVAL = 600.0

    def __init__(self, manager, nickname_manager, client, *, min_interval=None):
        self.manager = manager
        self.repo = manager.repo
        self.nicknames = nickname_manager
        self.client = client
        self.min_interval = float(self.MIN_INTERVAL if min_interval is None else min_interval)
        self._last: dict[str, float] = {}
        self._lock = asyncio.Lock()

    async def sync(self, account_id=None, *, persona_name="", persona_aliases=(),
                   force=False) -> dict[str, Any]:
        async with self._lock:
            uid, nickname = await self.nicknames.read_qq_nickname()
            if not uid:
                return {"ok": False, "action": "unavailable", "reason": "读不到 QQ 登录信息"}
            account_id = str(account_id or uid)
            now = time.time()
            if (not force and self._last.get(account_id)
                    and now - self._last[account_id] < self.min_interval):
                return {"ok": True, "action": "throttled", "account_id": account_id}

            actions: list[str] = []
            identity = self.manager.identity(account_id, refresh=True)
            if identity is None:
                identity = self.manager.ensure(account_id, nickname or "陪伴",
                                               persona_name=persona_name)
                actions.append("bootstrap")

            recovered = await self.nicknames.recover_pending(account_id)
            if recovered:
                actions.append("recover_pending")
                identity = self.manager.identity(account_id, refresh=True)

            if nickname and identity and nickname != identity.current_nickname:
                if not self.repo.pending_events(account_id):
                    change = self.repo.apply_external_change(
                        account_id, nickname, source="qq_profile",
                        reason="QQ 上的昵称被改了")
                    self.manager.emit_change(change, source="external_change")
                    actions.append("external_change")
                else:
                    actions.append("pending_wait")

            identity = self.manager.identity(account_id, refresh=True) or identity
            if persona_name and identity and identity.persona_name != persona_name:
                self.manager.set_persona(account_id, persona_name=persona_name)
                actions.append("persona_name")

            preferred = []
            if persona_name and (not identity or persona_name != identity.current_nickname):
                preferred.append(persona_name)
            preferred.extend(list(persona_aliases or ()))
            if preferred:
                added = self.manager.merge_preferred(account_id, preferred, source="persona")
                if added:
                    actions.append("aliases+%d" % len(added))

            self.repo.touch_sync(account_id)
            self._last[account_id] = now
            current = self.manager.identity(account_id, refresh=True)
            result = {
                "ok": True,
                "action": "changed" if actions else "noop",
                "actions": actions,
                "account_id": account_id,
                "qq_nickname": nickname,
                "identity": current.to_dict() if current else {},
                "recovered": [item.to_dict() for item in recovered],
            }
            if actions:
                logger.info("[social] 身份对账：%s（QQ 昵称 %s）", ",".join(actions), nickname)
            return result

    def reset_throttle(self) -> None:
        self._last.clear()
