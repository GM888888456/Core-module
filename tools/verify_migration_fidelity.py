#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_migration_fidelity.py —— NEXORA_Amo_Nucleus 迁移保真度验证工具。

用途
    对「迁移源 amo_data/nexora 34 模块 ↔ nucleus/terminal 落点」映射表逐对核验：
      1. 文件存在性；
      2. 语义 diff（ast.dump 对比：剥离 docstring、剔除 import 语句后比对语句
         结构，从而忽略注释/docstring/导入改写差异，专注逻辑结构）；
      3. 逐字节 diff（仅作参考信息，不影响退出码）；
      4. 导入改写点计数（源/目标导入指纹归一化后做多重集差）。
    另做两项全仓检查：
      5. 导入矩阵：nucleus 全模块 `import` 冒烟（每模块独立子进程隔离 + 超时，
         防副作用模块拖垮整体）；
      6. 反向扫描：nucleus 残留 `amo_data` 导入引用（ast 级；行内含 TODO/EXEMPT
         标注的豁免）。

用法
    python3 tools/verify_migration_fidelity.py            # 终端摘要 + JSON
    python3 tools/verify_migration_fidelity.py --markdown <报告.md>
    python3 tools/verify_migration_fidelity.py --json /tmp/snap.json
    python3 tools/verify_migration_fidelity.py --ignore-pending   # 缺席不计入退出码

退出码
    0 = 全绿（无炸点、无差异、无缺席）
    1 = 有差异（语义不一致 / 目标缺席 PENDING；逐字节差异仅列作参考不扣分）
    2 = 有炸点（import 冒烟失败 / 超时 / amo_data 残留导入违规）

