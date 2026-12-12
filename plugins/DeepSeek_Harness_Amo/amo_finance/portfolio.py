# -*- coding: utf-8 -*-
"""模拟炒股：持仓、成本、手续费、买卖规则。

这里只有纯计算和规则，不碰网络、不碰账本。钱怎么进出由 ``main.py`` 调账本完成——
**余额永远等于流水之和**这条不能破。

规则按普通散户来：
- A 股一手 100 股，港股/美股按股；
- 手续费：A 股万三（最低 5 元），卖出加印花税 0.05%；港股 0.1% 佣金＋0.1% 印花税；美股 0；
- 单只上限由插件配置给（默认三成）；「FX 战士」模式下放宽到六成、最多六只，
  她自己决定的，没人替她按按钮。
"""

from __future__ import annotations

import math
from typing import Any

try:  # 金额底座（F002）
    from . import money as _money
except ImportError:  # 直接按文件加载时
    import money as _money  # type: ignore

#: 单只持仓占总资产上限（默认值；插件配置可覆盖，激进模式更高）
MAX_WEIGHT = 0.30
#: 默认最多同时持有几只
MAX_POSITIONS = 3
#: A 股一手
LOT_CN = 100

#: 自选股（默认模拟「正常人」会看的几只，可在配置里改）
DEFAULT_WATCHLIST = (
    "600519",   # 贵州茅台
    "300750",   # 宁德时代
    "601318",   # 中国平安
    "000001",   # 平安银行
    "00700",    # 腾讯控股
    "AAPL",     # 苹果
)


def fee_for(market: str, amount: float, side: str) -> float:
    """手续费。买入/卖出分别算，A 股卖出多一道印花税。"""
    amount = _money.safe(amount)
    if amount <= 0:
        return 0.0
    if market == "hk":
        rate = 0.001 + (0.001 if side == "sell" else 0.0)
        return _money.q2f(amount * rate)
    if market == "us":
        return 0.0
    commission = max(5.0, amount * 0.0003)
    stamp = amount * 0.0005 if side == "sell" else 0.0
    transfer = amount * 0.00001
    return _money.q2f(commission + stamp + transfer)


def lot_size(market: str) -> int:
    return LOT_CN if market == "cn" else 1


def can_buy(qty: int, price: float, cash: float, market: str) -> dict[str, Any]:
    """买不买得起。返回 {ok, cost, reason}。"""
    try:
        qty = int(qty)
    except (TypeError, ValueError):
        return {"ok": False, "reason": "股数不对"}
    if qty <= 0 or qty % lot_size(market) != 0:
        return {"ok": False, "reason": "A 股要按 100 股一手买"}
    price = _money.safe_raw(price)      # nan/inf 当没有行情，不能变成 0 元买入
    if price <= 0:
        return {"ok": False, "reason": "没有行情"}
    amount = _money.q2f(price * qty)
    cost = _money.q2f(amount + fee_for(market, amount, "buy"))
    if cost > cash:
        return {"ok": False, "reason": "余额不够", "need": _money.q2f(cost),
                "short": _money.q2f(cost - cash)}
    return {"ok": True, "cost": _money.q2f(cost), "amount": _money.q2f(amount)}


def odd_lot(qty: int, market: str) -> int:
    """不够一手的零股部分（A 股才有）。150 股 → 50。"""
    lot = lot_size(market)
    if lot <= 1 or qty <= 0:
        return 0
    return int(qty) % lot


