# -*- coding: utf-8 -*-
"""market 领域测试：报价/目录只读、不扣款（无任何写资金 API）、
城市系数、缓存漂移、Worker 侧刷新、QuoteAPI 门面。

断言基于 src/nucleus/domains/market.py 真实 API。
"""
import random
import time

import pytest

from nucleus.domains import company, market


def _book(items=None):
    items = items if items is not None else [
        market.CatalogItem(item_id="IT-1", name="白菜", category="蔬菜",
                           unit="斤", base_price_cents=1000, tags=("新鲜",)),
        market.CatalogItem(item_id="IT-2", name="萝卜", category="蔬菜",
                           unit="斤", base_price_cents=800),
        market.CatalogItem(item_id="IT-3", name="苹果", category="水果",
                           unit="斤", base_price_cents=3000),
    ]
    return market.PriceBook(items=items)


class TestConstants:
    def test_domain_and_scope(self):
        assert market.DOMAIN == "market"
        assert market.READ_SCOPE == "market:read"
        assert market.TAKEOUT_MARKUP == 1.5
        assert market.STALE_DRIFT == 0.03
        assert market.CACHE_TTL == 86400

    def test_market_is_not_company(self):
        # 方案 ⑤：两个独立子域，禁止名称误映射
        assert market.DOMAIN != company.DOMAIN
        assert market.READ_SCOPE not in (company.READ_SCOPE, company.WRITE_SCOPE)
        # market 公开面没有任何公司/部门 API
        for name in ("hire", "departments", "staff_of", "monthly_report"):
            assert not hasattr(market.MarketService, name)
        # company 公开面没有任何价格/目录/报价 API
        for name in ("quote", "available", "catalog", "price_cents"):
            assert not hasattr(company.CompanyDomain, name)


# ---------------------------------------------------------------------------
# PriceBook：目录 / 城市系数 / 缓存
# ---------------------------------------------------------------------------

class TestPriceBook:
    def test_city_factor_matching_and_default(self):
        book = _book()
        assert book.city_factor("北京") == 1.12
        assert book.city_factor("北京市朝阳区") == 1.12   # 子串匹配
        assert book.city_factor("贵阳") == 0.95
        assert book.city_factor("火星") == 1.0            # 未知城市 → 默认系数
        assert book.city_factor("") == 1.0

    def test_add_item(self):
        book = _book()
        item = market.CatalogItem(item_id="IT-9", name="黄瓜", category="蔬菜",
                                  unit="斤", base_price_cents=500)
        assert book.add_item(item).item_id == "IT-9"
        assert "IT-9" in book.items

    def test_latest_day_picks_freshest(self):
        book = _book()
        book.store_day("2026-12-01", {"IT-1": 900}, fetched_at=100.0)
        book.store_day("2026-12-02", {"IT-1": 1000}, fetched_at=200.0)
        day_key, day = book.latest_day()
        assert day_key == "2026-12-02"
        assert day["prices"]["IT-1"] == 1000

    def test_price_cents_fresh_is_xinfadi(self):
        book = _book()
        now = time.time()
        book.store_day("2026-12-08", {"IT-1": 1000}, fetched_at=now - 10)
        cents, source, quoted_at = book.price_cents("IT-1", now=now)
        assert (cents, source) == (1000, "xinfadi")
        assert quoted_at == pytest.approx(now - 10)

    def test_price_cents_stale_uses_deterministic_drift(self):
        book = _book()
        now = time.time()
        book.store_day("2026-12-01", {"IT-1": 1000}, fetched_at=now - market.CACHE_TTL - 100)
        cents, source, _quoted_at = book.price_cents("IT-1", now=now)
        expected_drift = random.Random("2026-12-01:IT-1").uniform(
            -market.STALE_DRIFT, market.STALE_DRIFT)
        assert source == "cache_drift"
        assert cents == int(1000 * (1 + expected_drift))   # ±3% 漂移，确定性可复算
        assert abs(cents - 1000) <= 30

    def test_price_cents_explicit_stale_flag_drifts_too(self):
        book = _book()
        now = time.time()
        book.store_day("2026-12-08", {"IT-1": 1000}, fetched_at=now - 1, stale=True)
        _cents, source, _at = book.price_cents("IT-1", now=now)
        assert source == "cache_drift"

    def test_price_cents_without_cache_or_item_raises(self):
        book = _book()
        with pytest.raises(market.MarketError):
            book.price_cents("IT-1")                       # 无缓存拒绝（不自己联网）
        book.store_day("2026-12-08", {"IT-1": 1000}, fetched_at=time.time())
        with pytest.raises(market.MarketError):
            book.price_cents("IT-UNKNOWN")                 # 目录无此品


# ---------------------------------------------------------------------------
# MarketService：Worker 侧刷新 + Runtime 只读答案
# ---------------------------------------------------------------------------

class _FakeWorker:
    def __init__(self):
        self.tasks = []

    def submit(self, fn):
        self.tasks.append(fn)
        return "job-%d" % len(self.tasks)


