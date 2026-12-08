# -*- coding: utf-8 -*-
"""Market 子域（方案 5.5）：价格目录 / 城市系数 / 缓存 → MarketService。

⚠️ **Market ≠ Company**：本模块只管「市场物价」子域（DOMAIN="market"）；
公司组织/人员/招聘/报表在 ``company.py``（DOMAIN="company"），是两个独立子域，
禁止任何「market 即 company」的名称误映射（方案 ⑤）。

从 Market 插件（pricing.py / nexus.py 目录与缓存部分）原生迁入。

硬约束（方案 ④）：

1. **网络请求进 Worker、不阻塞 Runtime**：``MarketService.refresh(fetcher)``
   把抓取动作交给注入的 ``worker.submit(fetcher)``；``tick()`` 只做纯计算
   （缓存 + 城市系数 + 过期漂移 ±3%），事件循环里随便调。
2. Market 只回答四件事：**有什么**（catalog/available）、**报价**（quote）、
   **来源**（source）、**时间**（quoted_at）。本模块**不存在任何扣款 API**——
   扣款是 Banking 域的事，Market 连方法都不提供。
3. 跨域价格一律走只读 **Quote API**（``build_quote_api`` 返回的 ``QuoteAPI``
   门面，只有 catalog/quote/sources 三个只读方法）；Finance/Medical
   **禁止 import 本模块内部**（PriceBook/CITY_FACTORS 等不算公开契约）。
4. 药价/菜价刷新失败不重试：用昨日缓存 ±3% 漂移（与插件 2026-11-14 口径一致）。
"""

from __future__ import annotations

import random
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from amo_data.domains import ids
from amo_data.domains.banking import to_cents

DOMAIN = "market"
READ_SCOPE = "market:read"

#: 外卖加工系数（菜价 ×1.5 是餐饮毛利+加工，插件 2026-11-14 口径）。
TAKEOUT_MARKUP = 1.5
#: 刷新失败时的缓存漂移上限（±3%）。
STALE_DRIFT = 0.03
#: 缓存有效期（秒）：一天。
CACHE_TTL = 86400

#: 城市食品价格指数系数（公开 CPI 口径维护，代码不编价格）。
DEFAULT_CITY_FACTORS: dict[str, float] = {
    "北京": 1.12, "上海": 1.10, "广州": 1.05, "深圳": 1.08,
    "杭州": 1.03, "成都": 0.98, "武汉": 0.97, "贵阳": 0.95,
    "默认": 1.00,
}


class MarketError(ValueError):
    """Market 子域拒绝的一次操作。"""


# ---------------------------------------------------------------------------
# 目录与报价（只读答案：有什么 / 报价 / 来源 / 时间）
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class CatalogItem:
    item_id: str
    name: str
    category: str
    unit: str
    base_price_cents: int      # 基准价（新发地口径，元→分）
    tags: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "item_id": self.item_id, "name": self.name, "category": self.category,
            "unit": self.unit, "base_price_cents": self.base_price_cents,
            "tags": list(self.tags),
        }


@dataclass(frozen=True)
class PriceQuote:
    """一次报价。四要素齐全：价格、来源、时间、版本——缺一即契约违约。"""

    quote_id: str
    item_id: str
    name: str
    qty: float
    unit_price_cents: int
    total_cents: int
    city: str
    city_factor: float
    source: str                # 来源（xinfadi / city_index / cache_drift）
    quoted_at: float           # 报价时间
    price_version: str         # 价格版本（缓存日期 + 漂移标记）

    def as_dict(self) -> dict[str, Any]:
        return {
            "quote_id": self.quote_id, "item_id": self.item_id, "name": self.name,
            "qty": self.qty, "unit_price_cents": self.unit_price_cents,
            "total_cents": self.total_cents, "city": self.city,
            "city_factor": self.city_factor, "source": self.source,
            "quoted_at": self.quoted_at, "price_version": self.price_version,
        }


