# -*- coding: utf-8 -*-
"""Amo 终端 · 主动记忆事件捕获（event_client）

把插件消息流接入数据平台 ``POST /v1/memory/events``（Active Memory §2.1）：
私聊对话轮次 → ``ConversationTurn``，用户纠正 → ``UserCorrection``，
由平台侧 memory_events 管线幂等写入 ``memory_events``（自动记忆捕获）。

设计原则：

* **fail-open**：数据平台不可达 / 未配 token / httpx 缺失 / 任何异常 →
  静默跳过（debug 日志），绝不阻断、绝不拖慢回复生成；
* **dedup_key 防重**：优先 message_id（与插件自身消息去重口径一致，
  ``turn:<umo>:<message_id>``）；缺 message_id 时退化为
  文本哈希 + 10 分钟时间桶，避免重复入库；
* **纯逻辑可测**：纠正识别 / dedup_key / 请求体构造不依赖网络与 astrbot，
  宿主机与容器都能跑单测。

配置（环境变量，与 knowledge/data_platform.py、episodic_client.py 同一来源；
未设置时从固定 env 文件加载 AMO_DATA_* 白名单键）：

* ``AMO_DATA_API_URL``：数据平台基地址（部署者填写，如
  ``http://amo-data-platform-api-1:8090``）；
* ``AMO_DATA_API_URLS``：候选地址清单（逗号分隔，按序尝试；覆盖内建缺省）；
  两者都未设置时缺省依次尝试 ``host.docker.internal:8090`` /
  ``127.0.0.1:8090``（容器 bridge / 宿主机直跑的通用兜底，不含部署专用服务名）；
* ``AMO_DATA_API_TOKEN_TERMINAL``：终端模块独立 Bearer token（推荐）；
* ``AMO_DATA_API_TOKEN``：旧版共享 token 兼容回退；两者均需带
  ``data:write:memory`` scope；未配置时请求会 401，fail-open 跳过；
* ``AMO_DATA_OWNER_ENTITY_ID``：事件归属实体 UUID（可留空，平台侧 owner 为 NULL）；
* ``AMO_DATA_TIMEOUT``：单地址尝试超时秒数（缺省 2.5，fail-open 后台任务从短）。

env 文件固定位置：容器内 ``/AstrBot/data/amo_data.env``（宿主机
``/data/astrbot/amo_data.env`` 同文件），chmod 600，只认 ``AMO_DATA_`` 前缀键。

群聊暂不捕获：群消息含他人发言，owner/ACL 口径未定，先只进私聊记忆域。
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import time
from datetime import datetime, timezone
from typing import Any

EVENTS_PATH = "/v1/memory/events"
SOURCE_NAME = "amo_terminal"
DEFAULT_TIMEOUT_SECONDS = 2.5
#: 缺省候选地址（按序尝试；空壳：通用 docker/宿主机兜底，不含部署专用服务名。
#: AMO_DATA_API_URL 设置后只试该地址；AMO_DATA_API_URLS（逗号分隔）整体覆盖）。
DEFAULT_CANDIDATE_URLS = (
    "http://host.docker.internal:8090",
    "http://127.0.0.1:8090",
)
#: 固定 env 文件位置（与 knowledge/data_platform.py、episodic_client.py 同源）。
_AMO_ENV_FILES = (
    "/AstrBot/data/amo_data.env",   # AstrBot 容器内
    "/data/astrbot/amo_data.env",   # 宿主机直跑
)

#: fire-and-forget 任务引用集：asyncio 只持弱引用，必须显式保活防 GC。
_PENDING_TASKS: set[asyncio.Task] = set()


def _load_env_file() -> None:
    """未设置时从固定 env 文件加载 AMO_DATA_* 白名单键（data_platform 同语义）。"""
    # 即使 API URL 已由进程环境提供，也必须继续加载 env 文件中的 token；
    # 否则“URL 在容器环境、token 在 amo_data.env”的常见部署组合会无凭据请求。
    for path in _AMO_ENV_FILES:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    key, _, val = line.partition("=")
                    key = key.strip()
                    if key.startswith("AMO_DATA_") and key not in os.environ:
                        os.environ[key] = val.strip()
            if os.environ.get("AMO_DATA_API_URL"):
                return
        except OSError:
            continue

# 用户纠正的保守识别词表：宁可漏报（记成普通轮次）也不要大量误报
# （UserCorrection 在平台侧有置信度加成，误报会污染记忆候选）。
_CORRECTION_MARKERS = (
    "不对", "搞错", "记错", "弄错", "说错", "纠正", "更正",
    "不是这样", "你记错了", "我的意思是", "其实是", "实际上是", "我说的是",
    "that's wrong", "thats wrong", "you're wrong", "youre wrong",
    "i meant", "actually it's", "no, it's",
)

# 深化捕获四类（路由优先级：纠正 > 承诺 > 兴趣 > 安排 > 情绪 > 普通轮次）。
# 同样保守：误分类的代价只是置信度/候选类型偏移，门控与待确认区兜底。
_PROMISE_MARKERS = (
    "答应", "承诺", "保证", "发誓", "说好了", "我保证",
    "一定去", "一定回", "一定到", "一定按时", "绝不",
    "promise", "i promise", "commit to", "guarantee", "i'll be there",
)
_INTEREST_MARKERS = (
    "喜欢", "爱好", "感兴趣", "迷上", "最爱", "常去", "爱喝", "爱吃", "想学",
    "love", "enjoy", "favorite", "favourite", "obsessed with",
)
_SCHEDULE_MARKERS = (
    "周末", "明天", "下周", "待会", "一会儿", "回头", "之后去", "有空去",
    "改天", "抽空", "plan to", "scheduled", "going to", "tomorrow",
)
_EMOTION_MARKERS = (
    "难过", "开心", "高兴", "不高兴", "焦虑", "紧张", "兴奋", "失落", "委屈",
    "生气", "烦躁", "想哭", "sad", "happy", "anxious", "excited", "nervous",
    "upset", "frustrated",
)

#: 路由优先级（先匹配先赢）：语义强信号优先于弱信号。
_ROUTING_PRIORITY: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("UserCorrection", "correction", _CORRECTION_MARKERS),
    ("PromiseMade", "promise", _PROMISE_MARKERS),
    ("InterestExpressed", "interest", _INTEREST_MARKERS),
    ("ScheduleMentioned", "schedule", _SCHEDULE_MARKERS),
    ("EmotionTriggered", "emotion", _EMOTION_MARKERS),
)


def classify_message(text: str) -> tuple[str, str]:
    """把一条用户消息路由到事件类型：返回 ``(event_type, category)``。

    保守词表 + 固定优先级；无命中 → ``("ConversationTurn", "turn")``。
    """
    if not text:
        return "ConversationTurn", "turn"
    lowered = text.lower()
    for event_type, category, markers in _ROUTING_PRIORITY:
        if any(marker in text or marker in lowered for marker in markers):
            return event_type, category
    return "ConversationTurn", "turn"


def looks_like_user_correction(text: str) -> bool:
    """保守识别用户纠正（"不对/你记错了/我的意思是…"）。"""
    if not text:
        return False
    lowered = text.lower()
    return any(
        marker in text or marker in lowered
        for marker in _CORRECTION_MARKERS
    )


def build_turn_dedup_key(
    umo: str,
    message_id: str | None,
    text: str,
    *,
    now: float | None = None,
) -> str:
    """轮次事件的幂等键：message_id 优先；缺省用文本哈希 + 10 分钟桶。"""
    if message_id:
        return "turn:%s:%s" % (umo, message_id)
    digest = hashlib.sha256(("%s\x00%s" % (umo, text)).encode("utf-8")).hexdigest()[:16]
    minute_bucket = int((now if now is not None else time.time()) // 600)
    return "turn:%s:%s:%d" % (umo, digest, minute_bucket)


def api_token() -> str:
    """优先使用终端独立 token；保留旧共享 token 作为迁移期兼容。"""
    _load_env_file()
    return str(
        os.environ.get("AMO_DATA_API_TOKEN_TERMINAL")
        or os.environ.get("AMO_DATA_API_TOKEN")
        or ""
    ).strip()


def candidate_urls() -> list[str]:
    """数据平台候选地址：AMO_DATA_API_URL 优先；AMO_DATA_API_URLS（逗号分隔）
    覆盖内建缺省；都未设置时按部署形态轮询通用兜底。"""
    _load_env_file()
    env_url = str(os.environ.get("AMO_DATA_API_URL") or "").strip()
    if env_url:
        return [env_url]
    env_list = str(os.environ.get("AMO_DATA_API_URLS") or "").strip()
    if env_list:
        urls = [u.strip() for u in env_list.replace("，", ",").split(",") if u.strip()]
        if urls:
            return urls
    return list(DEFAULT_CANDIDATE_URLS)


def build_event_request(
    event_type: str,
    *,
    text: str,
    umo: str,
    message_id: str | None = None,
    dedup_key: str | None = None,
    owner_entity_id: str | None = None,
    captured_at: str | None = None,
    category: str | None = None,
) -> dict[str, Any]:
    """构造 /v1/memory/events 请求体（与平台 EventIngestRequest 对齐）。"""
    payload: dict[str, Any] = {
        "text": text,
        "role": "user",
        "channel": "private",
        "unified_msg_origin": umo,
        "message_id": message_id or "",
        "captured_at": captured_at or datetime.now(timezone.utc).isoformat(),
        "source_plugin": SOURCE_NAME,
    }
    if category:
        payload["category"] = category
    return {
        "event_type": event_type,
        "source": SOURCE_NAME,
        "dedup_key": dedup_key,
        "owner_entity_id": owner_entity_id,
        "entity_ids": [],
        "payload": payload,
    }


async def emit_event(
    event_type: str,
    *,
    text: str,
    umo: str,
    message_id: str | None = None,
    dedup_key: str | None = None,
    owner_entity_id: str | None = None,
    category: str | None = None,
    base_urls: list[str] | None = None,
    token: str | None = None,
    timeout: float | None = None,
) -> dict[str, Any] | None:
    """POST 一条事件到数据平台；任何失败返回 None（fail-open，不抛异常）。

    依次尝试候选地址；非 200（如未配 token 的 401）继续尝试下一个，
    全部失败返回 None，由调用方记 debug 日志。
    """
    if owner_entity_id is None:
        _load_env_file()
        owner_entity_id = str(os.environ.get("AMO_DATA_OWNER_ENTITY_ID") or "").strip() or None
    body = build_event_request(
        event_type,
        text=text,
        umo=umo,
        message_id=message_id,
        dedup_key=dedup_key,
        owner_entity_id=owner_entity_id,
        category=category,
    )
    urls = list(base_urls) if base_urls is not None else candidate_urls()
    bearer = token if token is not None else api_token()
    per_timeout = float(
        timeout
        if timeout is not None
        else (str(os.environ.get("AMO_DATA_TIMEOUT") or "").strip() or DEFAULT_TIMEOUT_SECONDS)
    )
    try:
        import httpx  # 延迟导入：未安装时 fail-open 跳过
    except Exception:
        return None
    for base in urls:
        url = base.rstrip("/") + EVENTS_PATH
        headers = {"accept": "application/json"}
        if bearer:
            headers["authorization"] = "Bearer " + bearer
        try:
            async with httpx.AsyncClient(timeout=per_timeout) as client:
                resp = await client.post(url, json=body, headers=headers)
            if resp.status_code == 200:
                try:
                    return resp.json()
                except Exception:
                    return {"status_code": 200}
        except Exception:
            continue  # 不可达：换下一个候选地址
    return None


async def emit_conversation_turn(
    text: str,
    umo: str,
    *,
    message_id: str | None = None,
    dedup_key: str | None = None,
    owner_entity_id: str | None = None,
    **options: Any,
) -> dict[str, Any] | None:
    """捕获一条私聊对话轮次（ConversationTurn）。"""
    return await emit_event(
        "ConversationTurn",
        text=text,
        umo=umo,
        message_id=message_id,
        dedup_key=dedup_key,
        owner_entity_id=owner_entity_id,
        **options,
    )


async def emit_user_correction(
    text: str,
    umo: str,
    *,
    message_id: str | None = None,
    dedup_key: str | None = None,
    owner_entity_id: str | None = None,
    **options: Any,
) -> dict[str, Any] | None:
    """捕获一次用户纠正（UserCorrection，平台侧置信度加成）。"""
    return await emit_event(
        "UserCorrection",
        text=text,
        umo=umo,
        message_id=message_id,
        dedup_key=dedup_key,
        owner_entity_id=owner_entity_id,
        **options,
    )


async def emit_interest_expressed(
    text: str,
    umo: str,
    *,
    message_id: str | None = None,
    dedup_key: str | None = None,
    owner_entity_id: str | None = None,
    **options: Any,
) -> dict[str, Any] | None:
    """捕获兴趣/偏好表达（InterestExpressed）。"""
    return await emit_event(
        "InterestExpressed",
        text=text,
        umo=umo,
        message_id=message_id,
        dedup_key=dedup_key,
        owner_entity_id=owner_entity_id,
        **options,
    )


async def emit_schedule_mentioned(
    text: str,
    umo: str,
    *,
    message_id: str | None = None,
    dedup_key: str | None = None,
    owner_entity_id: str | None = None,
    **options: Any,
) -> dict[str, Any] | None:
    """捕获未来安排/计划（ScheduleMentioned）。"""
    return await emit_event(
        "ScheduleMentioned",
        text=text,
        umo=umo,
        message_id=message_id,
        dedup_key=dedup_key,
        owner_entity_id=owner_entity_id,
        **options,
    )


async def emit_emotion_triggered(
    text: str,
    umo: str,
    *,
    message_id: str | None = None,
    dedup_key: str | None = None,
    owner_entity_id: str | None = None,
    **options: Any,
) -> dict[str, Any] | None:
    """捕获情绪触发（EmotionTriggered，情景记录，记忆写入保守）。"""
    return await emit_event(
        "EmotionTriggered",
        text=text,
        umo=umo,
        message_id=message_id,
        dedup_key=dedup_key,
        owner_entity_id=owner_entity_id,
        **options,
    )


async def emit_promise_made(
    text: str,
    umo: str,
    *,
    message_id: str | None = None,
    dedup_key: str | None = None,
    owner_entity_id: str | None = None,
    **options: Any,
) -> dict[str, Any] | None:
    """捕获承诺（PromiseMade）。"""
    return await emit_event(
        "PromiseMade",
        text=text,
        umo=umo,
        message_id=message_id,
        dedup_key=dedup_key,
        owner_entity_id=owner_entity_id,
        **options,
    )


def _extract_message_id(event: Any) -> str:
    """与 main.py 消息去重同口径：message_obj.message_id / .id。"""
    message_obj = getattr(event, "message_obj", None)
    for attr in ("message_id", "id"):
        value = getattr(message_obj, attr, None) if message_obj is not None else None
        if value:
            return str(value)
    return ""


def _is_private(event: Any) -> bool:
    try:
        return bool(event.is_private_chat())
    except Exception:
        return False


async def _capture_task(
    event_type: str,
    *,
    text: str,
    umo: str,
    message_id: str,
    dedup_key: str,
    category: str,
    logger: Any,
) -> None:
    """后台捕获任务：emit_event 自身不抛异常，这里再兜一层底。"""
    try:
        result = await emit_event(
            event_type,
            text=text,
            umo=umo,
            message_id=message_id or None,
            dedup_key=dedup_key,
            category=category,
        )
        if logger is not None and result is None:
            logger.debug(
                "[amo] 记忆事件未捕获（数据平台不可达或未配 token）：%s %s"
                % (event_type, dedup_key)
            )
    except Exception as exc:  # pragma: no cover - 双保险
        if logger is not None:
            try:
                logger.debug("[amo] 记忆事件捕获异常: %s" % exc)
            except Exception:
                pass


def schedule_turn_capture(event: Any, *, logger: Any = None) -> asyncio.Task | None:
    """为一条消息调度后台记忆捕获（fire-and-forget，不阻断回复）。

    路由：``classify_message`` 按保守词表 + 优先级把消息分到
    UserCorrection / PromiseMade / InterestExpressed /
    ScheduleMentioned / EmotionTriggered / ConversationTurn。

    返回 Task 便于测试 await；生产调用方忽略即可。未调度（非私聊/空文本/
    命令/无事件循环）返回 None。异常一律吞掉并记 debug 日志。
    """
    try:
        text = str(getattr(event, "message_str", "") or "").strip()
        if not text:
            return None
        if text.startswith(("/", "／")):
            return None  # 命令不是对话轮次
        if not _is_private(event):
            return None  # 群聊暂不进私聊记忆域（owner/ACL 口径未定）
        umo = str(getattr(event, "unified_msg_origin", "") or "")
        message_id = _extract_message_id(event)
        dedup_key = build_turn_dedup_key(umo, message_id, text)
        event_type, category = classify_message(text)
        loop = asyncio.get_running_loop()
        task = loop.create_task(
            _capture_task(
                event_type,
                text=text,
                umo=umo,
                message_id=message_id,
                dedup_key=dedup_key,
                category=category,
                logger=logger,
            )
        )
        _PENDING_TASKS.add(task)
        task.add_done_callback(_PENDING_TASKS.discard)
        return task
    except Exception as exc:
        if logger is not None:
            try:
                logger.debug("[amo] 记忆事件捕获调度失败: %s" % exc)
            except Exception:
                pass
        return None


__all__ = [
    "EVENTS_PATH",
    "SOURCE_NAME",
    "DEFAULT_CANDIDATE_URLS",
    "looks_like_user_correction",
    "classify_message",
    "build_turn_dedup_key",
    "candidate_urls",
    "build_event_request",
    "emit_event",
    "emit_conversation_turn",
    "emit_user_correction",
    "emit_interest_expressed",
    "emit_schedule_mentioned",
    "emit_emotion_triggered",
    "emit_promise_made",
    "schedule_turn_capture",
]