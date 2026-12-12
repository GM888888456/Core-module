# -*- coding: utf-8 -*-
"""Output Sanitizer 第 1 层：Unicode / 空白标准化。

只做「一定安全」的替换，判不准的一律不动：

- NFC 归一（不改变可见字形）
- CRLF / CR → LF
- 删除零宽字符、BOM、软连字符、双向控制符
- 删除 C0 / C1 控制字符（保留 \\n \\t）
- 全角空格 → 普通空格
- 输出端：行尾空格、连续 3 行以上空行

不动：emoji、中文标点、Markdown、正常的全角/半角字母数字。
"""

from __future__ import annotations

import re
import unicodedata

#: 零宽 / 方向控制 / BOM / 软连字符。``str.strip()`` 不认这些。
_INVISIBLE_RE = re.compile(
    "[\u00ad\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u206f\ufeff]"
)

#: C0 / C1 控制字符，保留 \n(0x0a) 与 \t(0x09)。
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")

_CRLF_RE = re.compile(r"\r\n?")
_FULLWIDTH_SPACE_RE = re.compile("\u3000+")
_LINE_TRAIL_RE = re.compile(r"[ \t]+\n")
_MANY_NEWLINES_RE = re.compile(r"\n{3,}")


def normalize_input(text):
    """入口标准化：删不可见/控制字符，统一换行。"""
    if not text:
        return ""
    out = unicodedata.normalize("NFC", str(text))
    out = _CRLF_RE.sub("\n", out)
    out = _INVISIBLE_RE.sub("", out)
    out = _CONTROL_RE.sub("", out)
    out = _FULLWIDTH_SPACE_RE.sub(" ", out)
    return out


def normalize_output(text):
    """出口空白归一：行尾空格、连续空行、首尾空白。"""
    out = str(text or "")
    out = _LINE_TRAIL_RE.sub("\n", out)
    out = _MANY_NEWLINES_RE.sub("\n\n", out)
    return out.strip()


__all__ = ["normalize_input", "normalize_output"]