def can_sell(qty: int, holding: int, price: float, market: str) -> dict[str, Any]:
    """卖出的规则和买入不同，这点原来写错了。

    A 股买入必须是整手（100 股的整数倍），**卖出则允许带零股**：
    持仓不是整手时（拆股、送股、以前按股买过），零股可以卖，
    但零股只能「一次性全部卖掉」，不能拆开一点点卖。
    原来的代码对卖出也要求 ``qty % 100 == 0``，于是 150 股的仓位
    永远卖不掉那 50 股，仓位永远平不干净。
    """
    try:
        qty = int(qty)
    except (TypeError, ValueError):
        return {"ok": False, "reason": "股数不对"}
    if qty <= 0:
        return {"ok": False, "reason": "股数不对"}
    if qty > holding:
        return {"ok": False, "reason": "没那么多股"}
    lot = lot_size(market)
    if lot > 1:
        held_odd = odd_lot(holding, market)
        # 卖出量必须「整手 + 该股全部零股」的组合：
        # 整卖、整卖带零股都行；只卖零股中的一部分不行。
        if qty % lot != 0 and qty != holding:
            if held_odd and qty == held_odd:
                pass                      # 只卖那点零股也可以（一次性卖完）
            else:
                return {"ok": False,
                        "reason": "A 股零股要一次卖完：可以整手卖，或一次卖掉含零股的 %d 股"
                                  "（其中零股 %d 股）" % (holding, held_odd)}
    price = _money.safe_raw(price)
    if price <= 0:
        return {"ok": False, "reason": "没有行情"}
    amount = _money.q2f(price * qty)
    proceeds = _money.q2f(amount - fee_for(market, amount, "sell"))
    return {"ok": True, "proceeds": _money.q2f(proceeds), "amount": _money.q2f(amount)}


def position_value(pos: dict[str, Any], fx: dict[str, float]) -> dict[str, Any]:
    """一条持仓折算成人民币：市值、成本、浮盈。"""
    qty = int(pos.get("qty") or 0)
    price = _money.safe_raw(pos.get("last") or 0)
    cost = _money.safe(pos.get("cost") or 0)
    currency = str(pos.get("currency") or "CNY")
    rate = _money.safe_raw(fx.get(currency, 1.0) or 1.0)
    market_value = _money.q2f(qty * price * rate)
    pnl = _money.q2f(market_value - cost)
    pnl_pct = _money.q2f(pnl / cost * 100.0) if cost > 0 else 0.0
    return {
        "symbol": pos.get("symbol") or "",
        "name": pos.get("name") or "",
        "qty": qty,
        "last": price,
        "currency": currency,
        "cost": _money.q2f(cost),
        "market_value": _money.q2f(market_value),
        "pnl": _money.q2f(pnl),
        "pnl_pct": _money.q2f(pnl_pct),
        "weight": 0.0,
    }


def summarize(positions: dict[str, dict[str, Any]], fx: dict[str, float]) -> dict[str, Any]:
    """全部持仓的合计：总市值、总成本、浮盈、今日盈亏。"""
    rows = [position_value(pos, fx) for pos in (positions or {}).values() if int(pos.get("qty") or 0) > 0]
    total_value = sum(row["market_value"] for row in rows)
    total_cost = sum(row["cost"] for row in rows)
    total_pnl = total_value - total_cost
    for row in rows:
        row["weight"] = round(row["market_value"] / total_value, 4) if total_value > 0 else 0.0
    day_pnl = 0.0
    for pos in (positions or {}).values():
        qty = int(pos.get("qty") or 0)
        prev = float(pos.get("prev_close") or 0)
        last = float(pos.get("last") or 0)
        if qty > 0 and prev > 0 and last > 0:
            rate = _money.safe_raw(fx.get(str(pos.get("currency") or "CNY"), 1.0) or 1.0)
            day_pnl = _money.add(day_pnl, _money.q2f((last - prev) * qty * rate))
    return {
        "positions": sorted(rows, key=lambda r: -r["market_value"]),
        "count": len(rows),
        "total_value": _money.q2f(total_value),
        "total_cost": _money.q2f(total_cost),
        "total_pnl": _money.q2f(total_pnl),
        "total_pnl_pct": _money.q2f(total_pnl / total_cost * 100.0) if total_cost > 0 else 0.0,
        "day_pnl": _money.q2f(day_pnl),
    }