class PriceBook:
    """目录 + 城市系数 + 缓存。纯数据，无 IO；持久化由路由层负责。"""

    def __init__(self, items: list[CatalogItem] | None = None,
                 city_factors: dict[str, float] | None = None) -> None:
        self._lock = threading.RLock()
        self.items: dict[str, CatalogItem] = {}
        for item in items or []:
            self.items[item.item_id] = item
        self.city_factors = dict(DEFAULT_CITY_FACTORS, **(city_factors or {}))
        #: {date_key: {"prices": {item_id: cents}, "fetched_at": float, "stale": bool}}
        self.cache: dict[str, dict[str, Any]] = {}

    def add_item(self, item: CatalogItem) -> CatalogItem:
        with self._lock:
            self.items[item.item_id] = item
        return item

    def city_factor(self, city: str) -> float:
        text = str(city or "").strip()
        for name, factor in self.city_factors.items():
            if name != "默认" and name in text:
                return float(factor)
        return float(self.city_factors.get("默认", 1.0))

    def store_day(self, day_key: str, prices: dict[str, int],
                  fetched_at: float | None = None, stale: bool = False) -> None:
        with self._lock:
            self.cache[day_key] = {
                "prices": {str(k): int(v) for k, v in prices.items()},
                "fetched_at": float(fetched_at if fetched_at is not None else time.time()),
                "stale": bool(stale),
            }

    def latest_day(self) -> tuple[str, dict[str, Any]] | None:
        with self._lock:
            if not self.cache:
                return None
            key = max(self.cache, key=lambda k: self.cache[k].get("fetched_at") or 0)
            return key, dict(self.cache[key])

    def price_cents(self, item_id: str, now: float | None = None) -> tuple[int, str, float]:
        """当前价（分）+ 来源 + 报价时间。无缓存/过期 → 用最近缓存 ±3% 漂移。"""
        moment = float(now if now is not None else time.time())
        latest = self.latest_day()
        if latest is None:
            raise MarketError("价格缓存为空：先由 Worker 刷新，Market 不自己联网")
        day_key, day = latest
        prices = day.get("prices") or {}
        if item_id not in prices:
            raise MarketError("目录无此品: %r" % item_id)
        base = int(prices[item_id])
        fresh = (moment - float(day.get("fetched_at") or 0)) <= CACHE_TTL
        if fresh and not day.get("stale"):
            return base, "xinfadi", float(day.get("fetched_at") or moment)
        # 过期/刷新失败：昨天缓存 ±3% 漂移（不重试，插件口径）
        drift = random.Random("%s:%s" % (day_key, item_id)).uniform(-STALE_DRIFT, STALE_DRIFT)
        drifted = int(base * (1 + drift))
        return max(0, drifted), "cache_drift", float(day.get("fetched_at") or moment)


# ---------------------------------------------------------------------------
# MarketService：网络进 Worker，Runtime 只做纯计算
# ---------------------------------------------------------------------------

