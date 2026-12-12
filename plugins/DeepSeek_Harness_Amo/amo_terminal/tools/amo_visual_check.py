#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""视觉身份一致性验证：生出来的图还是不是「她」。

背景：这台机器不上人脸识别模型（3.8G 内存，见 self_face.py 的取舍），
所以用三层轻量信号交叉验证，全部只读、不碰生产库、不消耗生图 API：

1. **文本锁层（硬校验）**：IDENTITY_LOCK / FACE_LOCK / LOCKED_APPEARANCE /
   CONSISTENCY_NEGATIVE 必须带着定稿特征——155cm 六头身、黑长直＋空气刘海、
   不戴眼镜、禁换脸 / 禁身材走样。少一句＝锁被改丢了，直接 FAIL。
2. **状态层（硬校验）**：母图必须解析到 character_reference.png（2026-12-06 定稿
   三视图）；旧 ref_body.png 必须已隔离；face_lock.json 必须已是新角色态
   （glasses=false）；engine 的 /images/edits 图生图通路必须还在（母图真的会被
   当参考条件发出去，而不是静默回落文生图）。
3. **像素层（PIL 启发式）**：
   - 三视图并排检测：整图里出现 ≥2 条竖直近纯白隔断列 ＝ 模型照抄了母图版式，
     生活照出成三视图＝FAIL；
   - ``--sheet``：自检 character_reference.png 本身是三视图（≥2 隔断）且带
     黑长直＋粉格裙配色；
   - 单张照配色画像（黑发暗色、白水手服白、粉格裙粉、肤色）与「眼 band 暗色
     双横带」眼镜疑似：**只 WARN 不 FAIL**——光线/背景干扰太大，不能当硬标准。
   - 身材比例（155cm 六头身）不做像素姿态估计：它靠文本锁＋母图 img2img 承担，
     像素层验的是配色与版式。

跑法：

    python3 tools/amo_visual_check.py --steps            # 重启后实触发生图的验证步骤
    python3 tools/amo_visual_check.py --state-only       # 只跑文本锁层＋状态层
    python3 tools/amo_visual_check.py --sheet            # 自检母图三视图结构
    python3 tools/amo_visual_check.py <出图路径> [--prompt 文本] [--json]

退出码：0＝没有 FAIL（允许 WARN）；1＝有 FAIL；2＝参数/环境错误。
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
MEDIA = os.path.join(ROOT, "amo_core", "media_image")

#: 数据根目录环境感知：bot 容器里是 /AstrBot/data（宿主 /data/astrbot  bind 进去），
#: 宿主上是 /data/astrbot。哪个存在（带 media_image）用哪个，测试两边都能跑。
def resolve_data_root() -> str:
    host = "/data/astrbot/plugin_data/DeepSeek_Harness_Amo_Terminal"
    container = "/AstrBot/data/plugin_data/DeepSeek_Harness_Amo_Terminal"
    for cand in (host, container):
        if os.path.isdir(os.path.join(cand, "media_image")):
            return cand
    return host if os.path.isdir("/data/astrbot") else container


DEFAULT_DATA_ROOT = resolve_data_root()

#: 母图文件名优先级，与 self_face.reference_path 保持一致（无眼镜定稿）
REFERENCE_NAMES = ("character_reference.png", "ref_body.png")

#: 已退役的眼镜锚：存在活跃同名文件＝没退役干净
RETIRED_GLASSES_ANCHOR = "character_reference_glasses.png"

#: 定稿特征标记：(所属常量模块, 常量名, 必须包含的子串…)
#: 2026-12-06 lockv2：锁定项只有脸/眼镜/身材比例；发型/衣物是可变项
#: （默认基线在 self_face.SIGNATURE_LOOK），锁句里不该再出现发型/服装词。
TEXT_MARKERS = (
    ("self_face", "LOCKED_APPEARANCE",
     ("155cm", "六头身", "不戴眼镜")),
    ("photo_prompt", "IDENTITY_LOCK",
     ("母图", "155cm", "六头身", "禁止换脸", "不戴眼镜")),
    ("consistency", "FACE_LOCK",
     ("母图", "155cm", "六头身", "禁止换脸", "不戴眼镜")),
)

#: 可变项基线：发型/衣物没安排时的默认值（不锁，但必须存在兜底）
VARIABLE_MARKERS = ("self_face", "SIGNATURE_LOOK",
                    ("黑长直", "空气刘海", "水手服", "格纹百褶裙", "乐福鞋"))

#: 锁定项里不该再出现的可变项词（出现＝锁没拆干净）
VARIABLE_LEAK_WORDS = ("黑长直", "水手服", "格纹")

