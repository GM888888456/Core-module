# -*- coding: utf-8 -*-
"""plugin_system.py 回归测试——_resolve_entry_path 修复（2026-12-08，Agent008 实测复现）。

原 bug：manifest 显式写 ``"entry": "main.py"`` 时，_import_entry 的
``Path(entry).exists()`` 按 CWD 解析而非插件目录 → 回退 import_module
又因带 .py 后缀失败。修复：相对 entry 优先按 manifest.source_path 解析；
绝对路径直接用；模块名 entry 保留 import_module 回退。
"""
from __future__ import annotations

from pathlib import Path

from nucleus.terminal.plugin_system import (
    PluginHost,
    PluginInfo,
    PluginManifest,
    _resolve_entry_path,
)


def test_relative_entry_resolves_against_source_path(tmp_path):
    (tmp_path / "main.py").write_text("VALUE = 42\n", encoding="utf-8")
    m = PluginManifest(plugin_id="p-rel", entry="main.py", source_path=str(tmp_path))

    resolved = _resolve_entry_path(m)
    assert resolved == tmp_path / "main.py"
    assert resolved.exists()

    module = PluginHost._import_entry(object(), PluginInfo(manifest=m))
    assert module.VALUE == 42


def test_module_name_entry_falls_back_to_import_module(tmp_path):
    """模块名 entry（非文件路径）保留 import_module 回退路径。"""
    m = PluginManifest(plugin_id="p-mod", entry="json", source_path=str(tmp_path))

    resolved = _resolve_entry_path(m)
    assert not resolved.exists()  # source_path 下无此文件 → CWD 回退（不存在）

    module = PluginHost._import_entry(object(), PluginInfo(manifest=m))
    assert module.__name__ == "json"


def test_absolute_entry_used_as_is(tmp_path):
    entry = tmp_path / "abs_entry.py"
    entry.write_text("X = 1\n", encoding="utf-8")
    m = PluginManifest(plugin_id="p-abs", entry=str(entry),
                       source_path=str(tmp_path / "nonexistent"))
    assert _resolve_entry_path(m) == entry


def test_source_path_miss_falls_back_to_cwd_relative(tmp_path):
    """source_path 下不存在时回退 CWD 相对（保持旧行为，不炸）。"""
    m = PluginManifest(plugin_id="p-miss", entry="ghost.py",
                       source_path=str(tmp_path / "no-such-dir"))
    resolved = _resolve_entry_path(m)
    assert resolved == Path("ghost.py")
    assert not resolved.exists()


def test_empty_entry_returns_none():
    assert _resolve_entry_path(PluginManifest(plugin_id="p-empty", entry="")) is None