#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生图演示 runbook（最终演示用）：单次受控生图＋四条判定。

背景（2026-12-06 定稿口径）：无眼镜定稿（character_reference.png 三视图）＋
锁脸＋锁身材（155cm 六头身）＋ lockv2 发型/衣物可变 ＋ 当日着装读 life-sim
（Agent 10 统一接口 ``state.get_today_outfit()``，经
``consistency.outfit_from_state`` 读取，没就位 fail-open）。

本脚本**不调生图 API**；单次触发由人手发消息完成。按顺序：

  0) 预检（不出图）：
       python3 tools/amo_visual_e2e.py --pre
  1) 单次受控触发：bot 重启后，私聊发**一条**带触发词的消息（如「拍张自拍」）。
     日志应出现两行：
       [amo_image] outfit source=life …      ← 当日着装应用（schedule/daily＝fail-open）
       [amo_image] 图生图 …（无「文生图没通过（没有母参考图）」）
  2) 判定（图＝聊天里那张，或 media_image/photo_cache/self_photos/ 最新一张）：
       python3 tools/amo_visual_e2e.py --post <图路径> [--prompt '<日志里的提示词>']
       python3 tools/amo_visual_e2e.py --post --latest   # 自动取最新归档图
       （可选）--expect-outfit '<当日着装>' 硬校验当日着装应用

四条判定标准：
  ① 脸/身材锁定一致：提示词锁句齐（母图/155cm/六头身/禁换脸）＋ face_lock
     glasses=false ＋ 母图解析到 character_reference.png；像素层靠母图 img2img
     承担（无人脸模型，不做姿态估计）；
  ② 发型/衣物变化：与上一张归档图的【发型】【服装】块比对，相同→WARN
     （同日 life 着装没换属正常），不同→PASS；
  ③ 当日着装应用：--expect-outfit 给了就硬校验【服装】块；没给则打印当前值，
     人眼对照日志 outfit source= 行；
  ④ 无眼镜：眼 band 像素启发式「无眼镜痕迹」＝PASS；「疑似被画出眼镜」
     ＝需人眼复核（WARN，不当硬 FAIL，防头发遮眼误判）。

退出码：0＝没有硬 FAIL；1＝有硬 FAIL；2＝参数/环境错误。
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TOOLS = HERE
MEDIA = os.path.join(ROOT, "amo_core", "media_image")


def load(alias: str, path: str):
    spec = importlib.util.spec_from_file_location(alias, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[alias] = module
    spec.loader.exec_module(module)
    return module


TOOL = load("e2e_check", os.path.join(TOOLS, "amo_visual_check.py"))
SF = load("e2e_self_face", os.path.join(MEDIA, "self_face.py"))
CONS = load("e2e_consistency", os.path.join(MEDIA, "consistency.py"))

DATA_ROOT = TOOL.DEFAULT_DATA_ROOT
PHOTO_DIR = os.path.join(DATA_ROOT, "media_image", "photo_cache", "self_photos")

PASS, WARN, FAIL = "PASS", "WARN", "FAIL"


def _rows(path: str) -> list:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle) or {}
        rows = data.get("photos") if isinstance(data, dict) else data
        return [row for row in (rows or []) if isinstance(row, dict)]
    except Exception:
        return []


def _block(text: str, label: str) -> str:
    match = re.search(r"【%s】([^\n]*)" % label, str(text or ""))
    return match.group(1).strip() if match else ""


def latest_photo() -> str:
    rows = _rows(os.path.join(PHOTO_DIR, "index.json"))
    if not rows:
        return ""
    return os.path.join(PHOTO_DIR, str(rows[-1].get("file") or ""))


def cmd_pre(report_lines: list) -> int:
    report = TOOL.Report()
    TOOL.audit_text(report)
    TOOL.audit_state(DATA_ROOT, report)
    for level, label, detail in report:
        report_lines.append("[%s] %s%s" % (level, label,
                                           ("：" + detail) if detail else ""))
    # Agent 10 当日着装接口就位情况（outfit_day 模块在＝get_today_outfit 生效）
    outfit_day = os.path.join(ROOT, "amo_core", "outfit_day.py")
    if os.path.isfile(outfit_day):
        report_lines.append("[ ok ] Agent 10 outfit_day 已就位：get_today_outfit 生效")
    else:
        report_lines.append(
            "[warn] Agent 10 outfit_day 未就位：get_today_outfit 现返回空 dict，"
            "生图 fail-open 回日程/默认着装（e2e 可先跑，判定③看 source=schedule/daily）")
    hard_fail = bool(report.fails())
    report_lines.append("— 预检：%d FAIL / %d WARN" % (len(report.fails()), len(report.warns())))
    return 1 if hard_fail else 0


