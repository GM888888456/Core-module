# -*- coding: utf-8 -*-
"""沈心沫的衣柜填充目录（2026-12-06 Agent 10）。

背景：记忆库 wardrobe 表只有内置汉服/JK/寝衣 120 件（或运行时读不到=0 件），
缺现代日常穿搭，outfit 只能落 SIGNATURE_LOOK 默认基线，没有「每天更换」。

本模块按她的画像填充：155cm 娇小（高腰/短款/低跟显高）、软萌 aesthetic
（奶油白/樱粉/薄荷/香芋紫、圆头玛丽珍/乐福/短靴、蝴蝶结发饰）、
总裁气质（月白小西装/驼色大衣撑正式场合）。

每件带属性：type（品类）/ scenes（场合）/ season（季节）/ color（颜色）/
style（风格），供 outfit_day 场景判定＋因果关联（雨天/约会/在家/冷热）。

幂等：id = "w"+md5(名字)[:9] 稳定不变；``ensure_seeded`` 只补缺的，不重复写。
"""

from __future__ import annotations

import hashlib
import time
import zlib

#: 现代目录：套名｜件名（与 wardrobe.HANFU_JK_SETS 同构，配装按套名归组）
MODERN_SETS = (
    # ---- 日常（软萌·高腰显高）----
    {"set": "日常·云感奶油", "kind": "日常", "style": "软萌", "season": "四季",
     "color": "奶油白", "scenes": ("casual", "out", "home"),
     "pieces": (("奶油白云朵纹针织开衫·软糯", "top"),
                ("米白高腰A字短裙·显高", "bottom"),
                ("草莓绒发夹", "accessory"),
                ("白色圆头玛丽珍鞋", "shoes"))},
    {"set": "日常·薄荷苏打", "kind": "日常", "style": "软萌", "season": "夏",
     "color": "薄荷绿", "scenes": ("casual", "out"),
     "pieces": (("薄荷绿泡泡袖短上衣", "top"),
                ("白色高腰阔腿裤·显高", "bottom"),
                ("白色帆布鞋", "shoes"),
                ("薄荷色发圈", "accessory"))},
    {"set": "日常·樱粉方领", "kind": "日常", "style": "软萌", "season": "春",
     "color": "樱粉", "scenes": ("casual", "out"),
     "pieces": (("樱粉方领泡泡袖连衣裙·收腰短款", "dress"),
                ("粉色小皮鞋", "shoes"),
                ("樱粉蝴蝶结发带", "accessory"))},
    {"set": "日常·星夜蓝", "kind": "日常", "style": "软萌", "season": "秋",
     "color": "星夜蓝", "scenes": ("casual", "out", "home"),
     "pieces": (("星夜蓝圆领针织·软糯", "top"),
                ("米白直筒裤", "bottom"),
                ("米色低跟短靴", "shoes"))},
    # ---- 正式/通勤（总裁气场但软色）----
    {"set": "正式·月白小西装", "kind": "正式", "style": "通勤", "season": "四季",
     "color": "月白", "scenes": ("work", "formal"),
     "pieces": (("月白软呢小西装·薄垫肩", "top"),
                ("白色真丝圆领内搭", "top"),
                ("月白西装及膝裙", "bottom"),
                ("米色低跟 pumps", "shoes"))},
    {"set": "正式·驼色大衣", "kind": "正式", "style": "通勤", "season": "冬",
     "color": "驼色", "scenes": ("work", "formal", "out"),
     "pieces": (("驼色长大衣·软呢", "top"),
                ("米白高领针织·软糯", "top"),
                ("驼色直筒裤", "bottom"),
                ("棕色低跟短靴", "shoes"))},
    {"set": "通勤·慵懒针织", "kind": "通勤", "style": "通勤", "season": "秋",
     "color": "浅灰", "scenes": ("work", "casual"),
     "pieces": (("浅灰慵懒风针织·落肩", "top"),
                ("白色系带领衬衫", "top"),
                ("浅灰西装裤", "bottom"),
                ("白色乐福鞋", "shoes"))},
    # ---- 约会（软萌甜）----
    {"set": "约会·桃夭粉", "kind": "约会", "style": "软萌", "season": "春",
     "color": "桃粉", "scenes": ("out", "formal"),
     "pieces": (("桃粉收腰连衣裙·及膝显高", "dress"),
                ("粉色小皮鞋", "shoes"),
                ("桃粉发箍·蝴蝶结", "accessory"))},
    {"set": "约会·初恋白", "kind": "约会", "style": "软萌", "season": "夏",
     "color": "白色", "scenes": ("out",),
     "pieces": (("白色蕾丝吊带连衣裙", "dress"),
                ("奶油针织开衫·薄", "top"),
                ("白色小凉鞋", "shoes"))},
    {"set": "约会·星夜", "kind": "约会", "style": "软萌", "season": "冬",
     "color": "深蓝", "scenes": ("out", "formal"),
     "pieces": (("深蓝星闪针织连衣裙·包臀显高", "dress"),
                ("白色短靴", "shoes"),
                ("银色细项链", "accessory"))},
    # ---- 运动 ----
    {"set": "运动·元气", "kind": "运动", "style": "运动", "season": "四季",
     "color": "浅蓝", "scenes": ("sport",),
     "pieces": (("浅蓝速干运动T恤", "top"),
                ("黑色运动短裤", "bottom"),
                ("白色运动鞋", "shoes"),
                ("运动马尾发圈", "accessory"))},
    {"set": "运动·瑜伽", "kind": "运动", "style": "运动", "season": "四季",
     "color": "香芋紫", "scenes": ("sport",),
     "pieces": (("香芋紫瑜伽上衣", "top"),
                ("香芋紫高腰瑜伽裤", "bottom"),
                ("白色训练鞋", "shoes"))},
    # ---- 家居（比纱质寝衣更日常）----
    {"set": "家居·云朵绒绒", "kind": "家居", "style": "软萌", "season": "冬",
     "color": "云朵白", "scenes": ("home", "sleep"),
     "pieces": (("云朵白珊瑚绒家居服上衣", "top"),
                ("同色宽松家居裤", "bottom"),
                ("绒绒家居拖鞋", "shoes"))},
    {"set": "家居·草莓牛奶", "kind": "家居", "style": "软萌", "season": "秋",
     "color": "草莓牛奶粉", "scenes": ("home", "sleep"),
     "pieces": (("草莓牛奶粉棉家居服上衣", "top"),
                ("同色棉家居裤", "bottom"),
                ("草莓发箍·居家", "accessory"))},
    {"set": "家居·小熊软糖", "kind": "家居", "style": "软萌", "season": "四季",
     "color": "奶油黄", "scenes": ("home", "sleep"),
     "pieces": (("奶油黄小熊图案棉家居服上衣", "top"),
                ("米白棉家居短裤", "bottom"),
                ("小熊家居拖鞋", "shoes"))},
    # ---- 季节款 ----
    {"set": "夏日·西瓜粉", "kind": "季节", "style": "软萌", "season": "夏",
     "color": "西瓜粉", "scenes": ("casual", "out"),
     "pieces": (("西瓜粉宽松棉短袖", "top"),
                ("白色棉短裤", "bottom"),
                ("白色凉拖", "shoes"),
                ("草编遮阳帽", "accessory"))},
    {"set": "夏日·海盐蓝", "kind": "季节", "style": "软萌", "season": "夏",
     "color": "海盐蓝", "scenes": ("casual", "out"),
     "pieces": (("海盐蓝无袖上衣·透气", "top"),
                ("白色A字棉裙", "bottom"),
                ("白色帆布鞋", "shoes"))},
    {"set": "冬日·可可", "kind": "季节", "style": "通勤", "season": "冬",
     "color": "可可棕", "scenes": ("casual", "out", "work"),
     "pieces": (("可可棕短款羽绒服·显高", "top"),
                ("米白高领毛衣·加绒", "top"),
                ("黑色加绒打底裤", "bottom"),
                ("棕色短筒雪靴", "shoes"))},
    {"set": "冬日·雪莓", "kind": "季节", "style": "软萌", "season": "冬",
     "color": "雪白", "scenes": ("casual", "out"),
     "pieces": (("雪白雪花高领毛衣", "top"),
                ("莓粉A字裙·加绒", "bottom"),
                ("白色加绒连裤袜", "socks"),
                ("莓粉低跟短靴", "shoes"))},
    {"set": "春日·初绽", "kind": "季节", "style": "软萌", "season": "春",
     "color": "浅粉", "scenes": ("casual", "out"),
     "pieces": (("浅粉薄针织开衫", "top"),
                ("白色及膝连衣裙", "dress"),
                ("米白单鞋", "shoes"))},
    {"set": "秋日·枫叶", "kind": "季节", "style": "软萌", "season": "秋",
     "color": "枫叶橘", "scenes": ("casual", "out"),
     "pieces": (("枫叶橘软糯针织", "top"),
                ("奶油白阔腿裤", "bottom"),
                ("棕色乐福鞋", "shoes"),
                ("枫叶色贝雷帽", "accessory"))},
    {"set": "海边·桃粉", "kind": "海边", "style": "度假", "season": "夏",
     "color": "桃粉", "scenes": ("beach",),
     "pieces": (("桃粉连体泳装·保守款", "dress"),
                ("白色防晒开衫·薄", "top"),
                ("草编遮阳帽", "accessory"),
                ("白色凉鞋", "shoes"))},
)

