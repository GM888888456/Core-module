# -*- coding: utf-8 -*-
"""fusion 授权 API 测试：scope 判定纯函数、契约漂移检查、只读 Quote API 守卫。"""

import time

import pytest

from nucleus.domains import SCOPE_CONTRACT, banking, healthcare, market
from nucleus.fusion import authz
from nucleus.fusion.authz import (
    ACTION_SCOPES, QuoteApiGuard, check_scope, require_scope, scope_for_action,
    validate_contract,
)


# ---------------------------------------------------------------------------
# scope 判定（纯函数，拒绝路径也返回决策对象）
# ---------------------------------------------------------------------------

def test_check_scope_exact_and_wildcard():
    ok = check_scope({"banking:write", "health:read"}, "banking:write")
    assert ok.allowed and ok.granted_by == "banking:write"
    admin = check_scope({"admin:*"}, "health:read")
    assert admin.allowed and admin.granted_by == "admin:*"
    denied = check_scope({"health:read"}, "banking:write")
    assert not denied.allowed and denied.reason == "insufficient_scope"
    assert denied.as_dict()["required"] == "banking:write"


def test_check_scope_empty_and_none():
    assert not check_scope(set(), "banking:read").allowed
    assert not check_scope(None, "banking:read").allowed


def test_require_scope_raises_permission_error_like_domains():
    with pytest.raises(PermissionError) as excinfo:
        require_scope({"health:read"}, "banking:write")
    assert "insufficient_scope" in str(excinfo.value)
    assert "banking:write" in str(excinfo.value)
    # 与领域 require_* 同语义：有 scope 就不抛
    require_scope({"banking:write"}, "banking:write")
    require_scope({"admin:*"}, "anything:at:all")


# ---------------------------------------------------------------------------
# 契约来源：SCOPE_CONTRACT 漂移检查 + 动作映射
# ---------------------------------------------------------------------------

def test_action_scopes_all_present_in_contract():
    """fusion 用到的每个 scope 都必须在 domains 的 SCOPE_CONTRACT 里。"""
    assert validate_contract() == []
    for scope in ACTION_SCOPES.values():
        assert scope in SCOPE_CONTRACT


def test_validate_contract_detects_drift():
    missing = validate_contract(contract={"banking:write": "x"})
    assert "banking:read" in missing
    assert "health:read" in missing


def test_scope_for_action():
    assert scope_for_action("banking.execute") == banking.WRITE_SCOPE
    assert scope_for_action("health.read") == healthcare.HEALTH_READ_SCOPE
    assert scope_for_action("market.quote.read") == market.READ_SCOPE
    with pytest.raises(authz.FusionAuthError):
        scope_for_action("no.such.action")


# ---------------------------------------------------------------------------
# QuoteApiGuard：跨模块只读 Quote API 编排
# ---------------------------------------------------------------------------

def _quote_api():
    book = market.PriceBook(items=[
        market.CatalogItem(item_id="IT-cabbage", name="白菜", category="蔬菜",
                           unit="斤", base_price_cents=300),
    ])
    book.store_day("2026-12-08", {"IT-cabbage": 300}, fetched_at=time.time())
    service = market.MarketService(book)
    return market.build_quote_api(service)


def test_quote_api_guard_passes_read_with_scope():
    guard = QuoteApiGuard(_quote_api(), scopes={"market:read"})
    row = guard.quote("IT-cabbage", qty=2, city="北京")
    assert row["item_id"] == "IT-cabbage"
    assert row["total_cents"] > 0
    assert row["source"] and row["price_version"]  # 报价四要素
    assert isinstance(guard.catalog(), list)
    assert isinstance(guard.sources(), list)


def test_quote_api_guard_denies_without_scope():
    guard = QuoteApiGuard(_quote_api(), scopes={"banking:read"})
    for call in (lambda: guard.quote("IT-cabbage"),
                 lambda: guard.catalog(),
                 lambda: guard.sources()):
        with pytest.raises(PermissionError):
            call()


def test_quote_api_guard_accepts_admin_wildcard():
    guard = QuoteApiGuard(_quote_api(), scopes={"admin:*"})
    assert guard.quote("IT-cabbage")["total_cents"] > 0


def test_quote_api_guard_rejects_non_readonly_facade():
    """MarketService（含 refresh 等 Worker 侧方法）不得被当成只读门面。"""
    book = market.PriceBook()
    with pytest.raises(authz.FusionAuthError):
        QuoteApiGuard(market.MarketService(book), scopes={"market:read"})


def test_quote_api_guard_exposes_only_three_read_methods():
    public = {name for name in dir(QuoteApiGuard) if not name.startswith("_")}
    assert public <= {"READONLY_METHODS", "catalog", "quote", "sources", "scopes"}