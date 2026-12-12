# -*- coding: utf-8 -*-
"""NapCat 的 QQ 空间扩展接口（OneBot action）薄封装。

照源码里的 payloadSchema 写，不自己编 action：

    get_qzone_feeds        {format?, page_num?, count?, cursor?}
    get_qzone_msg_list     {format?, target_uin?, pos?, num?, cursor?}
    get_qzone_msg_detail   {tid?, target_uin?, pos?, num?, feed_ref?}
    get_qzone_comment_list {feed_ref, cursor?}
    like_qzone             {tid?, target_uin?, abstime?, feed_ref?}（两种定位不能混用）
    unlike_qzone           同上
    comment_qzone          {tid?, target_uin?, content, comment_id?, comment_uin?,
                            reply_uin?, reply_name?, images?, feed_ref?, comment?, reply_user?}
    send_qzone_msg         {content, images?, ugc_right?, target_uins?}
    delete_qzone_msg       {tid}
    get_qzone_profile      {target_uin?}
    set_qzone_profile      {name?, description?}

返回统一走 ``data``；retcode 非 0 抛 QZoneError，调用方自己决定降级。
"""

from __future__ import annotations

import asyncio
import inspect
import re
from html import unescape
from typing import Any, Optional

_TAG_RE = re.compile(r"<[^>]+>")
_SPACE_RE = re.compile(r"\s+")


class QZoneError(RuntimeError):
    pass


def html_to_text(html) -> str:
    text = str(html or "")
    if not text:
        return ""
    text = re.sub(r"(?is)<(script|style).*?</\1>", " ", text)
    text = _TAG_RE.sub(" ", text)
    text = unescape(text)
    return _SPACE_RE.sub(" ", text).strip()


def normalize_feed(feed) -> dict[str, Any]:
    """把 SnowLuma 的 feed 统一成内部字段（外键、作者、正文、时间、计数）。"""
    if not isinstance(feed, dict):
        return {}
    tid = str(feed.get("tid") or "").strip()
    uin = str(feed.get("uin") or "").strip()
    timestamp = int(feed.get("time") or 0)
    key = str(feed.get("key") or "").strip()
    # 实测会夹带 advertisement_outlink_0 这种广告位（uin/tid 都空）：
    # 既不能点赞，也不该进她的社交上下文。
    if key.startswith("advertisement") or (not uin and not tid):
        return {}
    external = key or tid or ("%s:%s" % (uin, timestamp) if uin else "")
    content = str(feed.get("content") or "").strip()
    images = feed.get("images") if isinstance(feed.get("images"), list) else []
    return {
        "external_feed_id": external,
        "uin": uin,
        "nickname": str(feed.get("nickname") or "").strip(),
        "tid": tid,
        "content": content or html_to_text(feed.get("html")),
        "content_complete": bool(feed.get("content_complete")),
        "published_ts": timestamp,
        "like_count": int(feed.get("like_count") or 0),
        "comment_count": int(feed.get("comment_count") or 0),
        "images": images,
        "appid": int(feed.get("appid") or 0),
        "raw": feed,
    }


