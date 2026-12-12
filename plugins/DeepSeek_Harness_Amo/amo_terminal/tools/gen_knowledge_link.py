#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成五插件里的 knowledge_link.py 加载入口。

用法：

    python3 tools/gen_knowledge_link.py          # 生成/覆盖五个入口
    python3 tools/gen_knowledge_link.py check    # 只检查，不写文件

规则与 amo_shared/gen_shims.py 一致：

- 入口自包含（loader + 降级实现），不依赖 sys.path、不依赖包模式；
- 覆盖前把旧文件备份成 ``.bak.shim.<时间戳>``；
- 真正的实现只有 ``<终端>/amo_shared/knowledge_link.py`` 一份，改行为改那份。
"""

from __future__ import annotations

import os
import sys
import time

PLUGINS_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TARGETS = (
    "DeepSeek_Harness_Amo_Terminal",
    "DeepSeek_Harness_Amo_Finance",
    "DeepSeek_Harness_Amo_Medical",
    "DeepSeek_Harness_Amo_Market",
    "DeepSeek_Harness_Amo_Image",
)
FILE_NAME = "knowledge_link.py"

TEMPLATE = '''# -*- coding: utf-8 -*-
"""knowledge_link.py —— 加载入口，不是实现。

真正的实现只有一份：``<终端插件>/amo_shared/knowledge_link.py``。

- 加载成功：本模块就是公共实现的转发，``from .knowledge_link import ...`` 照旧可用；
- 加载不到 / 版本过旧 / 缺接口：降级成本地空实现（``remember`` 直接返回失败理由），
  插件照常启动，只是这条能力不可用；