#: 负面词里不该再锁发型/衣物的条目（lockv2 移除项）
NEGATIVE_LEAK_WORDS = ("different hairstyle", "different outfit",
                       "different fabric pattern")

#: 负面词里必须有的防漂移项（2026-12-06 眼镜回退：禁「画出眼镜」，无变形锁定组）
NEGATIVE_MARKERS = ("glasses", "换脸", "身材走样", "elongated legs", "different face")

FAIL, WARN, OK = "FAIL", "WARN", "OK"


def load_media(name: str):
    """按文件路径加载 media_image 下的纯模块（不经过包 __init__，避开 astrbot 依赖）。"""
    spec = importlib.util.spec_from_file_location(
        "amo_visual_check_" + name, os.path.join(MEDIA, name + ".py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class Report(list):
    """(level, label, detail) 列表；FAIL/WARN/OK 三档。"""

    def add(self, level, label, detail=""):
        self.append((level, label, detail))
        return self

    def fails(self):
        return [row for row in self if row[0] == FAIL]

    def warns(self):
        return [row for row in self if row[0] == WARN]

    def dump(self):
        for level, label, detail in self:
            mark = {"FAIL": "[FAIL]", "WARN": "[warn]", "OK": "[ ok ]"}[level]
            print("%s %s%s" % (mark, label, ("： " + detail) if detail else ""))
        print("— 结论：%d FAIL / %d WARN / %d OK"
              % (len(self.fails()), len(self.warns()),
                 len([r for r in self if r[0] == OK])))
        return not self.fails()


# ------------------------------------------------------------------ 文本锁层

def audit_text(report: Report) -> None:
    for module_name, const_name, markers in TEXT_MARKERS:
        try:
            value = str(getattr(load_media(module_name), const_name, ""))
        except Exception as exc:  # pragma: no cover
            report.add(FAIL, "%s.%s 加载失败" % (module_name, const_name), str(exc))
            continue
        missing = [word for word in markers if word not in value]
        report.add(FAIL if missing else OK,
                   "%s.%s 锁定特征" % (module_name, const_name),
                   "缺：%s" % "、".join(missing) if missing else "全部命中")
    # 睡眠锁不能再写「眼镜摘掉」（新角色本来就没有眼镜）
    try:
        sleep_lock = str(load_media("photo_prompt").SLEEP_IDENTITY_LOCK)
    except Exception as exc:  # pragma: no cover
        sleep_lock = ""
        report.add(FAIL, "SLEEP_IDENTITY_LOCK 加载失败", str(exc))
    if sleep_lock:
        bad = "眼镜摘掉" in sleep_lock
        report.add(FAIL if bad else OK, "SLEEP_IDENTITY_LOCK 无旧眼镜残留",
                   "仍写「眼镜摘掉」" if bad else "已清理")
    # 负面词：必须是纯字符串（tuple 会把 repr 泄漏进请求），且带防漂移项
    try:
        negative = load_media("consistency").CONSISTENCY_NEGATIVE
    except Exception as exc:  # pragma: no cover
        negative = None
        report.add(FAIL, "CONSISTENCY_NEGATIVE 加载失败", str(exc))
    if negative is not None:
        if not isinstance(negative, str):
            report.add(FAIL, "CONSISTENCY_NEGATIVE 是纯字符串", type(negative).__name__)
        else:
            missing = [word for word in NEGATIVE_MARKERS if word not in negative]
            report.add(FAIL if missing else OK, "CONSISTENCY_NEGATIVE 防漂移项",
                       "缺：%s" % "、".join(missing) if missing else "全部命中")
            leaked = [word for word in NEGATIVE_LEAK_WORDS if word in negative]
            report.add(FAIL if leaked else OK, "CONSISTENCY_NEGATIVE 不锁发型/衣物",
                       "仍锁：%s" % "、".join(leaked) if leaked else "已移除")
    # lockv2：可变项基线必须在（发型/衣物 fail-open 默认值）
    try:
        signature = str(load_media("self_face").SIGNATURE_LOOK)
    except Exception:  # pragma: no cover
        signature = ""
    missing = [word for word in VARIABLE_MARKERS[2] if word not in signature] \
        if signature else list(VARIABLE_MARKERS[2])
    report.add(FAIL if missing else OK, "可变项基线 SIGNATURE_LOOK",
               "缺：%s" % "、".join(missing) if missing else "全部命中")
    # lockv2：锁定句里不该残留发型/服装词（锁没拆干净＝发型衣物又被锁死）
    for module_name, const_name, _markers in TEXT_MARKERS:
        try:
            value = str(getattr(load_media(module_name), const_name))
        except Exception:  # pragma: no cover
            continue
        leaked = [word for word in VARIABLE_LEAK_WORDS if word in value]
        report.add(FAIL if leaked else OK,
                   "%s.%s 不锁发型/衣物" % (module_name, const_name),
                   "残留：%s" % "、".join(leaked) if leaked else "干净")


# ------------------------------------------------------------------ 状态层

def reference_path(data_root: str) -> str:
    media_dir = os.path.join(data_root, "media_image")
    for root in (data_root, media_dir):
        for name in REFERENCE_NAMES:
            path = os.path.join(root, name)
            if os.path.isfile(path):
                return path
    return ""


def audit_state(data_root: str, report: Report) -> None:
    ref = reference_path(data_root)
    base = os.path.basename(ref) if ref else ""
    if base != "character_reference.png":
        report.add(FAIL, "母图解析到 character_reference.png（无眼镜定稿）",
                   ref or "一个候选都没找到")
        return
    report.add(OK, "母图解析到 character_reference.png（无眼镜定稿）", ref)
    # 2026-12-06 眼镜回退：带眼镜锚必须退役（改名隔离），不能还在兜底链里
    if os.path.isfile(os.path.join(data_root, RETIRED_GLASSES_ANCHOR)):
        report.add(FAIL, "眼镜锚已退役",
                   RETIRED_GLASSES_ANCHOR + " 仍是活跃文件，没改名隔离")
    else:
        report.add(OK, "眼镜锚已退役", "无活跃 character_reference_glasses.png")
    raw = b""
    try:
        with open(ref, "rb") as handle:
            raw = handle.read()
    except Exception as exc:
        report.add(FAIL, "母图可读", str(exc))
    if raw:
        digest = hashlib.sha256(raw).hexdigest()
        report.add(OK, "母图 sha256", digest[:16] + "… (%d bytes)" % len(raw))
    media_dir = os.path.join(data_root, "media_image")
    # 旧母图（戴眼镜的另一张脸）必须隔离，不能还在兜底链里
    if os.path.isfile(os.path.join(media_dir, "ref_body.png")):
        report.add(FAIL, "旧 ref_body.png 已隔离", "仍在媒体目录里会被兜底命中")
    else:
        report.add(OK, "旧 ref_body.png 已隔离", "媒体目录无活跃 ref_body.png")
    retired = [name for name in os.listdir(media_dir)
               if name.startswith("ref_body.png") and ".bak.agent9." in name] \
        if os.path.isdir(media_dir) else []
    report.add(OK if retired else WARN, "旧母图有备份",
               retired[0] if retired else "没找到 .bak.agent9 备份")
    # face_lock.json 必须已是新角色态
    lock_path = os.path.join(media_dir, "face_lock.json")
    try:
        with open(lock_path, "r", encoding="utf-8") as handle:
            lock = json.load(handle) or {}
    except Exception as exc:
        lock = {}
        report.add(FAIL, "face_lock.json 可读", str(exc))
    if lock:
        # 2026-12-06 眼镜回退：角色无眼镜定稿，face_lock 记 glasses=false
        if lock.get("glasses") is False:
            report.add(OK, "face_lock glasses=false（无眼镜定稿）", "")
        else:
            report.add(FAIL, "face_lock glasses=false（无眼镜定稿）", repr(lock.get("glasses")))
        hair = str(lock.get("hairstyle") or "")
        if "黑长直" in hair and "刘海" in hair:
            report.add(OK, "face_lock 发型为新角色", hair)
        else:
            report.add(FAIL, "face_lock 发型为新角色", hair or "空")
        try:
            locked = str(load_media("self_face").LOCKED_APPEARANCE)
        except Exception:
            locked = ""
        if locked and str(lock.get("appearance") or "") == locked:
            report.add(OK, "face_lock 外观＝LOCKED_APPEARANCE", "同源")
        elif locked:
            report.add(WARN, "face_lock 外观＝LOCKED_APPEARANCE",
                       "与锁定文本不同源")
    # 图生图通路：engine 必须仍走 /images/edits 并把母图当 multipart image 发出去
    engine_src = ""
    try:
        with open(os.path.join(MEDIA, "engine.py"), "r", encoding="utf-8") as handle:
            engine_src = handle.read()
    except Exception:
        engine_src = ""
    wired = ("/images/edits" in engine_src) and ('filename="ref.png"' in engine_src)
    report.add(OK if wired else FAIL, "engine 图生图通路在线",
               "/images/edits + multipart image" if wired else "没找到 edits 通路")


# ------------------------------------------------------------------ 像素层

def _pixels(raw: bytes):
    try:
        from PIL import Image
        import io
        with Image.open(io.BytesIO(raw)) as img:
            return img.convert("RGB")
    except Exception:
        return None


def _ratios(img, box):
    """box=(x0,y0,x1,y1) 比例坐标 → (暗色比, 粉色比, 白色比, 肤色比)。"""
    width, height = img.size
    x0, y0, x1, y1 = [int(v * n) for v, n in
                      zip(box, (width, height, width, height))]
    crop = img.crop((x0, y0, max(x0 + 1, x1), max(y0 + 1, y1)))
    data = list(crop.getdata())
    total = float(len(data) or 1)
    dark = pink = white = skin = 0
    for r, g, b in data:
        if max(r, g, b) < 90:
            dark += 1
        if r > 180 and (r - g) > 30 and (r - b) > 18 and g > 100:
            pink += 1
        if min(r, g, b) > 200 and (max(r, g, b) - min(r, g, b)) < 30:
            white += 1
        if r > 170 and (r - g) > 12 and (g - b) > 4:
            skin += 1
    return dark / total, pink / total, white / total, skin / total


def panel_separators(img):
    """竖直近纯白隔断列的条数（三视图版式 ≥2 条）。"""
    width, height = img.size
    small = img.resize((min(width, 240), min(height, 240)))
    cols = []
    for x in range(small.size[0]):
        column = [small.getpixel((x, y)) for y in range(small.size[1])]
        near_white = sum(1 for r, g, b in column
                         if min(r, g, b) > 235 and max(r, g, b) - min(r, g, b) < 18)
        cols.append(near_white / float(len(column) or 1))
    bands = 0
    run = 0
    for ratio in cols:
        if ratio > 0.97:
            run += 1
        else:
            if run >= max(2, int(small.size[0] * 0.02)):
                bands += 1
            run = 0
    if run >= max(2, int(small.size[0] * 0.02)):
        bands += 1
    # 图最左/最右的留白边不算隔断
    edges = 0
    if cols and cols[0] > 0.97:
        edges += 1
    if cols and cols[-1] > 0.97:
        edges += 1
    return max(0, bands - edges)


def sheet_audit(raw: bytes, report: Report) -> None:
    img = _pixels(raw)
    if img is None:
        report.add(FAIL, "母图可解码", "PIL 打不开或没装 PIL")
        return
    separators = panel_separators(img)
    dark, pink, white, skin = _ratios(img, (0.0, 0.0, 1.0, 1.0))
    report.add(OK if separators >= 2 else FAIL, "母图是三视图版式",
               "隔断列 %d 条" % separators)
    report.add(OK if dark > 0.05 else FAIL, "母图带黑长直暗色", "暗色比 %.2f" % dark)
    report.add(OK if pink > 0.02 else WARN, "母图带粉格裙配色", "粉色比 %.2f" % pink)


def photo_audit(raw: bytes, report: Report) -> None:
    img = _pixels(raw)
    if img is None:
        report.add(FAIL, "出图可解码", "PIL 打不开或没装 PIL")
        return
    width, height = img.size
    separators = panel_separators(img)
    report.add(FAIL if separators >= 2 else OK, "生活照不是三视图版式",
               "隔断列 %d 条" % separators)
    if separators >= 2:
        return
    hair_d, _, _, _ = _ratios(img, (0.25, 0.02, 0.75, 0.30))
    mid_p, _, mid_w, mid_s = _ratios(img, (0.20, 0.30, 0.80, 0.62))
    low_p, _, _, _ = _ratios(img, (0.20, 0.55, 0.80, 0.85))
    report.add(WARN if hair_d > 0.15 else WARN, "头顶黑发暗色比",
               "%.2f（黑长直应明显＞0；偏小说明发色漂了或被裁掉）" % hair_d)
    report.add(WARN if mid_w > 0.15 else WARN, "上身白色比（水手服）", "%.2f" % mid_w)
    report.add(WARN if (low_p > 0.02 or mid_p > 0.02) else WARN,
               "粉格裙/领结粉色比", "上身 %.2f / 下身 %.2f" % (mid_p, low_p))
    report.add(WARN if mid_s > 0.02 else WARN, "肤色比", "%.2f" % mid_s)
    # 眼镜疑似：眼 band 里**内部**成对暗色横带（镜框左右缘）。
    # 只数不贴裁切边的横带——两侧头发的暗区会贴边，不算眼镜。
    face = img.crop((int(width * 0.35), int(height * 0.14),
                     int(width * 0.65), int(height * 0.26)))
    fw = face.size[0]
    rows = 0
    for y in range(face.size[1]):
        runs, run = [], -1
        for x in range(fw):
            r, g, b = face.getpixel((x, y))
            if max(r, g, b) < 90:
                if run < 0:
                    run = x
            elif run >= 0:
                runs.append((run, x))
                run = -1
        if run >= 0:
            runs.append((run, fw))
        internal = [span for span in runs
                    if span[0] > 0 and span[1] < fw and (span[1] - span[0]) >= fw * 0.06]
        if len(internal) == 2:
            rows += 1
    # 2026-12-06 眼镜回退：无眼镜定稿——眼 band 出现成对内部暗带＝疑似被画出眼镜
    # （WARN 人眼复核）；没有痕迹＝符合定稿（OK）
    if rows >= 3:
        report.add(WARN, "眼 band 疑似被画出眼镜",
                   "%d 行出现成对内部暗带（定稿无眼镜，人眼复核）" % rows)
    else:
        report.add(OK, "眼 band 无眼镜痕迹（符合无眼镜定稿）", "")


def prompt_audit(prompt: str, report: Report) -> None:
    text = str(prompt or "")
    if not text:
        report.add(WARN, "提示词审计跳过", "没传 --prompt")
        return
    # lockv2：发型是可变项，提示词审计不再要求发型词（换发型的日子会误报）
    markers = ("母图", "155cm", "六头身", "禁止换脸", "不戴眼镜")
    missing = [word for word in markers if word not in text]
    report.add(FAIL if missing else OK, "本次提示词带齐锁定特征",
               "缺：%s" % "、".join(missing) if missing else "全部命中")


# ------------------------------------------------------------------ 重启后验证步骤

STEPS = """\
重启后实触发生图的验证步骤（单次、控消耗）：
1. 你重启 bot；启动日志里不应出现新 Traceback（尤其 amo_core/media_image）。
2. 私聊发**一条**带触发词的消息（如「拍张自拍」），只发一条：
   draw_cooldown_minutes=30 / draw_max_per_day=10 的现成额度兜底，不会刷量。
3. 看日志：应出现 [amo_image] 图生图（/images/edits）成功，且 image_quota.json +1；
   若日志写「文生图没通过（没有母参考图）」＝母图没解析到，停下排查。
4. 取图：聊天里那张，或 media_image/photo_cache/self_photos/ 最新文件。
5. 跑本工具校验：python3 tools/amo_visual_check.py <图路径> --prompt '<日志里的提示词>'
   要求 0 FAIL；WARN 逐条人眼看（光线/裁切会干扰配色画像）。
6. 把这张图发回给她，验证 self_face 认脸链路（match 命中档案）仍在。
7. 消耗控制：本次共 1 次生图调用；验证完不需要再触发，后续靠日常额度自然抽样。
"""


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="视觉身份一致性验证")
    parser.add_argument("image", nargs="?", help="要校验的出图路径")
    parser.add_argument("--prompt", default="", help="本次出图实际用的提示词")
    parser.add_argument("--data-dir", default=DEFAULT_DATA_ROOT, help="插件数据目录")
    parser.add_argument("--state-only", action="store_true", help="只跑文本锁层＋状态层")
    parser.add_argument("--sheet", action="store_true", help="自检母图三视图结构")
    parser.add_argument("--steps", action="store_true", help="打印重启后验证步骤")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args(argv)

    if args.steps:
        print(STEPS)
        return 0

    report = Report()
    audit_text(report)
    audit_state(args.data_dir, report)
    raw = b""
    ref = reference_path(args.data_dir)
    if ref:
        try:
            with open(ref, "rb") as handle:
                raw = handle.read()
        except Exception:
            raw = b""
    if args.sheet or (not args.image and raw):
        sheet_audit(raw, report)
    if args.image:
        try:
            with open(args.image, "rb") as handle:
                image_raw = handle.read()
        except Exception as exc:
            report.add(FAIL, "出图可读", str(exc))
            image_raw = b""
        if image_raw:
            photo_audit(image_raw, report)
            prompt_audit(args.prompt, report)
    if args.json:
        print(json.dumps([{"level": lv, "label": lb, "detail": dt}
                          for lv, lb, dt in report], ensure_ascii=False, indent=2))
        return 1 if report.fails() else 0
    return 0 if report.dump() else 1


if __name__ == "__main__":
    sys.exit(main())