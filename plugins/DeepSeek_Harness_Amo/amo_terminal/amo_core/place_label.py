# -*- coding: utf-8 -*-
"""地点怎么说出口（2026-12-03）。

日程里的地点是「云顶山庄·沈家庄园」这种「小区 · 楼盘」写法，`_short_place`
原来只按「·」取最后一段，于是「沈家庄园」这种名字被当成地名说了出去：
「我在沈家庄园睡觉呢」。真人在自己家里只会说「在家」。

所以：住宅类地点一律说「家」；医院/学院/影院这类带「院」的公共场所不算。
"""

from __future__ import annotations

#: 这些词出现在最后一段里，就说明是住的地方。
HOME_WORDS = ("庄园", "山庄", "别墅", "公寓", "小区", "府邸", "宅子", "花园",
              "苑", "家里", "自家", "三居", "两居", "居室", "宿舍", "家")

#: 带这些词的场所优先当公共场所，不能被「院」误判成家。
PUBLIC_WORDS = ("医院", "学院", "剧院", "法院", "影院", "研究院", "寺院",
                "电影院", "公园", "校园", "机关")

#: 本来就是住处的写法：原样说「家」。
HOME_LITERALS = ("家", "家里", "住处", "寝室")


def speak_place(place, default="家"):
    """把内部地点写法洗成一句能说出口的话。

    「东莞·商场·餐厅」→「餐厅」；「云顶山庄·沈家庄园」→「家」。
    """
    value = str(place or "").strip()
    if not value:
        return default
    if any(word in value for word in PUBLIC_WORDS):
        return value.split("·")[-1].strip() or value
    last = value.split("·")[-1].strip() or value
    if last in HOME_LITERALS:
        return "家"
    if any(word in last for word in HOME_WORDS):
        return "家"
    return last


__all__ = ["speak_place", "HOME_WORDS", "PUBLIC_WORDS", "HOME_LITERALS"]
