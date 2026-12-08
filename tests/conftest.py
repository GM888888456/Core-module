# -*- coding: utf-8 -*-
"""tests/conftest.py — Agent001（nucleus-tests）独占。

提供两件事：

1. ``src/`` 路径引导：即使没有 ``PYTHONPATH=src`` 也能 import nucleus.*；
2. ``run_async`` fixture：用 ``asyncio.run`` 跑协程。项目只允许标准库 +
   pytest（无 pytest-asyncio），terminal 包的异步 API 一律经它驱动。
"""
import asyncio
import sys
from pathlib import Path

import pytest

_SRC = Path(__file__).resolve().parent.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))


@pytest.fixture
def run_async():
    """同步测试里驱动协程的入口（asyncio.run 语义）。"""

    def _run(coro):
        return asyncio.run(coro)

    return _run