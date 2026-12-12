# -*- coding: utf-8 -*-
"""内分泌系统数据常量与映射配置。

严格遵循 Amo × dsh-fatfish-endocrine 融合规范：
1. 14 种核心激素常量与昼夜节律、半衰期定义
2. E2 / P4 随月经周期（day 1~28）的离散曲线插值锚点
3. 内分泌疾病注册、别名映射 (canonical slug) 与激素扰动
4. 药物/干预措施脉冲配置
"""
from __future__ import annotations

import json
import os
from typing import Any

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")

def _load_json(filename: str, fallback: dict) -> dict:
    path = os.path.join(DATA_DIR, filename)
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return fallback

HORMONES: dict[str, dict[str, Any]] = _load_json("endocrine_hormones.json", {})
DISEASES: dict[str, dict[str, Any]] = _load_json("endocrine_diseases.json", {})
DRUGS: dict[str, dict[str, Any]] = _load_json("endocrine_drugs.json", {})

# E2 (雌二醇) 周期曲线锚点: (day, value)
# 原插件: day 1 ≈ 20, day 9 ≈ 55, day 12 ≈ 80, day 14 ≈ 90, day 21 ≈ 70, day 28 ≈ 20
ESTRADIOL_CYCLE_POINTS = [
    (1, 20.0),
    (5, 30.0),
    (9, 55.0),
    (12, 80.0),
    (14, 90.0),
    (16, 60.0),
    (21, 70.0),
    (25, 45.0),
    (28, 20.0),
]

# P4 (孕酮) 周期曲线锚点: (day, value)
# 原插件: day 1 ≈ 8, day 14 ≈ 15, day 21 ≈ 75, day 28 ≈ 15
PROGESTERONE_CYCLE_POINTS = [
    (1, 8.0),
    (7, 10.0),
    (14, 15.0),
    (18, 50.0),
    (21, 75.0),
    (25, 40.0),
    (28, 15.0),
]

# 规范化别名字典 (Canonical Slug Mapping)
DISEASE_ALIASES = {
    "migraine": "dsh-migraine",
    "偏头痛": "dsh-migraine",
    "血管神经性头痛": "dsh-migraine",
    "insomnia": "dsh-insomnia",
    "失眠": "dsh-insomnia",
    "神经性失眠": "dsh-insomnia",
    "hyperthyroid": "dsh-hyperthyroid",
    "甲亢": "dsh-hyperthyroid",
    "甲状腺功能亢进": "dsh-hyperthyroid",
    "hypothyroid": "dsh-hypothyroid",
    "甲减": "dsh-hypothyroid",
    "甲状腺功能减退": "dsh-hypothyroid",
    "gout": "dsh-gout",
    "痛风": "dsh-gout",
    "kidney_stone": "dsh-kidney-stone",
    "肾结石": "dsh-kidney-stone",
    "肾绞痛": "dsh-kidney-stone",
    "tinnitus": "dsh-tinnitus",
    "耳鸣": "dsh-tinnitus",
    "adrenal_fatigue": "dsh-adrenal-fatigue",
    "肾上腺疲劳": "dsh-adrenal-fatigue",
    "hypoglycemia": "dsh-hypoglycemia",
    "低血糖": "dsh-hypoglycemia",
}

# 优先级定义: 重合疾病按 endocrine 优先计算生理模型
DISEASE_PRIORITY = {
    "endocrine": 100,
    "medical": 50,
}
