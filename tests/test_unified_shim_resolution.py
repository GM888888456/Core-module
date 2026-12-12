from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "DeepSeek_Harness_Amo"
SHARED = PLUGIN / "amo_terminal"


def _load_shim(relative_path: str):
    path = PLUGIN / relative_path
    name = "unified_shim_test_" + relative_path.replace("/", "_").replace(".", "_")
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_generators_include_the_unified_terminal_directory_alias():
    generator = (SHARED / "amo_shared" / "gen_shims.py").read_text(encoding="utf-8")
    knowledge_generator = (SHARED / "tools" / "gen_knowledge_link.py").read_text(encoding="utf-8")
    assert '"amo_terminal"' in generator.split("_TERMINAL_DIRS = (", 1)[1].split(")", 1)[0]
    assert '"amo_terminal"' in knowledge_generator.split("_TERMINAL_DIRS = (", 1)[1].split(")", 1)[0]


def test_compatibility_shims_resolve_the_unified_shared_package():
    paths = (
        "amo_finance/chain.py",
        "amo_finance/config_watch.py",
        "amo_finance/knowledge_link.py",
        "amo_finance/link.py",
        "amo_terminal/chain.py",
        "amo_terminal/knowledge_link.py",
        "amo_terminal/amo_core/media_image/config_guard.py",
    )
    expected = SHARED.resolve()
    for relative_path in paths:
        module = _load_shim(relative_path)
        assert Path(module._terminal_dir()).resolve() == expected, relative_path