#: 季节匹配：冷/热 → 优先季节（其余季节的照穿不误，只是不优先）
COLD_SEASONS = ("冬", "秋", "四季")
HOT_SEASONS = ("夏", "四季")
MILD_SEASONS = ("春", "秋", "四季")


def modern_items() -> list:
    """现代目录 → 衣柜条目（带 type/scenes/season/color/style 属性）。"""
    items = []
    now = time.time()
    for spec in MODERN_SETS:
        for piece, slot in spec["pieces"]:
            name = "%s｜%s" % (spec["set"], piece)
            items.append({
                "id": "w" + hashlib.md5(name.encode("utf-8")).hexdigest()[:9],
                "name": name,
                "slot": slot,
                "scenes": list(spec["scenes"]),
                "gender": "女",
                "enabled": True,
                "note": "%s·%s·%s·%s" % (spec["kind"], spec["style"],
                                         spec["season"], spec["color"]),
                "type": spec["kind"],
                "season": spec["season"],
                "color": spec["color"],
                "style": spec["style"],
                "created": now,
            })
            now += 0.001
    return items


def seed_items(include_classic: bool = True) -> list:
    """完整填充清单：现代目录（＋可选内置汉服/JK/寝衣），id 稳定、可幂等去重。"""
    items = modern_items()
    if include_classic:
        hanfu_jk_items = None
        try:
            from .wardrobe import hanfu_jk_items  # type: ignore
        except ImportError:
            try:
                from wardrobe import hanfu_jk_items  # type: ignore
            except Exception:
                hanfu_jk_items = None
        if hanfu_jk_items is not None:
            try:
                items.extend(hanfu_jk_items())
            except Exception:
                pass
    return items