class QZoneAdapter:
    def __init__(self, client_provider, *, timeout=20.0):
        self._provider = client_provider
        self.timeout = float(timeout)

    async def _client(self):
        client = self._provider() if callable(self._provider) else self._provider
        if inspect.isawaitable(client):
            client = await client
        return client

    async def call(self, action, **params) -> Any:
        payload = {key: value for key, value in params.items() if value is not None}
        client = await self._client()
        if client is None:
            raise QZoneError("OneBot 连接不可用")
        func = getattr(client, "call_action", None)
        if not callable(func):
            raise QZoneError("当前客户端没有 call_action")
        try:
            result = func(str(action), **payload)
            if inspect.isawaitable(result):
                result = await asyncio.wait_for(result, timeout=self.timeout)
        except asyncio.TimeoutError:
            raise QZoneError("%s 超时（%ss）" % (action, self.timeout))
        except QZoneError:
            raise
        except Exception as exc:
            raise QZoneError("%s 调用失败：%s: %r" % (action, type(exc).__name__, exc))
        if isinstance(result, dict):
            retcode = result.get("retcode")
            if retcode not in (None, 0):
                raise QZoneError("%s 失败（retcode=%s）：%s" % (
                    action, retcode, result.get("message") or result.get("wording") or ""))
            if "data" in result:
                return result.get("data")
        return result

    # ---------- 读 ----------
    async def get_feeds(self, page_num=1, count=10, cursor=None) -> dict:
        data = await self.call("get_qzone_feeds", page_num=int(page_num), count=int(count),
                               cursor=cursor)
        return data if isinstance(data, dict) else {"feeds": [], "has_more": False,
                                                   "next_cursor": None}

    async def get_my_feeds(self, pos=0, num=20) -> dict:
        data = await self.call("get_qzone_msg_list", pos=int(pos), num=int(num))
        return data if isinstance(data, dict) else {"total": 0, "msglist": []}

    async def get_feed_detail(self, tid, target_uin=None, pos=0, num=20) -> dict:
        data = await self.call("get_qzone_msg_detail", tid=str(tid), target_uin=target_uin,
                               pos=int(pos), num=int(num))
        return data if isinstance(data, dict) else {}

    async def get_comments(self, feed_ref) -> dict:
        data = await self.call("get_qzone_comment_list", feed_ref=feed_ref)
        return data if isinstance(data, dict) else {}

    async def get_profile(self, target_uin=None) -> dict:
        data = await self.call("get_qzone_profile", target_uin=target_uin)
        return data if isinstance(data, dict) else {}

    # ---------- 写 ----------
    async def publish_feed(self, content, images=None, ugc_right=1, target_uins=None) -> dict:
        payload = {"content": str(content or ""), "ugc_right": int(ugc_right or 1)}
        if images:
            payload["images"] = [str(item) for item in images]
        if target_uins:
            payload["target_uins"] = list(target_uins)
        data = await self.call("send_qzone_msg", **payload)
        return data if isinstance(data, dict) else {}

    async def delete_feed(self, tid) -> Any:
        return await self.call("delete_qzone_msg", tid=str(tid))

    async def like_feed(self, feed) -> Any:
        tid = str((feed or {}).get("tid") or "")
        uin = str((feed or {}).get("uin") or (feed or {}).get("target_uin") or "")
        abstime = int((feed or {}).get("published_ts") or (feed or {}).get("abstime") or 0)
        if not tid:
            raise QZoneError("这条动态没有 tid，不能点赞")
        return await self.call("like_qzone", tid=tid, target_uin=(uin or None),
                               abstime=abstime)

    async def unlike_feed(self, feed) -> Any:
        tid = str((feed or {}).get("tid") or "")
        uin = str((feed or {}).get("uin") or (feed or {}).get("target_uin") or "")
        abstime = int((feed or {}).get("published_ts") or (feed or {}).get("abstime") or 0)
        if not tid:
            raise QZoneError("这条动态没有 tid，不能取消点赞")
        return await self.call("unlike_qzone", tid=tid, target_uin=(uin or None),
                               abstime=abstime)

    async def comment_feed(self, feed, content, reply_to=None) -> Any:
        tid = str((feed or {}).get("tid") or "")
        uin = str((feed or {}).get("uin") or (feed or {}).get("target_uin") or "")
        if not tid:
            raise QZoneError("这条动态没有 tid，不能评论")
        params = {"tid": tid, "target_uin": (uin or None), "content": str(content or "")}
        if reply_to:
            params["comment_id"] = str(reply_to.get("comment_id") or "")
            params["comment_uin"] = str(reply_to.get("comment_uin") or reply_to.get("uin") or "")
            if reply_to.get("reply_uin"):
                params["reply_uin"] = str(reply_to.get("reply_uin"))
            if reply_to.get("reply_name"):
                params["reply_name"] = str(reply_to.get("reply_name"))
        return await self.call("comment_qzone", **params)

    async def set_profile(self, name=None, description=None) -> Any:
        return await self.call("set_qzone_profile", name=name, description=description)