def cmd_post(image: str, prompt: str, expect_outfit: str, report_lines: list) -> int:
    if not image or not os.path.isfile(image):
        report_lines.append("[FAIL] 出图路径无效：%r" % image)
        return 2
    try:
        with open(image, "rb") as handle:
            raw = handle.read()
    except Exception as exc:
        report_lines.append("[FAIL] 出图不可读：%s" % exc)
        return 2

    report = TOOL.Report()
    TOOL.photo_audit(raw, report)
    TOOL.prompt_audit(prompt, report)
    for level, label, detail in report:
        report_lines.append("[%s] %s%s" % (level, label,
                                           ("：" + detail) if detail else ""))

    hard_fail = bool(report.fails())

    # ① 脸/身材锁定一致：锁句＋状态层
    lock_ok = not any(label.endswith(("锁定特征", "防漂移项")) and level == FAIL
                      for level, label, _ in report)
    report_lines.append("[%s] 判定① 脸/身材锁定：锁句齐＋母图/face_lock 状态过＝%s"
                        % (PASS if lock_ok and not report.fails() else WARN,
                           "一致（母图 img2img 承担像素级脸/身材）"
                           if lock_ok else "锁句有缺，看上面 FAIL"))

    # ② 发型/衣物变化：与上一张归档图比对
    rows = _rows(os.path.join(PHOTO_DIR, "index.json"))
    current_hair = _block(prompt, "发型")
    current_outfit = _block(prompt, "服装")
    if len(rows) >= 2:
        prev_prompt = str(rows[-2].get("prompt") or "")
        prev_hair, prev_outfit = _block(prev_prompt, "发型"), _block(prev_prompt, "服装")
        changed = (current_hair != prev_hair) or (current_outfit != prev_outfit)
        report_lines.append("[%s] 判定② 发型/衣物变化：%s（vs 上一张 %s）"
                            % (PASS if changed else WARN,
                               "有变化" if changed else "与上一张相同（同日 life 着装没换属正常）",
                               rows[-2].get("date") or "?"))
    else:
        report_lines.append("[WARN] 判定② 发型/衣物变化：归档不足两张，无从比对")

    # ③ 当日着装应用
    if expect_outfit:
        applied = bool(current_outfit) and expect_outfit in current_outfit
        report_lines.append("[%s] 判定③ 当日着装应用：%s（期望包含 %r）"
                            % (PASS if applied else FAIL,
                               "已应用" if applied else "未应用/不匹配", expect_outfit))
        if not applied:
            hard_fail = True
    else:
        report_lines.append(
            "[WARN] 判定③ 当日着装应用：未传 --expect-outfit；当前【服装】＝%r，"
            "请对照日志 [amo_image] outfit source= 行（source=life 才是应用了 life-sim）"
            % current_outfit)

    # ④ 无眼镜
    glasses_warn = any("疑似被画出眼镜" in label for level, label, _ in report
                       if level == WARN)
    report_lines.append("[%s] 判定④ 无眼镜：%s"
                        % (WARN if glasses_warn else PASS,
                           "眼 band 疑似有眼镜，人眼复核（防头发遮眼误判）"
                           if glasses_warn else "眼 band 无眼镜痕迹，符合无眼镜定稿"))

    report_lines.append("— 判定完成：%s" % ("有硬 FAIL" if hard_fail else "无硬 FAIL"))
    return 1 if hard_fail else 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="生图演示 runbook（单次受控＋四条判定）")
    parser.add_argument("--pre", action="store_true", help="预检：状态层＋outfit 接口就位")
    parser.add_argument("--post", nargs="?", const="__latest__", default="",
                        help="判定一张出图（路径；缺省自动取最新归档）")
    parser.add_argument("--latest", action="store_true", help="配合 --post 取最新归档图")
    parser.add_argument("--prompt", default="", help="本次出图实际用的提示词")
    parser.add_argument("--expect-outfit", default="", help="硬校验当日着装包含该串")
    args = parser.parse_args(argv)

    lines: list = []
    code = 2
    if args.pre:
        code = cmd_pre(lines)
    elif args.post != "" or args.latest:
        image = latest_photo() if (args.latest or args.post == "__latest__") else args.post
        code = cmd_post(image, args.prompt, args.expect_outfit, lines)
    else:
        parser.print_help()
        return 0
    print("\n".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main())