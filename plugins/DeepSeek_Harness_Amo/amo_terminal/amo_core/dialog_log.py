# -*- coding: utf-8 -*-
"""对话专用日志：把「他：」「我：」「（不回）」写成 WARNING 级。

用法：日志级别设成 WARNING 之后，DEBUG/INFO 的调试噪音全部静默，
这里的三行是唯一会出现在 WebUI 日志页里的内容——一眼就是一段对话。
"""

from __future__ import annotations

import logging

logger = logging.getLogger("amo_terminal")

TAG = "[对话]"


def _clip(text, limit=200):
    body = " ".join(str(text or "").split())
    return body if len(body) <= limit else body[: limit - 1] + "…"


def heard(text, umo=""):
    if str(text or "").strip():
        logger.warning("%s 他：%s", TAG, _clip(text))


def said(text, umo=""):
    if str(text or "").strip():
        logger.warning("%s 我：%s", TAG, _clip(text))


def silent(text, why=""):
    body = " ".join(str(text or "").split())
    if not body:
        return
    tail = "：%s" % _clip(why, 40) if str(why or "").strip() else ""
    logger.warning("%s 他：%s →（不回%s）", TAG, _clip(text), tail)
