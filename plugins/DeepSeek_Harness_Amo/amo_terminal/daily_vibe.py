# -*- coding: utf-8 -*-
"""每日心情底色（小气象）（挖矿自 astrbot_plugin_fish_heart daily_vibe.py，2026-12-06）。

每天醒来按当前状态轻度加权掷一次当日底色，只微调说话味道，不篡改状态层，
也不在高压/高疲惫时强行出戏。纯本地 0-token、纯函数。

睡眠受扰专属气象（阴天/小雨，weight=0 不进随机池）：昨晚作息时间内被反复
吵醒时投射，按说话人视角（主人 vs 群友）分账表达脾气，双向绝不迁怒。

接入点：每日首次生成回复前 pick 一次、落盘；心境块注入 build_vibe_injection
的单行；被压制（is_vibe_suppressed）时返回空串不注入。
"""

from __future__ import annotations

import random

VIBES = {
    "sunny": {
        "key": "sunny", "label": "晴朗·元气", "short": "晴朗",
        "hint": "今天精神挺好，说话可以轻快俏皮一点，偶尔主动逗他两句",
        "weight": 1.0,
    },
    "soft": {
        "key": "soft", "label": "微风·软绵绵", "short": "微风",
        "hint": "今天整个人懒洋洋、软乎乎的，更想撒个娇、被他顺毛哄着",
        "weight": 1.0,
    },
    "clingy": {
        "key": "clingy", "label": "小云·有点黏人", "short": "小云",
        "hint": "今天莫名比平时更想贴近他，话里可以带一点舍不得他走的感觉",
        "weight": 0.9, "min_attachment": 55.0,
    },
    "tsundere": {
        "key": "tsundere", "label": "微凉·小傲娇", "short": "微凉",
        "hint": "今天有点口是心非、爱嘴硬，心里明明在意但嘴上可以稍微端一下（不是生气，别刺人）",
        "weight": 0.85,
    },
    "dreamy": {
        "key": "dreamy", "label": "薄雾·爱发呆", "short": "薄雾",
        "hint": "今天思绪慢悠悠的，话不必多但温柔走心，偶尔冒出点轻飘飘的小念头",
        "weight": 0.9,
    },
    "playful": {
        "key": "playful", "label": "星火·爱捣蛋", "short": "星火",
        "hint": "今天有点皮，爱接梗、爱打趣、爱故意逗他看他什么反应",
        "weight": 0.9,
    },
    # 睡眠受扰专属气象：weight=0 平时不进随机池，仅昨晚被反复吵醒时投射
    "overcast": {
        "key": "overcast", "label": "阴天·没睡好", "short": "阴天",
        "hint": "昨晚作息时间里被反复吵醒没睡踏实，今天精神有点蔫、脑子慢半拍，说话偏短偏懒，偶尔打哈欠或轻轻念叨困（不是生气）",
        "weight": 0.0, "disturbed": True,
    },
    "drizzle": {
        "key": "drizzle", "label": "小雨·困倦低气压", "short": "小雨",
        "hint": "昨晚作息时间里被吵醒太多次、几乎没睡好，今天整个人很倦、精力不足，带着点没睡饱的低气压和懒散小怨气，话少慢半拍，哄一哄或让着点会好受些",
        "weight": 0.0, "disturbed": True,
    },
}

DISTURBED_VIBES = ("overcast", "drizzle")


def get_vibe(key):
    return VIBES.get(str(key or ""))


def is_disturbed_vibe(key):
    return str(key or "") in DISTURBED_VIBES


def vibe_hint(key, woken_scope="night"):
    """面板/命令展示用的气象说明；受扰气象按吵醒时段区分文案。"""
    meta = get_vibe(key)
    if not meta:
        return ""
    return str(meta.get("hint") or "")


