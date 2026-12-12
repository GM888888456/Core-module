# -*- coding: utf-8 -*-
"""Amo 身份档案（共享）：她的名字与别名只存这一份，给所有插件读。

唯一真源仍然是 AstrBot 的人格正文（「姓名：X（别名、……）」）；
本文件只是把解析结果落盘，让公司/出图等别的插件也能跟着改，
不用各自再写死一份名字。
"""
from __future__ import annotations

import json
import os
import time

FILENAME = "amo_identity.json"


def identity_path(plugin_dir: str = "") -> str:
    """plugin_dir = .../data/plugins/<插件目录>；存档放在 .../data/plugin_data/ 下。"""
    if not plugin_dir:
        return ""
    root = os.path.dirname(os.path.dirname(os.path.abspath(plugin_dir)))
    return os.path.join(root, "plugin_data", FILENAME)


def load_identity(plugin_dir: str = "") -> dict:
    path = identity_path(plugin_dir)
    if not path or not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding="utf-8") as stream:
            data = json.load(stream)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_identity(plugin_dir: str, name: str, aliases=None, **extra) -> str:
    """原子写入；返回文件路径（失败返回空串）。"""
    path = identity_path(plugin_dir)
    if not path:
        return ""
    payload = {
        "name": str(name or "").strip(),
        "aliases": [str(a).strip() for a in (aliases or []) if str(a).strip()],
        "updated_at": int(time.time()),
    }
    payload.update({k: v for k, v in extra.items() if v not in (None, "")})
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        os.replace(tmp, path)
        return path
    except Exception:
        return ""