- 本文件由 ``tools/gen_knowledge_link.py`` 生成，手改会被下次生成覆盖。
"""

from __future__ import annotations

import importlib.util as _ilu
import logging as _logging
import os as _os
import sys as _sys

_LOG = _logging.getLogger(__name__)

#: 期望的公共实现版本：低于这个数就当「过旧」，降级
NEED = 1
#: 加载成功后必须存在的名字
PUBLIC = ('SHIM_VERSION', 'KnowledgeLink', 'available', 'counters',
          'get_link', 'remember', 'search', 'stats')
#: sys.modules 里的唯一名字：五个插件拿到的是同一个对象
_SHARED_NAME = "amo_shared_knowledge_link"
#: 终端插件的目录名（改名、多版本都认）
_TERMINAL_DIRS = (
    "amo_terminal", "DeepSeek_Harness_Amo_Terminal", "deepseek_harness_amo_terminal",
    "Astrbot_Amo_forever", "astrbot_plugin_amo_forever", "amo_forever",
)


def _terminal_dir():
    """找终端插件目录：从本文件往上跳，看哪一级的同级目录里有 amo_shared/ 标记。"""
    here = _os.path.dirname(_os.path.abspath(__file__))
    current = here
    for _ in range(4):
        parent = _os.path.dirname(current)
        if not parent or parent == current:
            break
        current = parent
        for name in _TERMINAL_DIRS:
            candidate = _os.path.join(current, name)
            if _os.path.isdir(_os.path.join(candidate, "amo_shared")):
                return candidate
    try:
        for entry in sorted(_os.listdir(current)):
            candidate = _os.path.join(current, entry)
            if _os.path.isdir(_os.path.join(candidate, "amo_shared")):
                return candidate
    except OSError:
        pass
    return None


def _load_shared():
    """按路径加载公共实现，返回 (模块, 失败原因)。任何异常都收敛成失败原因。"""
    root = _terminal_dir()
    if not root:
        return None, "没找到终端插件目录"
    path = _os.path.join(root, "amo_shared", "knowledge_link.py")
    if not _os.path.isfile(path):
        return None, "公共实现文件不存在：" + path
    try:
        mtime = _os.path.getmtime(path)
    except OSError:
        mtime = 0
    cached = _sys.modules.get(_SHARED_NAME)
    if cached is not None and getattr(cached, "_SHIM_MTIME", None) == mtime:
        return cached, ""
    if cached is not None:
        _sys.modules.pop(_SHARED_NAME, None)
    spec = _ilu.spec_from_file_location(_SHARED_NAME, path)
    if spec is None or spec.loader is None:
        return None, "无法为公共实现建立加载器"
    module = _ilu.module_from_spec(spec)
    _sys.modules[_SHARED_NAME] = module
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        _sys.modules.pop(_SHARED_NAME, None)
        return None, "公共实现加载失败：%s: %s" % (type(exc).__name__, exc)
    module._SHIM_MTIME = mtime
    return module, ""


def _publish(shared):
    names = []
    for name in dir(shared):
        if name.startswith("__"):
            continue
        if name.startswith("_") and name not in PUBLIC:
            continue
        value = getattr(shared, name)
        if isinstance(value, type(_os)):
            continue
        globals()[name] = value
        names.append(name)
    globals()["SHIM_SOURCE"] = "shared"
    globals()["__all__"] = sorted(set(names) | set(PUBLIC) | {"SHIM_SOURCE"})


_SHARED, _WHY = _load_shared()
if _SHARED is not None:
    _missing = [name for name in PUBLIC if not hasattr(_SHARED, name)]
    if getattr(_SHARED, "SHIM_VERSION", 0) < NEED:
        _SHARED = None
        _WHY = "公共实现过旧"
    elif _missing:
        _SHARED = None
        _WHY = "公共实现缺接口：" + ",".join(_missing)

if _SHARED is not None:
    _publish(_SHARED)
else:
    _LOG.warning("[%s] 知识库入口降级：%s", _os.path.basename(__file__), _WHY)
    SHIM_SOURCE = "fallback"

    class KnowledgeLink:  # 最小实现：接口一致，永远不可用
        def __init__(self, plugin=None, module="terminal", logger=None):
            self.plugin = plugin
            self.module = str(module or "terminal")

        def enabled(self):
            return False

        def available(self):
            return False

        def remember(self, text, **kwargs):
            return {"ok": False, "status": "fallback", "reason": _WHY}

        def search(self, query, **kwargs):
            return {"ok": False, "items": [], "text": "", "reason": _WHY}

        def stats(self):
            return {"ok": False, "reason": _WHY}

    def get_link(plugin=None, module="terminal", logger=None):
        return KnowledgeLink(plugin, module, logger)

    def remember(text, **kwargs):
        return {"ok": False, "status": "fallback", "reason": _WHY}

    def search(query, **kwargs):
        return {"ok": False, "items": [], "text": "", "reason": _WHY}

    def available(plugin=None, module="terminal"):
        return False

    def stats(plugin=None, module="terminal"):
        return {"ok": False, "reason": _WHY}

    def counters():
        return {}

    __all__ = ["SHIM_SOURCE", "KnowledgeLink", "available", "counters",
               "get_link", "remember", "search", "stats"]
'''


def main(argv) -> int:
    check = "check" in argv[1:]
    if not os.path.isdir(TARGETS[0]) and not os.path.isdir(os.path.join(PLUGINS_ROOT, TARGETS[0])):
        print("找不到插件根目录：%s" % PLUGINS_ROOT)
        return 2
    written, same = [], []
    for plugin in TARGETS:
        folder = os.path.join(PLUGINS_ROOT, plugin)
        if not os.path.isdir(folder):
            print("跳过（插件不存在）：%s" % plugin)
            continue
        path = os.path.join(folder, FILE_NAME)
        old = ""
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as handle:
                old = handle.read()
        if old == TEMPLATE:
            same.append(plugin)
            continue
        if check:
            written.append(plugin + "（不一致）")
            continue
        if old:
            backup = "%s.bak.shim.%s" % (path, time.strftime("%Y%m%d-%H%M%S"))
            with open(backup, "w", encoding="utf-8") as handle:
                handle.write(old)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(TEMPLATE)
        written.append(plugin)
    if check:
        print("需要更新：%s" % (", ".join(written) or "无"))
    else:
        print("已写入：%s；已一致：%s" % (", ".join(written) or "无", ", ".join(same) or "无"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