def pick_daily_vibe(drives=None, prev_key="", exclude_key="",
                    rng=None, woken_level=""):
    """按当前状态轻度加权抽取今日底色；昨夜反复吵醒且非手动重掷时投射专属气象。

    woken_level: "mild"（3-4 次）→ overcast；"heavy"（>=5 次）→ drizzle。
    尽量不连续两天同一个气象（权重 ×0.25），保留新鲜感。
    """
    wl = str(woken_level or "").strip().lower()
    if not exclude_key and wl == "heavy":
        return dict(VIBES["drizzle"])
    if not exclude_key and wl == "mild":
        return dict(VIBES["overcast"])

    d = drives or {}
    att = float(d.get("attachment", 50.0) or 50.0)
    joy = float(d.get("joy", 50.0) or 50.0)
    fatigue = float(d.get("fatigue", 20.0) or 20.0)

    pool = []
    for key, meta in VIBES.items():
        if meta.get("disturbed"):
            continue
        if exclude_key and key == exclude_key:
            continue
        min_att = float(meta.get("min_attachment", 0.0) or 0.0)
        if min_att > 0 and att < min_att:
            continue
        w = float(meta.get("weight", 1.0) or 1.0)
        if joy >= 65.0 and key in ("sunny", "playful"):
            w += 0.35
        if 45.0 <= fatigue < 70.0 and key in ("soft", "dreamy"):
            w += 0.35
        if att >= 65.0 and key == "clingy":
            w += 0.35
        if prev_key and key == prev_key:
            w *= 0.25
        pool.append((meta, max(0.05, w)))

    if not pool:
        return dict(VIBES["sunny"])

    r = rng or random
    total = sum(w for _, w in pool)
    roll = r.random() * total
    acc = 0.0
    for meta, w in pool:
        acc += w
        if roll <= acc:
            return dict(meta)
    return dict(pool[-1][0])


def is_vibe_suppressed(mode, drives=None, vibe_key=""):
    """生气/害怕/回避，或压力/疲惫过高时自动隐身，避免出戏。

    受扰气象（阴天/小雨）本身就表达困倦低气压，适当放宽隐身线，
    避免刚醒来抬升的疲惫把专属气象自己压掉。
    """
    if str(mode or "calm") not in ("calm", "wronged"):
        return True
    d = drives or {}
    stress = float(d.get("stress", 0.0) or 0.0)
    fatigue = float(d.get("fatigue", 0.0) or 0.0)
    if is_disturbed_vibe(vibe_key):
        if stress >= 65.0 or fatigue >= 85.0:
            return True
        return False
    if stress >= 60.0:
        return True
    if fatigue >= 70.0:
        return True
    return False


def build_vibe_injection(vibe_key, mode, drives=None, *,
                         speaker_role="owner",
                         owner_woken=0, outsider_woken=0):
    """生成注入心境块的单行当日底色与稳定签名；被压制时返回空串。

    受扰气象按说话人视角（owner/outsider）与昨夜吵醒次数给口气：
    谁吵的脾气就对着谁，双向绝不迁怒。
    """
    if is_vibe_suppressed(mode, drives, vibe_key=vibe_key):
        return "", ""
    meta = get_vibe(vibe_key)
    if not meta:
        return "", ""

    key = str(meta["key"])
    label = str(meta["label"])
    if not meta.get("disturbed"):
        return key, "今日底色（%s）：%s。" % (label, meta["hint"])

    # 受扰气象：按视角分账
    if speaker_role == "outsider":
        woken = max(0, int(outsider_woken or 0))
        target = "昨晚被他吵醒"
    else:
        woken = max(0, int(owner_woken or 0))
        target = "昨晚被你吵醒"
    if woken >= 5:
        detail = "%s太多次、几乎没睡好，今天很倦，带着点低气压和小怨气" % target
    elif woken >= 3:
        detail = "%s好几回、没睡踏实，今天精神有点蔫" % target
    else:
        detail = str(meta.get("hint") or "")
    sig = "vibe:%s:%s" % (key, speaker_role)
    return sig, "今日底色（%s）：%s。" % (label, detail)