# -*- coding: utf-8 -*-
"""Amo 终端 · consts

从 main.py 平移而来（阶段 1 拆分），函数体与原文逐行一致，不要在这里改行为。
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

from .deps import *  # noqa: F401,F403  用到：re
__all__ = [
    "PLUGIN_NAME",
    "SCHEDULE_VERSION",
    "OUTFIT_VERSION",
    "DIARY_WARM_VERSION",
    "SICK_STATUSES",
    "USAGE_DEFAULT_PRICES",
    "FRAGMENT_TAIL_RE",
]

PLUGIN_NAME = "Astrbot_Amo_forever"
SCHEDULE_VERSION = "backbone-v14"
# backbone-v14（2026-12-06 Agent 10）：因果时间线接管景区/玩水/长假计划/
# 朋友聚餐（世界锚点），不再回退固定骨架；版本号提升让旧缓存（含凌晨生成的
# 固定脚本日程）在重启后自动重算一次。
OUTFIT_VERSION = "outfit-v11"  # 穿搭规则变了就改这里，旧日程会自动重配
DIARY_WARM_VERSION = "diary-v3"  # 小日记规则变了就改这里，会重新预生成
SICK_STATUSES = ("轻微不适", "感冒", "低烧", "发烧", "不舒服", "生病", "拉肚子")
USAGE_DEFAULT_PRICES = {
    "hit_peak": 0.04, "hit_idle": 0.02,
    "miss_peak": 2.0, "miss_idle": 1.0,
    "out_peak": 8.0, "out_idle": 4.0,
}
FRAGMENT_TAIL_RE = re.compile(
    r"(跟|和|与|对|给|被|让|冲|朝|向)[^，。、~\s]{0,2}"
    r"(闲聊|聊|说|讲话|说话|待着|待|一起|走|吃|喝)"
    r"(两句|几句|一会儿|一下|一会|半天|会儿)?$")