class TestMarketService:
    def test_refresh_without_worker_refuses(self):
        svc = market.MarketService(book=_book())
        with pytest.raises(market.MarketError):
            svc.refresh(lambda: {"IT-1": 1})   # 无 Worker：拒绝在 Runtime 里联网

    def test_refresh_delegates_to_worker_and_absorbs(self):
        book = _book()
        worker = _FakeWorker()
        svc = market.MarketService(book=book, worker=worker)
        out = svc.refresh(lambda: {"IT-1": 1500, "IT-2": 900})
        assert out == {"ok": True, "submitted": True, "note": "网络请求已进 Worker"}
        assert len(worker.tasks) == 1            # 只提交，不等待
        for fn in worker.tasks:                  # Worker 里跑完回传落缓存
            fn()
        day_key = time.strftime("%Y-%m-%d")
        assert book.cache[day_key]["prices"] == {"IT-1": 1500, "IT-2": 900}

    def test_available_catalog_search(self):
        svc = market.MarketService(book=_book())
        assert [r["name"] for r in svc.available("白")] == ["白菜"]
        assert len(svc.available(category="蔬菜")) == 2
        assert len(svc.available(category="水果")) == 1
        assert len(svc.available("新鲜")) == 1            # 标签也参与检索
        assert len(svc.available("新鲜", limit=1)) == 1
        assert svc.available("不存在的东西") == []

    def test_quote_reads_only_no_debit(self):
        book = _book()
        book.store_day("2026-12-08", {"IT-1": 1000}, fetched_at=time.time())
        svc = market.MarketService(book=book)
        quote = svc.quote("IT-1", qty=3, city="北京")
        assert quote.unit_price_cents == 1120          # 1000 × 1.12
        assert quote.total_cents == 3360               # 只报价，不扣款
        assert quote.city_factor == 1.12
        assert quote.source == "xinfadi"
        assert quote.quote_id.startswith("QU-")
        assert quote.quoted_at > 0
        assert quote.price_version == "2026-12-08"
        assert book.cache["2026-12-08"]["prices"]["IT-1"] == 1000  # 缓存原封不动

    def test_quote_validation(self):
        book = _book()
        book.store_day("2026-12-08", {"IT-1": 1000}, fetched_at=time.time())
        svc = market.MarketService(book=book)
        with pytest.raises(market.MarketError):
            svc.quote("IT-UNKNOWN")
        # 现状行为（见交付报告）：qty=0 经 `float(qty or 1)` 变成 1 而非报错
        zero = svc.quote("IT-1", qty=0)
        assert zero.qty == 1.0 and zero.total_cents == 1000
        with pytest.raises(market.MarketError):
            svc.quote("IT-1", qty=-2)

    def test_sources_and_mark_stale(self):
        book = _book()
        svc = market.MarketService(book=book)
        assert svc.sources() == []                     # 无缓存：无来源
        book.store_day("2026-12-08", {"IT-1": 1000}, fetched_at=time.time())
        sources = svc.sources()
        assert len(sources) == 1
        assert sources[0]["source"] == "xinfadi" and sources[0]["stale"] is False
        svc.mark_stale(reason="刷新失败")
        assert svc.sources()[0]["stale"] is True
        quote = svc.quote("IT-1")
        assert quote.source == "cache_drift"
        assert quote.price_version.endswith("-drift")

    def test_no_debit_api_surface(self):
        """Market 连扣款方法都不提供（方案 ④ 第 2 条）。"""
        forbidden = ("charge", "deduct", "debit", "pay", "withdraw", "transfer",
                     "settle", "apply", "refund", "bill", "invoice")
        surface = {n for n in dir(market.MarketService) if not n.startswith("_")}
        assert not (surface & set(forbidden)), surface & set(forbidden)
        quote_api_surface = {n for n in dir(market.QuoteAPI) if not n.startswith("_")}
        assert quote_api_surface == {"catalog", "quote", "sources"}


# ---------------------------------------------------------------------------
# 跨域只读 QuoteAPI + scope
# ---------------------------------------------------------------------------

class TestQuoteApi:
    def _service(self):
        book = _book()
        book.store_day("2026-12-08", {"IT-1": 1000}, fetched_at=time.time())
        return market.MarketService(book=book)

    def test_quote_api_delegates_readonly(self):
        api = market.build_quote_api(self._service())
        assert isinstance(api, market.QuoteAPI)
        catalog = api.catalog("白菜")
        assert catalog and catalog[0]["item_id"] == "IT-1"
        quote = api.quote("IT-1", qty=2)
        assert quote["total_cents"] == 2000
        assert isinstance(quote, dict)
        assert api.sources()[0]["day"] == "2026-12-08"

    def test_require_market_read(self):
        market.require_market_read({"market:read"})
        market.require_market_read({"admin:*"})
        with pytest.raises(PermissionError):
            market.require_market_read({"market:write"})
        with pytest.raises(PermissionError):
            market.require_market_read(set())