# -*- coding: utf-8 -*-
"""fusion 授权 API 编排：scope 检查纯函数 + 跨模块只读 Quote API 守卫。

契约来源：``domains/__init__.SCOPE_CONTRACT``（banking:write / banking:read /
health:read / market:read / data:read|write:relationship / company:*）。
fusion 不另立 scope 词汇表，只做编排：

- ``check_scope`` / ``require_scope``：纯函数判定（精确匹配 + ``admin:*`` 通配，
  与各域 ``require_*`` 辅助同语义；拒绝抛 ``PermissionError``，消息格式与
  domains 一致 ``insufficient_scope: 需要 <scope>``）；
- ``ACTION_SCOPES``：fusion 动作名 → SCOPE_CONTRACT 键的映射；
- ``validate_contract``：契约漂移检查——fusion 用到的 scope 必须都在
  SCOPE_CONTRACT 里（领域契约变了，fusion 映射立刻报警）；
- ``QuoteApiGuard``：跨模块**只读** Quote API 编排——包装 ``market.QuoteAPI``
  （唯一合法跨域入口），每次调用先过 ``market:read``；只透出 catalog/quote/
  sources 三个只读方法，不暴露 MarketService 内部（禁止 import 内部结构）。

纪律：纯计算、无 IO、无网络、无 FastAPI 依赖（与 domains 同纪律）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from ..domains import SCOPE_CONTRACT, banking, healthcare, market, relationship

# ---------------------------------------------------------------------------
# scope 词汇与动作映射
# ---------------------------------------------------------------------------

#: 管理员通配（与 domains 各 require_* 辅助同语义）。
ADMIN_SCOPE = "admin:*"

#: fusion 动作名 → SCOPE_CONTRACT 键（契约来源 domains/__init__.SCOPE_CONTRACT）。
ACTION_SCOPES: dict[str, str] = {
    # banking 命令链：quote/authorize/execute 都是写，receipt/余额是读
    "banking.quote": banking.WRITE_SCOPE,        # "banking:write"
    "banking.authorize": banking.WRITE_SCOPE,
    "banking.execute": banking.WRITE_SCOPE,
    "banking.receipt": banking.READ_SCOPE,       # "banking:read"
    "banking.balance": banking.READ_SCOPE,
    # healthcare：健康数据一律 PRIVATE，读要 health:read
    "health.read": healthcare.HEALTH_READ_SCOPE,       # "health:read"
    "health.write": healthcare.HEALTH_WRITE_SCOPE,     # "health:write"
    # relationship
    "relationship.read": relationship.READ_SCOPE,      # "data:read:relationship"
    "relationship.write": relationship.WRITE_SCOPE,    # "data:write:relationship"
    # market 只读 Quote API（跨域唯一入口）
    "market.quote.read": market.READ_SCOPE,            # "market:read"
}


class FusionAuthError(ValueError):
    """fusion 授权层拒绝的一次配置/契约违约。"""


def validate_contract(contract: dict[str, str] | None = None) -> list[str]:
    """契约漂移检查：ACTION_SCOPES 用到的 scope 必须都在 SCOPE_CONTRACT。

    返回缺失的 scope 列表（空列表 = 契约未漂移）。纯函数。
    """
    table = SCOPE_CONTRACT if contract is None else contract
    missing = [scope for scope in dict.fromkeys(ACTION_SCOPES.values())
               if scope not in table]
    return missing


# ---------------------------------------------------------------------------
# scope 判定（纯函数）
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ScopeDecision:
    """一次 scope 判定结果（拒绝路径也返回对象，便于审计/测试断言）。"""

    required: str
    allowed: bool
    granted_by: str = ""     # 命中的 scope（精确名或 "admin:*"）
    reason: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {"required": self.required, "allowed": self.allowed,
                "granted_by": self.granted_by, "reason": self.reason}


def check_scope(scopes: Iterable[str] | None, required: str) -> ScopeDecision:
    """判定 ``scopes`` 是否满足 ``required``（精确匹配或 ``admin:*`` 通配）。

    纯函数，不抛异常——拒绝路径返回 ``allowed=False`` 的决策对象。
    """
    text = str(required or "").strip()
    owned = {str(s).strip() for s in (scopes or ())}
    if text and text in owned:
        return ScopeDecision(text, True, text, "exact_match")
    if ADMIN_SCOPE in owned:
        return ScopeDecision(text, True, ADMIN_SCOPE, "admin_wildcard")
    return ScopeDecision(text, False, "", "insufficient_scope")


def require_scope(scopes: Iterable[str] | None, required: str) -> None:
    """``check_scope`` 的拒绝即抛版本（与 domains require_* 同消息格式）。"""
    decision = check_scope(scopes, required)
    if not decision.allowed:
        raise PermissionError("insufficient_scope: 需要 %s" % decision.required)


def scope_for_action(action: str) -> str:
    """动作名 → scope（未知动作抛 ``FusionAuthError``，不静默放行）。"""
    try:
        return ACTION_SCOPES[str(action or "").strip()]
    except KeyError:
        raise FusionAuthError("未知 fusion 动作: %r" % action) from None


# ---------------------------------------------------------------------------
# 跨模块只读 Quote API 守卫
# ---------------------------------------------------------------------------

class QuoteApiGuard:
    """market 只读 Quote API 的 scope 守卫（跨模块只读编排）。

    包装 ``market.QuoteAPI``（Finance/Medical 跨域唯一合法入口），每次调用
    先过 ``market:read``（或 ``admin:*``）；只透出 catalog/quote/sources 三个
    只读方法——**Market 连扣款方法都没有，这里更不会有**。

    构造时校验被包装对象确实是 QuoteAPI 门面（有 catalog/quote/sources），
    防止把 MarketService（含 refresh 等 Worker 侧方法）误当只读门面传入。
    """

    READONLY_METHODS = ("catalog", "quote", "sources")

    def __init__(self, quote_api: Any, scopes: Iterable[str] | None = None) -> None:
        if not all(hasattr(quote_api, name) for name in self.READONLY_METHODS):
            raise FusionAuthError(
                "必须传入 market.QuoteAPI 只读门面（catalog/quote/sources）")
        self._api = quote_api
        self._scopes = frozenset(str(s) for s in (scopes or ()))

    @property
    def scopes(self) -> frozenset[str]:
        return self._scopes

    def _require_read(self) -> None:
        require_scope(self._scopes, market.READ_SCOPE)

    def catalog(self, query: str = "", category: str = "",
                limit: int = 100) -> list[dict[str, Any]]:
        self._require_read()
        return self._api.catalog(query=query, category=category, limit=limit)

    def quote(self, item_id: str, qty: float = 1,
              city: str = "") -> dict[str, Any]:
        self._require_read()
        return self._api.quote(item_id, qty=qty, city=city)

    def sources(self) -> list[dict[str, Any]]:
        self._require_read()
        return self._api.sources()


__all__ = [
    "ADMIN_SCOPE", "ACTION_SCOPES", "FusionAuthError",
    "validate_contract", "ScopeDecision", "check_scope", "require_scope",
    "scope_for_action", "QuoteApiGuard",
]