# -*- coding: utf-8 -*-
"""Amo 终端 · 用量与余额（UsageMixin）

从 main.py 的 HumanCorePlugin 整块搬出来的方法，方法体逐行未改。
由 HumanCorePlugin(..., UsageMixin, Star) 混入，self.* 照旧可用。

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

class UsageMixin:

    def _record_tokens(self, kind, provider, response):
        """把这次调用的 token 记进自己的表；provider_stats 只统计主回复，这里补内部调用。"""
        try:
            usage = getattr(response, "usage", None)
            if usage is None:
                return
            if isinstance(usage, dict):
                miss = usage.get("input_other", 0)
                cached = usage.get("input_cached", 0)
                out = usage.get("output", 0)
            else:
                miss = getattr(usage, "input_other", 0)
                cached = getattr(usage, "input_cached", 0)
                out = getattr(usage, "output", 0)
            if not (int(miss or 0) or int(cached or 0) or int(out or 0)):
                return
            model = ""
            try:
                model = str(provider.get_model() or "")
            except Exception:
                model = ""
            self.db.record_tokens(kind, model, miss, cached, out)
        except Exception as exc:
            logger.debug("[amo] 记 token 失败: %s" % exc)

    def _judge_provider_id(self):
        """判定模型随心流引擎一起删了，永远没有判定来源。"""
        return ""

    def _using_provider_id(self):
        try:
            provider = self.context.get_using_provider()
            return str((getattr(provider, "provider_config", None) or {}).get("id") or "")
        except Exception:
            return ""

__all__ = ["UsageMixin"]
