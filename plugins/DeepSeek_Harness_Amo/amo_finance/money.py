# -*- coding: utf-8 -*-
"""金额的十进制底座（F002 / F004，2026-12-02）。

账本里所有钱最后都要落成「分」。以前一路用 float，有三个地方不是人想的那样：

1. `2.675` 四舍五入到分：浮点表示是 `2.67499999…`，`round()` 给 2.67；记账该给 2.68。
2. `0.1 + 0.2`：浮点上是 `0.30000000000000004`，来回加减会攒误差。
3. `json` 里的 `NaN` / `Infinity`：`float("nan")` 一路穿过 `abs/round/<=` 的判断，
   最后把余额写成 `nan`——账本从此永久坏掉，而且看不出来是哪笔。

这里只提供三件事，**不动存储**（book.json 里仍然是 float，字段名一个不改）：

    to_decimal(x)   外部金额 → Decimal；不是有限数字（nan/inf/乱码/None/bool）返回 None
    q2(x)           量化到分，四舍五入（不是 round() 的银行家舍入）
    q2f(x)          量化后再转 float，给存储层用

中间计算用 `add / sub / mul`，它们吃 float、算 Decimal、吐 float，
所以调用方一行都不用改，只是结果不再受二进制表示影响。
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

#: 记账口径：四舍五入到分
CENTS = Decimal("0.01")
ROUNDING = ROUND_HALF_UP
#: 一份钱能有多大（元）。超过这个数基本是把「分」当成「元」传进来了，
#: 与其悄悄写进账本，不如拒绝，让人自己去查。
MAX_ABS = Decimal("1000000000000")      # 一万亿


def to_decimal(value):
    """把外部来的金额转成 Decimal；不是有限数字就返回 None。

    - `bool` 直接拒绝：`True` 是 1，但那多半是调用方传错了参数；
    - `float` 先转成最短十进制写法（`str(2.675)` = "2.675"），不走二进制；
    - 字符串允许千分位逗号（"1,200.5"）和全角逗号，空串当没给。
    """
    if isinstance(value, Decimal):
        number = value
    elif isinstance(value, bool):
        return None
    elif isinstance(value, int):
        number = Decimal(value)
    elif isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        number = Decimal(str(value))
    elif isinstance(value, str):
        text = value.strip().replace(",", "").replace("，", "").replace("¥", "").replace("￥", "")
        if not text:
            return None
        try:
            number = Decimal(text)
        except (InvalidOperation, ValueError):
            return None
    else:
        return None
    if not number.is_finite():
        return None
    if abs(number) > MAX_ABS:
        return None
    return number


def quantize(number: Decimal) -> Decimal:
    """量化到分。`-0.00` 统一成 `0.00`（不然面板上会显示 -0）。"""
    value = number.quantize(CENTS, rounding=ROUNDING)
    if value == 0:
        return Decimal("0.00")
    return value


def q2(value):
    """量化到分的 Decimal；不是有限数字返回 None。"""
    number = to_decimal(value)
    if number is None:
        return None
    return quantize(number)


def q2f(value):
    """量化到分再转回 float（存储层用）；不是有限数字返回 None。"""
    number = q2(value)
    if number is None:
        return None
    return float(number)


def safe(value, default: float = 0.0) -> float:
    """金额消毒 + 收口到分：算不出来就用 default。"""
    number = q2f(value)
    return default if number is None else number


def safe_raw(value, default: float = 0.0) -> float:
    """只消毒、不收口：给「价格 / 汇率 / 倍率」这类不是钱的数字用。

    价格不能先量化到分再乘股数：10.555 先变 10.56，100 股就多算 5 毛。
    """
    number = to_decimal(value)
    return default if number is None else float(number)


def add(left, right) -> float:
    """两个金额相加，按分收口。"""
    a = q2(left)
    b = q2(right)
    if a is None or b is None:
        return safe(left) + safe(right)
    return float(quantize(a + b))


def sub(left, right) -> float:
    """两个金额相减，按分收口。"""
    a = q2(left)
    b = q2(right)
    if a is None or b is None:
        return safe(left) - safe(right)
    return float(quantize(a - b))


def mul(value, times) -> float:
    """金额乘倍数，按分收口（利率、比例都在这里算）。"""
    a = q2(value)
    b = to_decimal(times)
    if a is None or b is None:
        return 0.0
    return float(quantize(a * b))


def ratio(part, whole) -> float:
    """两个金额相除（占比/涨幅）；whole 为 0 返回 0。"""
    a = q2(part)
    b = q2(whole)
    if a is None or b is None or b == 0:
        return 0.0
    return float(a / b)


def money_text(value) -> str:
    """金额写法：500 而不是 500.00，124.5 保留小数（跟 [转账]500 一个习惯）。"""
    number = q2(value)
    if number is None:
        return "0"
    text = format(number, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


__all__ = ["CENTS", "ROUNDING", "MAX_ABS", "to_decimal", "quantize", "q2", "q2f",
           "safe", "safe_raw", "add", "sub", "mul", "ratio", "money_text"]