async def ensure_seeded(wardrobe, include_classic: bool = True) -> int:
    """幂等填充：只补记忆里缺的，不重复写；返回补了几件（0=已齐）。

    记忆库读不到/写不进时安静返回 0（fail-open，不阻断日程）。
    """
    try:
        items = seed_items(include_classic=include_classic)
        existing = list(wardrobe.items())
        have = {str(x.get("name") or "") for x in existing}
        missing = [it for it in items if it["name"] not in have]
        if not missing:
            return 0
        merged = existing + missing
        await wardrobe.replace_all(merged)
        return len(missing)
    except Exception:
        return 0


def catalog_for_scene(scene: str, season_pref: str = "", day: str = "") -> str:
    """本地目录兜底：按 场景×季节×日期 挑一套（确定性，同一天不变）。

    记忆库衣柜读不到/该场景没衣服时用；返回整套文本（「套名｜件名，…」），
    与 compose_set 同构，生图/面板读起来一致。
    """
    candidates = [spec for spec in MODERN_SETS if scene in spec["scenes"]]
    if not candidates:
        return ""
    if season_pref:
        preferred = {"冬": COLD_SEASONS, "夏": HOT_SEASONS}.get(season_pref,
                                                                 MILD_SEASONS)
        matched = [s for s in candidates if s["season"] in preferred]
        if matched:
            candidates = matched
    seed = ("%s|outfit-catalog|%s" % (str(day or ""), scene)).encode("utf-8")
    spec = candidates[zlib.crc32(seed) % len(candidates)]
    pieces = ["%s｜%s" % (spec["set"], piece) for piece, _slot in spec["pieces"]]
    return "，".join(pieces)