def suggest_actions(positions: dict[str, dict[str, Any]], cash: float,
                    watchlist: list[str], fx: dict[str, float],
                    rng=None, aggressive: bool = False,
                    max_weight: float = MAX_WEIGHT,
                    max_positions: int = MAX_POSITIONS) -> list[dict[str, Any]]:
    """她的一天会干什么。

    普通模式：赚 8% 落袋、亏 10% 割、偶尔拿闲钱买一点。
    **激进模式（FX 战士）**：赚够 20%~30% 才舍得卖；亏了不割，反而补仓摊平；
    仓位没满就一路买，现金留得很少——她要的是暴富，不是稳健。
    """
    import random
    rng = rng or random.Random()
    actions: list[dict[str, Any]] = []
    held = [code for code, pos in (positions or {}).items()
            if int((pos or {}).get("qty") or 0) > 0]

    if aggressive:
        for code, pos in (positions or {}).items():
            qty = int((pos or {}).get("qty") or 0)
            if qty <= 0:
                continue
            info = position_value(pos, fx)
            if info["pnl_pct"] >= rng.uniform(18.0, 30.0):
                lot = 100 if str(pos.get("currency") or "CNY") == "CNY" else 1
                half = (qty // 2 // lot) * lot
                if half <= 0:
                    half = qty
                actions.append({"action": "sell", "symbol": code, "qty": half,
                                "why": "赚了 %.1f%%，先落一半袋" % info["pnl_pct"]})
            elif info["pnl_pct"] <= -15.0 and cash > 1000:
                budget = min(cash * rng.uniform(0.35, 0.70), cash * 0.7)
                actions.append({"action": "buy", "symbol": code,
                                "budget": round(budget, 2),
                                "why": "亏了 %.1f%%，加仓摊平" % info["pnl_pct"]})
        room = max_positions - len(held)
        picks = [c for c in dict.fromkeys(watchlist) if c not in (positions or {})]
        rng.shuffle(picks)
        for code in picks:
            if room <= 0 or cash <= 800:
                break
            budget = min(cash * rng.uniform(0.30, 0.55), cash * 0.55)
            if budget < 800:
                break
            actions.append({"action": "buy", "symbol": code,
                            "budget": round(budget, 2),
                            "why": "感觉要涨，先上车再说"})
            cash -= budget
            room -= 1
        return actions[:4]

    for code, pos in (positions or {}).items():
        qty = int((pos or {}).get("qty") or 0)
        if qty <= 0:
            continue
        info = position_value(pos, fx)
        if info["pnl_pct"] >= 8.0:
            actions.append({"action": "sell", "symbol": code,
                            "qty": qty, "why": "赚了 %.1f%%，落袋为安" % info["pnl_pct"]})
        elif info["pnl_pct"] <= -10.0:
            actions.append({"action": "sell", "symbol": code,
                            "qty": qty, "why": "亏了 %.1f%%，割了" % info["pnl_pct"]})
    # 闲钱买一点：一天最多一笔，仓位 5%~10%
    if cash > 2000 and rng.random() < 0.25 and len(held) < max_positions:
        code = rng.choice([c for c in watchlist if c not in (positions or {})] or [])
        if code:
            budget = min(cash * rng.uniform(0.05, 0.10), cash * 0.2)
            actions.append({"action": "buy", "symbol": code,
                            "budget": round(budget, 2), "why": "手里有点闲钱，买一点放着"})
    return actions


def qty_from_budget(budget: float, price: float, market: str) -> int:
    """按预算算能买几股，按手取整。"""
    if price <= 0 or budget <= 0:
        return 0
    lot = lot_size(market)
    qty = int(math.floor(budget / (price * lot))) * lot
    return max(0, qty)


def split_ratio(old_price: float, new_price: float) -> int:
    """价格突然按整数倍缩小，判断是不是拆股（如 1200 → 120 是 10 拆 1）。

    只认「新价 ≈ 旧价 / k」（k 为 2..50 的整数，误差 1% 内），涨上去不算。
    """
    try:
        old_price = float(old_price)
        new_price = float(new_price)
    except (TypeError, ValueError):
        return 0
    if old_price <= 0 or new_price <= 0 or new_price >= old_price:
        return 0
    k = round(old_price / new_price)
    if k < 2 or k > 50:
        return 0
    if abs(old_price / (new_price * k) - 1.0) > 0.01:
        return 0
    return int(k)


def apply_split(pos: dict[str, Any], ratio: int) -> dict[str, Any]:
    """拆股：股数 × ratio，单价 ÷ ratio，总成本不变。"""
    ratio = int(ratio or 0)
    if ratio < 2:
        return pos
    pos["qty"] = int(pos.get("qty") or 0) * ratio
    for key in ("last", "prev_close"):
        value = float(pos.get(key) or 0)
        if value > 0:
            pos[key] = round(value / ratio, 4)
    pos["split_history"] = list(pos.get("split_history") or [])[-9:] + [ratio]
    return pos