class MarketService:
    """Market 子域服务门面。

    - ``refresh(fetcher)``：把联网抓取（新发地/CPI/金价）交给 ``worker.submit``；
      ``fetcher`` 是**已在 Worker 里跑**的 callable，返回 ``{item_id: cents}``。
      MarketService 自己绝不发网络请求。
    - ``tick()``：纯计算——从缓存出目录与报价；事件循环里安全。
    - 公开面只有 ``available`` / ``quote`` / ``sources``：回答
      「有什么 / 报价 / 来源 / 时间」。**没有扣款方法**，也不会有。
    """

    def __init__(self, book: PriceBook | None = None,
                 worker: Any | None = None) -> None:
        self.book = book or PriceBook()
        #: 注入的 Worker（duck-type：需有 ``submit(callable)``）。None 时
        #: refresh 拒绝执行而不是阻塞 Runtime。
        self.worker = worker

    # ---- Worker 侧刷新（网络在这里，不在 Runtime） ----

    def refresh(self, fetcher: Callable[[], dict[str, int]]) -> dict[str, Any]:
        """把抓取动作提交给 Worker。返回提交状态，不等待结果。"""
        if self.worker is None or not hasattr(self.worker, "submit"):
            raise MarketError("无 Worker：拒绝在 Runtime 里联网")
        self.worker.submit(lambda: self._absorb(fetcher()))
        return {"ok": True, "submitted": True, "note": "网络请求已进 Worker"}

    def _absorb(self, prices: dict[str, int]) -> dict[str, Any]:
        """Worker 回传落缓存（纯计算）。"""
        day_key = time.strftime("%Y-%m-%d")
        self.book.store_day(day_key, prices or {})
        return {"ok": True, "day": day_key, "items": len(prices or {})}

    def mark_stale(self, reason: str = "") -> None:
        """刷新失败标记：后续报价走昨日缓存 ±3% 漂移，不重试。"""
        latest = self.book.latest_day()
        if latest is None:
            return
        day_key, day = latest
        day["stale"] = True
        self.book.store_day(day_key, day.get("prices") or {},
                            fetched_at=day.get("fetched_at"), stale=True)

    # ---- Runtime 侧只读答案 ----

    def available(self, query: str = "", category: str = "",
                  limit: int = 100) -> list[dict[str, Any]]:
        """有什么：目录检索（名称/标签/品类）。"""
        text = str(query or "").strip().lower()
        cat = str(category or "").strip()
        rows: list[dict[str, Any]] = []
        for item in self.book.items.values():
            if cat and item.category != cat:
                continue
            if text and not (text in item.name.lower()
                             or any(text in t.lower() for t in item.tags)):
                continue
            rows.append(item.as_dict())
        rows.sort(key=lambda r: r["name"])
        return rows[: max(1, int(limit))]

    def quote(self, item_id: str, qty: float = 1, city: str = "") -> PriceQuote:
        """报价：单价 = 缓存价 × 城市系数；带来源与时间。只报不扣。"""
        item = self.book.items.get(str(item_id or ""))
        if item is None:
            raise MarketError("目录无此品: %r" % item_id)
        quantity = float(qty or 1)
        if quantity <= 0:
            raise MarketError("数量必须为正")
        base_cents, source, quoted_at = self.book.price_cents(item.item_id)
        factor = self.book.city_factor(city)
        unit_cents = max(0, int(round(base_cents * factor)))
        total_cents = int(round(unit_cents * quantity))
        day_key = (self.book.latest_day() or ("", {}))[0] or "none"
        return PriceQuote(
            quote_id=ids.new_id("QU"), item_id=item.item_id, name=item.name,
            qty=quantity, unit_price_cents=unit_cents, total_cents=total_cents,
            city=str(city or "默认") or "默认", city_factor=factor,
            source=source, quoted_at=quoted_at,
            price_version="%s%s" % (day_key, "-drift" if source == "cache_drift" else ""),
        )

    def sources(self) -> list[dict[str, Any]]:
        """来源与时间：缓存来自哪天、是否漂移。"""
        latest = self.book.latest_day()
        if latest is None:
            return []
        day_key, day = latest
        return [{
            "source": "cache_drift" if day.get("stale") else "xinfadi",
            "day": day_key,
            "fetched_at": day.get("fetched_at"),
            "stale": bool(day.get("stale")),
        }]


# ---------------------------------------------------------------------------
# 跨域只读 Quote API（Finance / Medical 唯一合法入口）
# ---------------------------------------------------------------------------

class QuoteAPI:
    """只读门面：只有 catalog / quote / sources 三个方法。

    Finance（药价/菜价）与 Medical（药价三件套的 quoted_at/source）只允许
    拿这个门面对话；``PriceBook`` / ``DEFAULT_CITY_FACTORS`` 等内部结构
    不属于公开契约，**禁止直接 import**。
    """

    def __init__(self, service: MarketService) -> None:
        self._service = service

    def catalog(self, query: str = "", category: str = "",
                limit: int = 100) -> list[dict[str, Any]]:
        return self._service.available(query=query, category=category, limit=limit)

    def quote(self, item_id: str, qty: float = 1, city: str = "") -> dict[str, Any]:
        return self._service.quote(item_id, qty=qty, city=city).as_dict()

    def sources(self) -> list[dict[str, Any]]:
        return self._service.sources()


def build_quote_api(service: MarketService) -> QuoteAPI:
    """构造跨域只读 Quote API（唯一合法跨域入口）。"""
    return QuoteAPI(service)


def require_market_read(scopes: frozenset[str] | set[str]) -> None:
    if READ_SCOPE in scopes or "admin:*" in scopes:
        return
    raise PermissionError("insufficient_scope: 需要 %s" % READ_SCOPE)


__all__ = [
    "DOMAIN", "READ_SCOPE", "TAKEOUT_MARKUP", "STALE_DRIFT", "CACHE_TTL",
    "DEFAULT_CITY_FACTORS", "MarketError",
    "CatalogItem", "PriceQuote", "PriceBook",
    "MarketService", "QuoteAPI", "build_quote_api", "require_market_read",
]