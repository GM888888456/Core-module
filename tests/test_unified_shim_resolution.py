from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "DeepSeek_Harness_Amo"
SHARED = PLUGIN / "amo_terminal"


def _load_shim(path: Path):
    relative = path.relative_to(PLUGIN).as_posix()
    name = "unified_shim_test_" + relative.replace("/", "_").replace(".", "_")
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module, relative


def test_generators_include_the_unified_terminal_directory_alias():
    generator = (SHARED / "amo_shared" / "gen_shims.py").read_text(encoding="utf-8")
    knowledge_generator = (SHARED / "tools" / "gen_knowledge_link.py").read_text(encoding="utf-8")
    assert '"amo_terminal"' in generator.split("_TERMINAL_DIRS = (", 1)[1].split(")", 1)[0]
    assert '"amo_terminal"' in knowledge_generator.split("_TERMINAL_DIRS = (", 1)[1].split(")", 1)[0]


def test_all_compatibility_shims_load_the_unified_shared_implementation():
    names = ("chain.py", "link.py", "config_guard.py", "config_watch.py", "knowledge_link.py")
    paths = sorted(
        path for name in names for path in PLUGIN.rglob(name)
        if "amo_shared" not in path.parts and path.stat().st_size > 100
    )
    assert paths, "no compatibility shims discovered"
    expected = SHARED.resolve()
    for path in paths:
        module, relative = _load_shim(path)
        assert Path(module._terminal_dir()).resolve() == expected, relative
        assert getattr(module, "SHIM_SOURCE", None) == "shared", relative