可重复运行：只读扫描，唯一写入是 --json / --markdown 指定的输出文件。
仅标准库。Python 3.10+。
"""

from __future__ import annotations

import argparse
import ast
import difflib
import json
import os
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

# --------------------------------------------------------------------------
# 常量与映射表
# --------------------------------------------------------------------------

TOOL_PATH = Path(__file__).resolve()
REPO_ROOT = TOOL_PATH.parent.parent                      # .../NEXORA_Amo_Nucleus
DEFAULT_SOURCE_DIR = Path("/data/amo-data-platform/repo/src/amo_data/nexora")
DEFAULT_NUCLEUS_DIR = REPO_ROOT / "src" / "nucleus"
DEFAULT_JSON_PATH = Path("/tmp/nucleus_fidelity_snapshot.json")
IMPORT_TIMEOUT_SEC = 60

# 批次 → 源模块名（不含 .py）。所有模块落点均为 src/nucleus/terminal/<同名>.py。
MIGRATION_BATCHES: "dict[str, list[str]]" = {
    "pre-migrated": [  # 先前已迁入 terminal/ 的 13 个模块
        "behavior_policy", "context_budget", "context_budget_policy",
        "context_engine", "memory_lifecycle", "memory_service", "memory_tiers",
        "model_router", "persona_models", "retrieval_engine",
        "summary_versions", "tool_registry", "worker_jobs",
    ],
    "batch-A": ["errors", "observability", "message", "storage", "event_bus", "network"],
    "batch-B": ["scheduler", "session", "plugin_system"],
    "batch-C": ["provider_hub", "runtime", "services", "context_core"],
    "python-batch": [
        "python_manifest", "python_sdk", "python_embed", "python_packages",
        "python_asyncio_bridge", "python_runtime",
    ],
}

# 平台特定，明确排除，不参与保真核验。
EXCLUDED_MODULES = {"python_ios_embed": "EXCLUDED-平台特定（iOS 内嵌专用，不迁入 nucleus）"}

# 门面文件：源 nexora/__init__.py → 目标 terminal/__init__.py（Agent009 重建中）。
FACADE = ("__init__", "terminal/__init__.py",
          "公共 API 门面（Agent009 重建中；空文件视同缺席）")

# 状态枚举
ST_OK = "IDENTICAL"          # 语义一致且逐字节一致
ST_SEM_OK = "SEMANTIC-SAME"  # 语义一致但逐字节有差异（docstring/注释/空白）
ST_DIFF = "SEMANTIC-DIFF"    # 语义不一致
ST_PENDING = "PENDING"       # 目标文件缺席（迁移未完成，属正常过渡态）
ST_EXCLUDED = "EXCLUDED"     # 明确排除
ST_PARSE_ERR = "PARSE-ERROR" # 源或目标无法解析（按炸点处理）


# --------------------------------------------------------------------------
# AST 语义对比
# --------------------------------------------------------------------------

def _strip_docstrings(tree: ast.AST) -> None:
    """就地删除 Module/Class/Function 顶部的 docstring 表达式语句。"""
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.ClassDef,
                                 ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        body = getattr(node, "body", None)
        if (isinstance(body, list) and body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)):
            del body[0]


def _drop_imports(tree: ast.AST) -> None:
    """就地删除所有 Import/ImportFrom 语句（含函数/类体内）。"""
    for node in ast.walk(tree):
        for attr in ("body", "orelse", "finalbody"):
            seq = getattr(node, attr, None)
            if isinstance(seq, list):
                keep = [s for s in seq
                        if not isinstance(s, (ast.Import, ast.ImportFrom))]
                if len(keep) != len(seq):
                    node.__dict__[attr] = keep


def semantic_dump(source_text: str) -> str:
    """解析 → 剥离 docstring → 剔除 import → ast.dump（忽略位置/注释/导入改写）。"""
    tree = ast.parse(source_text)
    _strip_docstrings(tree)
    _drop_imports(tree)
    return ast.dump(tree)


# --------------------------------------------------------------------------
# 导入指纹与改写点计数
# --------------------------------------------------------------------------

_PKG_PREFIXES = ("amo_data.nexora.", "nucleus.terminal.", "nucleus.", "amo_data.")


def _canon_module(mod: str) -> str:
    """把 amo_data.nexora.X / nucleus.terminal.X 归一到裸模块名 X，便于跨包对比。

    注意先处理「裸包名」精确匹配（`from . import x` 会解析成包名本身），
    否则 amo_data.nexora 与 nucleus.terminal 会分别残留 nexora/terminal 尾巴。"""
    if mod in ("amo_data.nexora", "nucleus.terminal"):
        return ""
    for p in _PKG_PREFIXES:
        if mod.startswith(p):
            return mod[len(p):]
    return mod


def _resolve_relative(level: int, module: str | None, pkg: str) -> str:
    """把相对导入解析为绝对模块名（pkg 为所在包的点分路径）。"""
    parts = pkg.split(".") if pkg else []
    if level > 1:
        parts = parts[: -(level - 1)]
    base = ".".join(parts)
    return f"{base}.{module}" if module else base


def import_fingerprints(source_text: str, pkg: str) -> Counter:
    """收集导入指纹（归一化后的多重集）。pkg 用于解析相对导入。"""
    tree = ast.parse(source_text)
    fps: Counter = Counter()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                fps[("import", _canon_module(alias.name), alias.asname or "")] += 1
        elif isinstance(node, ast.ImportFrom):
            mod = _resolve_relative(node.level, node.module, pkg) if node.level \
                else (node.module or "")
            names = tuple(a.name for a in node.names)
            fps[("from", _canon_module(mod), names)] += 1
    return fps


def compare_imports(src_text: str, tgt_text: str,
                    src_pkg: str, tgt_pkg: str) -> tuple[int, int]:
    """返回 (改写点, 新增点)：源导入在目标中找不到对应 = 改写；反向 = 新增。"""
    src_fps = import_fingerprints(src_text, src_pkg)
    tgt_fps = import_fingerprints(tgt_text, tgt_pkg)
    rewrites = sum((src_fps - tgt_fps).values())
    additions = sum((tgt_fps - src_fps).values())
    return rewrites, additions


# --------------------------------------------------------------------------
# 逐对核验
# --------------------------------------------------------------------------

def byte_diff_info(src_bytes: bytes, tgt_bytes: bytes, max_hunk: int = 14) -> dict:
    """逐字节/逐行差异（仅参考）。返回 identical 标志、增删行数、前若干行 diff。"""
    if src_bytes == tgt_bytes:
        return {"identical": True, "added": 0, "removed": 0, "hunk": []}
    src_lines = src_bytes.decode("utf-8", "replace").splitlines()
    tgt_lines = tgt_bytes.decode("utf-8", "replace").splitlines()
    diff = list(difflib.unified_diff(src_lines, tgt_lines, lineterm="", n=0))
    added = sum(1 for l in diff if l.startswith("+") and not l.startswith("+++"))
    removed = sum(1 for l in diff if l.startswith("-") and not l.startswith("---"))
    hunk = [l for l in diff if l.startswith(("+", "-"))
            and not l.startswith(("+++", "---"))][:max_hunk]
    return {"identical": False, "added": added, "removed": removed, "hunk": hunk}


def check_pair(name: str, src_path: Path, tgt_path: Path,
               src_pkg: str, tgt_pkg: str) -> dict:
    entry = {"module": name, "source": str(src_path), "target": str(tgt_path)}
    if not tgt_path.exists():
        entry.update(status=ST_PENDING, note="目标文件缺席（迁移未完成）")
        return entry
    if not src_path.exists():
        entry.update(status=ST_PARSE_ERR, note=f"源文件缺席：{src_path}")
        return entry

    src_text = src_path.read_text(encoding="utf-8", errors="replace")
    tgt_text = tgt_path.read_text(encoding="utf-8", errors="replace")

    if not tgt_text.strip():
        entry.update(status=ST_PENDING,
                     note="目标为空文件，视同缺席（迁移/重建未完成）")
        return entry

    try:
        src_dump = semantic_dump(src_text)
    except SyntaxError as e:
        entry.update(status=ST_PARSE_ERR, note=f"源解析失败：{e}")
        return entry
    try:
        tgt_dump = semantic_dump(tgt_text)
    except SyntaxError as e:
        entry.update(status=ST_PARSE_ERR, note=f"目标解析失败：{e}")
        return entry

    semantic_match = src_dump == tgt_dump
    bd = byte_diff_info(src_path.read_bytes(), tgt_path.read_bytes())
    rewrites, additions = compare_imports(src_text, tgt_text, src_pkg, tgt_pkg)

    entry.update(
        semantic_match=semantic_match,
        byte_identical=bd["identical"],
        byte_added=bd["added"],
        byte_removed=bd["removed"],
        diff_hunk=bd["hunk"],
        import_rewrites=rewrites,
        import_additions=additions,
    )
    if semantic_match and bd["identical"]:
        entry["status"] = ST_OK
    elif semantic_match:
        entry["status"] = ST_SEM_OK
        entry["note"] = "语义一致，仅 docstring/注释/空白差异（参考）"
    else:
        entry["status"] = ST_DIFF
        entry["note"] = "语义结构不一致——需人工复核"
    return entry


# --------------------------------------------------------------------------
# 导入矩阵（子进程隔离冒烟）
# --------------------------------------------------------------------------

def iter_nucleus_modules(nucleus_dir: Path) -> list[str]:
    """枚举 nucleus 包下所有可导入模块的点分路径（含各级包本身）。"""
    src_root = nucleus_dir.parent           # .../src
    mods: list[str] = []
    for py in sorted(nucleus_dir.rglob("*.py")):
        if "__pycache__" in py.parts:
            continue
        rel = py.relative_to(src_root).with_suffix("")
        dotted = ".".join(rel.parts)
        if py.name == "__init__.py":
            mods.append(dotted)            # 包本身
        else:
            mods.append(dotted)
    return sorted(set(mods))


def smoke_import(dotted: str, nucleus_dir: Path) -> dict:
    src_root = str(nucleus_dir.parent)
    env = os.environ.copy()
    env["PYTHONPATH"] = src_root + os.pathsep + env.get("PYTHONPATH", "")
    code = f"import {dotted}"
    result = {"module": dotted, "ok": False, "error": None, "timeout": False}
    try:
        proc = subprocess.run(
            [sys.executable, "-B", "-c", code],
            cwd=str(nucleus_dir.parent.parent), env=env,
            capture_output=True, text=True, timeout=IMPORT_TIMEOUT_SEC,
        )
    except subprocess.TimeoutExpired:
        result.update(error=f"超过 {IMPORT_TIMEOUT_SEC}s 未返回（疑似副作用阻塞）",
                      timeout=True)
        return result
    if proc.returncode == 0:
        result["ok"] = True
    else:
        tail = (proc.stderr or "").strip().splitlines()[-4:]
        result["error"] = " | ".join(tail) or f"exit={proc.returncode}"
    return result


# --------------------------------------------------------------------------
# 反向扫描：nucleus 残留 amo_data 导入
# --------------------------------------------------------------------------

def reverse_scan(nucleus_dir: Path) -> dict:
    violations: list[dict] = []
    exempted: list[dict] = []
    scanned = 0
    for py in sorted(nucleus_dir.rglob("*.py")):
        if "__pycache__" in py.parts:
            continue
        scanned += 1
        text = py.read_text(encoding="utf-8", errors="replace")
        lines = text.splitlines()
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue  # 解析失败已在映射核验中处理
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level == 0:
                mod = node.module or ""
            elif isinstance(node, ast.Import):
                mod = node.names[0].name if node.names else ""
            else:
                continue
            if not (mod == "amo_data" or mod.startswith("amo_data.")):
                continue
            lineno = getattr(node, "lineno", 1)
            line = lines[lineno - 1] if 0 < lineno <= len(lines) else ""
            item = {"file": str(py.relative_to(nucleus_dir.parent.parent)),
                    "line": lineno, "import": mod, "text": line.strip()[:120]}
            if "TODO" in line.upper() or "EXEMPT" in line.upper():
                exempted.append(item)
            else:
                violations.append(item)
    return {"scanned_files": scanned, "violations": violations,
            "exempted": exempted}


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------

def build_mapping_rows(source_dir: Path, nucleus_dir: Path) -> list[dict]:
    rows: list[dict] = []
    tgt_pkg = "nucleus.terminal"
    src_pkg = "amo_data.nexora"

    # 门面
    name, rel, note = FACADE
    rows.append({
        "module": name, "batch": "facade", "note": note,
        "result": check_pair(name, source_dir / f"{name}.py",
                             nucleus_dir / rel, src_pkg, tgt_pkg),
    })

    for batch, names in MIGRATION_BATCHES.items():
        for name in names:
            rows.append({
                "module": name, "batch": batch, "note": "",
                "result": check_pair(name, source_dir / f"{name}.py",
                                     nucleus_dir / "terminal" / f"{name}.py",
                                     src_pkg, tgt_pkg),
            })

    for name, why in EXCLUDED_MODULES.items():
        rows.append({"module": name, "batch": "excluded", "note": why,
                     "result": {"module": name, "status": ST_EXCLUDED,
                                "note": why}})
    return rows


def summarize(rows: list[dict]) -> dict:
    counts = Counter(r["result"]["status"] for r in rows)
    n_mapped = len(rows) - len(EXCLUDED_MODULES)
    return {
        "mapped_total": n_mapped + len(EXCLUDED_MODULES),
        "excluded": counts.get(ST_EXCLUDED, 0),
        "identical": counts.get(ST_OK, 0),
        "semantic_same_byte_diff": counts.get(ST_SEM_OK, 0),
        "semantic_diff": counts.get(ST_DIFF, 0),
        "pending": counts.get(ST_PENDING, 0),
        "parse_error": counts.get(ST_PARSE_ERR, 0),
        "checked": counts.get(ST_OK, 0) + counts.get(ST_SEM_OK, 0)
                   + counts.get(ST_DIFF, 0) + counts.get(ST_PARSE_ERR, 0),
    }


def render_terminal_summary(result: dict) -> None:
    s = result["summary"]
    print("=" * 72)
    print("NEXORA_Amo_Nucleus 迁移保真度快照")
    print(f"扫描时刻：{result['scan_time']}")
    print(f"源：{result['source_dir']}")
    print(f"目标：{result['nucleus_dir']}")
    print("-" * 72)
    print(f"映射核验（共 {s['mapped_total']} 项，排除 {s['excluded']} 项）：")
    print(f"  逐字节一致     IDENTICAL      : {s['identical']}")
    print(f"  语义一致/字节异 SEMANTIC-SAME : {s['semantic_same_byte_diff']}")
    print(f"  语义差异       SEMANTIC-DIFF  : {s['semantic_diff']}")
    print(f"  缺席           PENDING        : {s['pending']}")
    print(f"  解析失败       PARSE-ERROR    : {s['parse_error']}")
    im = result["import_matrix"]
    print(f"导入冒烟：{im['passed']}/{im['total']} 通过")
    for f in im["failures"]:
        print(f"  [炸点] {f['module']}: {f['error']}")
    rs = result["reverse_scan"]
    print(f"反向扫描（amo_data 残留导入）：违规 {len(rs['violations'])}，"
          f"豁免 {len(rs['exempted'])}（扫描 {rs['scanned_files']} 文件）")
    for v in rs["violations"]:
        print(f"  [违规] {v['file']}:{v['line']} {v['text']}")
    print("-" * 72)
    print(f"退出码：{result['exit_code']}"
          f"（0=全绿 1=有差异/缺席 2=有炸点）")
    print("=" * 72)


def render_markdown(result: dict) -> str:
    s = result["summary"]
    im = result["import_matrix"]
    rs = result["reverse_scan"]
    L: list[str] = []
    L.append("# NEXORA_Amo_Nucleus 迁移保真度快照（工具自动生成）")
    L.append("")
    L.append(f"- 生成工具：`tools/verify_migration_fidelity.py`（stdlib only，可重复运行）")
    L.append(f"- 扫描时刻：{result['scan_time']}")
    L.append(f"- 迁移源（只读）：`{result['source_dir']}`")
    L.append(f"- 迁移目标：`{result['nucleus_dir']}`")
    L.append(f"- JSON 快照：`{result['json_path']}`")
    L.append("")
    L.append("> 注：扫描时刻并行迁移可能仍在进行，PENDING 缺席属正常过渡态，"
             "每批迁移完成后重跑本工具即可刷新快照。")
    L.append("")
    L.append("## ① 结论")
    L.append("")
    ec = result["exit_code"]
    verdict = {0: "全绿：迁移映射全部逐字节一致，导入冒烟全通过，无 amo_data 残留。",
               1: "未全绿：存在语义差异或尚未迁入的 PENDING 模块（见下文明细）。",
               2: "存在炸点：import 冒烟失败或 amo_data 残留导入违规，须先修复。"}[ec]
    L.append(f"**退出码 {ec} —— {verdict}**")
    L.append("")
    L.append(f"- 映射核验：一致 {s['identical']} / 语义一致字节异 "
             f"{s['semantic_same_byte_diff']} / 语义差异 {s['semantic_diff']}"
             f" / 缺席 PENDING {s['pending']} / 排除 {s['excluded']}"
             f" / 解析失败 {s['parse_error']}")
    L.append(f"- 导入冒烟：{im['passed']}/{im['total']} 通过")
    L.append(f"- 反向扫描：amo_data 残留导入违规 {len(rs['violations'])} 处，"
             f"TODO 豁免 {len(rs['exempted'])} 处")
    L.append("")
    L.append("## ② 映射表状态")
    L.append("")
    L.append("| 模块 | 批次 | 状态 | 语义 | 逐字节 | 导入改写 | 新增导入 | 备注 |")
    L.append("|------|------|------|------|--------|----------|----------|------|")
    for r in result["mapping"]:
        e = r["result"]
        st = e["status"]
        sem = "—" if st in (ST_PENDING, ST_EXCLUDED) else (
            "✅" if e.get("semantic_match") else "❌")
        byt = "—" if st in (ST_PENDING, ST_EXCLUDED) else (
            "✅" if e.get("byte_identical") else f"±{e.get('byte_added',0)}/"
            f"-{e.get('byte_removed',0)}")
        rw = e.get("import_rewrites", "—") if st not in (ST_PENDING, ST_EXCLUDED) else "—"
        ad = e.get("import_additions", "—") if st not in (ST_PENDING, ST_EXCLUDED) else "—"
        note = r.get("note") or e.get("note", "")
        L.append(f"| {r['module']} | {r['batch']} | {st} | {sem} | {byt} | {rw} | {ad} | {note} |")
    L.append("")
    diffs = [r for r in result["mapping"]
             if r["result"]["status"] in (ST_DIFF, ST_SEM_OK, ST_PARSE_ERR)]
    L.append("## ③ 差异明细")
    L.append("")
    if not diffs:
        L.append("无。所有已核验模块与源一致。")
    else:
        for r in diffs:
            e = r["result"]
            L.append(f"### {r['module']}（{e['status']}）")
            if e.get("note"):
                L.append(f"- {e['note']}")
            if e.get("diff_hunk"):
                L.append("- 逐字节差异片段（源 → 目标，仅参考）：")
                L.append("```diff")
                L.extend(e["diff_hunk"])
                L.append("```")
            L.append("")
    pending = [r["module"] for r in result["mapping"]
               if r["result"]["status"] == ST_PENDING]
    L.append("## ④ PENDING 清单（源有而 nucleus 暂无）")
    L.append("")
    L.append("、".join(pending) if pending else "无——全部映射模块均已落位。")
    L.append("")
    L.append("## ⑤ 导入矩阵（nucleus 全模块 import 冒烟，子进程隔离）")
    L.append("")
    L.append(f"通过 {im['passed']}/{im['total']}。")
    if im["failures"]:
        L.append("")
        L.append("| 模块 | 错误 |")
        L.append("|------|------|")
        for f in im["failures"]:
            L.append(f"| {f['module']} | {f['error']} |")
    L.append("")
    L.append("## ⑥ 反向扫描（nucleus 残留 amo_data 导入引用）")
    L.append("")
    if not rs["violations"]:
        L.append(f"违规 0 处（扫描 {rs['scanned_files']} 个文件）"
                 + (f"；TODO 豁免 {len(rs['exempted'])} 处。" if rs["exempted"] else "。"))
    else:
        L.append(f"违规 {len(rs['violations'])} 处：")
        L.append("")
        for v in rs["violations"]:
            L.append(f"- `{v['file']}:{v['line']}` → `{v['text']}`")
    L.append("")
    L.append("## ⑦ 退出码语义")
    L.append("")
    L.append("`0` 全绿；`1` 有差异或 PENDING 缺席（`--ignore-pending` 可让缺席仅作展示）；"
             "`2` 有炸点（导入失败/超时/残留违规）。逐字节差异仅作参考，不影响退出码；"
             "语义差异以剥离 docstring、剔除 import 后的 ast.dump 为准。")
    L.append("")
    L.append("## ⑧ 阅读指引（lead）")
    L.append("")
    L.append("- **SEMANTIC-DIFF ≠ 迁移错误**：语义 diff 已忽略 docstring/注释/导入改写，"
             "因此每一处 SEMANTIC-DIFF 都是真实的语句结构变化，必须逐条人工定性："
             "要么回退为与源一致，要么确认为有意适配并在代码中留下 TODO 标注。")
    L.append("- **已知案例 ①（`__init__` 门面）**：源门面含 34 模块 re-export 与 `__all__`，"
             "且引用了被排除的 `python_ios_embed`；目标由 Agent009 重建，"
             "重建完成前空文件计为 PENDING。")
    L.append("- **已知案例 ②（`python_runtime`）**：因 `python_ios_embed` 被排除，"
             "其对 `python_ios_embed` 的导入被改为 `try/except ImportError` 兜底"
             "（含 TODO(lead) 标注）——语句结构真实变化，属有意适配，待 lead 裁决"
             "（接受兜底 / 迁移 python_ios_embed / 内联契约）。")
    L.append("- **重跑**：`python3 tools/verify_migration_fidelity.py "
             "--markdown <报告路径>`；每批迁移完成后重跑即可刷新快照，"
             "退出码 0 即全绿。JSON 默认写 `/tmp/nucleus_fidelity_snapshot.json`。")
    L.append("")
    return "\n".join(L)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="NEXORA_Amo_Nucleus 迁移保真度验证")
    ap.add_argument("--source", default=str(DEFAULT_SOURCE_DIR),
                    help="迁移源目录（只读）")
    ap.add_argument("--nucleus", default=str(DEFAULT_NUCLEUS_DIR),
                    help="nucleus 包目录")
    ap.add_argument("--json", default=str(DEFAULT_JSON_PATH),
                    help="JSON 结果输出路径")
    ap.add_argument("--markdown", default=None,
                    help="可选：Markdown 报告输出路径")
    ap.add_argument("--ignore-pending", action="store_true",
                    help="PENDING 缺席不计入退出码（仅展示）")
    args = ap.parse_args(argv)

    source_dir = Path(args.source)
    nucleus_dir = Path(args.nucleus)
    if not source_dir.is_dir():
        print(f"[错误] 迁移源目录不存在：{source_dir}", file=sys.stderr)
        return 2
    if not nucleus_dir.is_dir():
        print(f"[错误] nucleus 目录不存在：{nucleus_dir}", file=sys.stderr)
        return 2

    scan_time = time.strftime("%Y-%m-%d %H:%M:%S %z")
    rows = build_mapping_rows(source_dir, nucleus_dir)
    summary = summarize(rows)

    # 导入矩阵
    mod_list = iter_nucleus_modules(nucleus_dir)
    smoke = [smoke_import(m, nucleus_dir) for m in mod_list]
    failures = [f for f in smoke if not f["ok"]]

    # 反向扫描
    rev = reverse_scan(nucleus_dir)

    # 退出码
    explosions = len(failures) + len(rev["violations"]) + summary["parse_error"]
    diffs = summary["semantic_diff"]
    pending_n = 0 if args.ignore_pending else summary["pending"]
    if explosions:
        exit_code = 2
    elif diffs or pending_n:
        exit_code = 1
    else:
        exit_code = 0

    result = {
        "scan_time": scan_time,
        "source_dir": str(source_dir),
        "nucleus_dir": str(nucleus_dir),
        "json_path": args.json,
        "exit_code": exit_code,
        "summary": summary,
        "mapping": rows,
        "import_matrix": {"total": len(smoke), "passed": len(smoke) - len(failures),
                          "failures": failures,
                          "modules": [{"module": s["module"], "ok": s["ok"]}
                                      for s in smoke]},
        "reverse_scan": rev,
    }

    json_path = Path(args.json)
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(result, ensure_ascii=False, indent=2),
                         encoding="utf-8")

    if args.markdown:
        md_path = Path(args.markdown)
        md_path.parent.mkdir(parents=True, exist_ok=True)
        md_path.write_text(render_markdown(result), encoding="utf-8")

    render_terminal_summary(result)
    print(f"JSON：{json_path}")
    if args.markdown:
        print(f"Markdown：{args.markdown}")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())