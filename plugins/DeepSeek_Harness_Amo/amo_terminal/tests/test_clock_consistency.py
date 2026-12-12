# -*- coding: utf-8 -*-
"""时区纪律：语义时间一律走 `_clock_now()`，不许用服务器本地时间。

容器跑在 UTC，而角色按 Asia/Shanghai 生活（时区可配）。`time.localtime()` /
`datetime.now()` 在这里都会差 8 小时——「大晚上的」「当前时间 23:52」这类事故
就是这么来的。这个测试只做一件事：把漏网的写法钉住。

    python -m pytest tests/test_clock_consistency.py -q
"""

from __future__ import annotations

import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

FORBIDDEN = re.compile(r"(time\.localtime\(\)|datetime\.now\(\))")
#: 时区底座本身当然要用「原始时间」
ALLOWED_FILES = {"amo_core/timeutil.py", "clock.py", "mem/mem_clock.py"}


def python_files():
    for base, dirs, names in os.walk(ROOT):
        dirs[:] = [d for d in dirs
                   if d not in ("tests", "__pycache__", ".git", "data", "tools")]
        for name in names:
            if name.endswith(".py"):
                yield os.path.join(base, name)


def offending() -> list:
    out = []
    for path in python_files():
        rel = os.path.relpath(path, ROOT).replace(os.sep, "/")
        if rel in ALLOWED_FILES:
            continue
        try:
            lines = open(path, encoding="utf-8").read().splitlines()
        except Exception:
            continue
        for index, line in enumerate(lines, 1):
            if line.lstrip()[:1] in ("#", chr(34), chr(39)):   # 注释/文档字符串
                continue
            if "_clock_now is None" in line or "def _clock" in line:
                continue      # 时钟拿不到时的兜底写法
            parts = line.strip().split()
            if len(parts) == 2 and parts[1] in ("datetime.now()", "_dt.datetime.now()",
                                                "time.localtime()"):
                continue      # 兜底函数体：return datetime.now()
            code = line.split("#", 1)[0]      # 行尾注释里提到不算
            if not FORBIDDEN.search(code):
                continue
            # 真正拿不到插件时钟时的兜底实现，允许
            if line.strip() in ("return datetime.now()", "return time.localtime()"):
                continue
            out.append("%s:%d: %s" % (rel, index, line.strip()))
    return out


class ClockConsistencyTest(unittest.TestCase):
    def test_no_naive_local_time_in_semantics(self):
        found = offending()
        self.assertEqual(found, [], "这些地方还在用服务器本地时间：\n" + "\n".join(found))

    def test_plugin_clock_is_available(self):
        import sys
        if ROOT not in sys.path:
            sys.path.insert(0, ROOT)
        from amo_core.timeutil import _clock_now
        self.assertTrue(callable(_clock_now))


if __name__ == "__main__":
    unittest.main()
