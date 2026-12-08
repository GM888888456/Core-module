# -*- coding: utf-8 -*-
"""fusion 编排层：跨模块命令链编排 + 领域事件路由（方案 5.2–5.5 融合核心）。

三个编排器，全部**纯计算、无 IO、无网络、无 FastAPI 依赖**（与 domains 同纪律）：

1. ``BankingChainOrchestrator``：banking 命令链 ``quote → authorize → execute →
   receipt`` 的跨模块编排——每步先过 scope（写要 ``banking:write``、读回执要
   ``banking:read``，契约来源 SCOPE_CONTRACT），成功后向 ``FusionEventBus``
   投递步骤事件；重放（同幂等键/同报价重复 execute）**不二次扣款、不重复发事件**。
2. ``MedicalChainOrchestrator``：healthcare 治疗链
   ``MedicalQuoteCreated → FinanceAuthorizationRequested → PaymentReceipt →
   TreatmentExecuted`` 的跨域编排——按 healthcare 的「授权 API 协作」约定，
   把 ``finance_authorize`` / ``finance_settle`` 回调**接到 banking 命令链上**
   （回调带 scope 双检 + 幂等重放感知），REAL 模式必须有真实回执才出
   ``TreatmentExecuted``，SIMULATED 模式不动真钱；payer_person_id 在 fusion
   边界过统一 ID 断言（只引用不铸造）。
3. ``RelationshipEventBridge``：relationship 域的 ``RelationshipChanged``
   领域事件路由到 fusion 总线——领域层只有内部事件列表、没有订阅回调（领域
   缺口，见交付报告），fusion 用「轮询 + event_id 去重」做**幂等同步**：
   重复 sync 不重复投递。

缺口适配原则：领域模块缺什么能力，fusion 在编排层适配（回调注入/缓存/去重），
**不改领域模块**。
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Iterable

from ..domains import banking, healthcare, ids, relationship
from . import authz, identity
from .events import (
    FusionEvent, FusionEventBus,
    RELATIONSHIP_CHANGED, BANKING_QUOTE_CREATED, BANKING_AUTHORIZED,
    BANKING_EXECUTED, BANKING_RECEIPT_ISSUED,
    SOURCE_BANKING, SOURCE_HEALTHCARE, SOURCE_RELATIONSHIP,
)


class FusionError(ValueError):
    """fusion 编排层拒绝的一次操作（编排前置条件不满足）。"""


# ---------------------------------------------------------------------------
# Banking 命令链编排：quote → authorize → execute → receipt
# ---------------------------------------------------------------------------

#: banking 链步骤 → 事件类型（顺序即契约）。
BANKING_STEP_EVENTS = {
    "quote": BANKING_QUOTE_CREATED,
    "authorize": BANKING_AUTHORIZED,
    "execute": BANKING_EXECUTED,
    "receipt": BANKING_RECEIPT_ISSUED,
}


class BankingChainOrchestrator:
    """banking 命令链的 fusion 编排（scope 检查 + 事件路由 + 幂等重放）。

    领域状态机（``BankingCommandChain``）仍是唯一资金变更权威；本类只做：

    - **scope 编排**：quote/authorize/execute 要 ``banking:write``，
      receipt/chain_summary 要 ``banking:read``（纯函数判定，拒绝抛
      ``PermissionError``）；
    - **事件路由**：每个成功步骤向总线投递一条 ``FusionEvent``
      （chain_id=quote_id）；失败步骤投递 ``ok=False`` 事件，**不假装成功**；
    - **幂等重放**：同幂等键重复 quote / 同报价重复 execute 返回首次结果
      （``replayed=True``），不二次扣款、不重复发事件（领域层幂等 + fusion
      事件去重双防线）。

    线程安全（RLock）；无 IO。
    """

    def __init__(self, chain: banking.BankingCommandChain | None = None,
                 bus: FusionEventBus | None = None) -> None:
        self.chain = chain if chain is not None \
            else banking.BankingCommandChain(banking.BankingLedger())
        self.bus = bus if bus is not None else FusionEventBus()
        self._lock = threading.RLock()
        self._quote_by_key: dict[str, str] = {}        # 幂等键 → quote_id（重放判定）
        self._auth_by_quote: dict[str, dict] = {}      # quote_id → 首次授权结果
        self._execute_by_quote: dict[str, dict] = {}   # quote_id → 首次执行结果
        self._emitted: dict[tuple[str, str], FusionEvent] = {}  # (链,步骤) → 事件

    # ---- 事件发射（按 (链, 步骤) 去重：重放不重复发事件） ----

    def _emit(self, chain_id: str, step: str, payload: dict[str, Any], *,
              ok: bool = True, reason: str = "") -> FusionEvent:
        """投递一条 banking 链步骤事件；同 (chain_id, step) 只发一次。"""
        with self._lock:
            cached = self._emitted.get((chain_id, step))
            if cached is not None:
                return cached
            event = FusionEvent(
                event_id=ids.new_id("EV"),
                event_type=BANKING_STEP_EVENTS[step],
                source_domain=SOURCE_BANKING,
                chain_id=chain_id, step=step,
                occurred_at=time.time(),
                payload=dict(payload, ok=ok, reason=reason),
            )
            self._emitted[(chain_id, step)] = event
        self.bus.publish(event)
        return event

    # ---- quote ----

    def quote(self, amount: Any, *, reason: str = "", payee: str = "",
              idempotency_key: str = "",
              scopes: Iterable[str] = frozenset()) -> dict[str, Any]:
        """报价（需要 ``banking:write``）。同幂等键重放返回原报价，不新建。"""
        authz.require_scope(scopes, banking.WRITE_SCOPE)
        quote = self.chain.quote(amount, reason=reason, payee=payee,
                                 idempotency_key=idempotency_key)
        key = quote.idempotency_key
        with self._lock:
            replayed = key in self._quote_by_key
            if not replayed:
                self._quote_by_key[key] = quote.quote_id
        if replayed:
            return {"ok": True, "replayed": True,
                    "quote": quote.as_dict(), "event_id": ""}
        event = self._emit(quote.quote_id, "quote", {"quote": quote.as_dict()})
        return {"ok": True, "replayed": False,
                "quote": quote.as_dict(), "event_id": event.event_id}

    # ---- authorize ----

    def authorize(self, quote_id: str, approved_by: str, note: str = "", *,
                  scopes: Iterable[str] = frozenset()) -> dict[str, Any]:
        """授权（需要 ``banking:write``）。已授权报价重放返回首次授权记录。"""
        authz.require_scope(scopes, banking.WRITE_SCOPE)
        quote = self.chain.get_quote(quote_id)
        if quote is None:
            raise FusionError("unknown quote: %r" % quote_id)
        with self._lock:
            cached = self._auth_by_quote.get(quote.quote_id)
        if cached is not None and quote.status in ("AUTHORIZED", "EXECUTED", "RECEIPTED"):
            return dict(cached, replayed=True)
        if quote.status != "QUOTED":
            # 其他状态（FAILED/CANCELLED/外部授权过的 AUTHORIZED）交给领域
            # 状态机裁决：该拒就拒（ChainStateError），fusion 不替它圆谎。
            auth = self.chain.authorize(quote.quote_id, approved_by, note=note)
            result = {"ok": True, "replayed": True,
                      "authorization_id": auth.auth_id, "quote_id": quote.quote_id,
                      "event_id": ""}
            with self._lock:
                self._auth_by_quote.setdefault(quote.quote_id, result)
            return result
        auth = self.chain.authorize(quote.quote_id, approved_by, note=note)
        event = self._emit(quote.quote_id, "authorize",
                           {"authorization_id": auth.auth_id,
                            "approved_by": auth.approved_by})
        result = {"ok": True, "replayed": False,
                  "authorization_id": auth.auth_id, "quote_id": quote.quote_id,
                  "event_id": event.event_id}
        with self._lock:
            self._auth_by_quote[quote.quote_id] = result
        return result

    # ---- execute（唯一动钱的一步） ----

    def execute(self, quote_id: str, account_id: str, kind: str = "expense", *,
                scopes: Iterable[str] = frozenset()) -> dict[str, Any]:
        """执行扣款（需要 ``banking:write``）。

        重放语义：已执行报价重复 execute 返回首次结果（``replayed=True``），
        **不二次扣款**；余额不足等失败投递 ``ok=False`` 事件并原样返回
        领域结果（失败不假装成功）。
        """
        authz.require_scope(scopes, banking.WRITE_SCOPE)
        quote = self.chain.get_quote(quote_id)
        if quote is None:
            raise FusionError("unknown quote: %r" % quote_id)
        with self._lock:
            cached = self._execute_by_quote.get(quote.quote_id)
        if cached is not None and quote.status in ("EXECUTED", "RECEIPTED"):
            return dict(cached, replayed=True)
        result = self.chain.execute(quote.quote_id, account_id, kind=kind)
        if result.get("ok"):
            event = self._emit(quote.quote_id, "execute",
                               {"tx_id": result.get("tx_id", ""),
                                "amount_cents": result.get("amount_cents"),
                                "balance_cents": result.get("balance_cents"),
                                "receipt": result.get("receipt") or {}})
            self._emit(quote.quote_id, "receipt",
                       {"receipt": result.get("receipt") or {}})
            with self._lock:
                self._execute_by_quote[quote.quote_id] = dict(result)
            return dict(result, replayed=False, event_id=event.event_id)
        self._emit(quote.quote_id, "execute",
                   {"reason": str(result.get("reason") or "")},
                   ok=False, reason=str(result.get("reason") or ""))
        return dict(result, replayed=False)

    # ---- receipt / 查询 ----

    def receipt(self, quote_id: str, *,
                scopes: Iterable[str] = frozenset()) -> dict[str, Any]:
        """取回执（需要 ``banking:read``）。只读，不动钱。"""
        authz.require_scope(scopes, banking.READ_SCOPE)
        receipt = self.chain.receipt(quote_id)
        if receipt is None:
            return {"ok": False, "reason": "无回执", "receipt": None}
        return {"ok": True, "receipt": receipt.as_dict()}

    def chain_summary(self, quote_id: str, *,
                      scopes: Iterable[str] = frozenset()) -> list[str]:
        """命令链进度（需要 ``banking:read``）：quote/authorize/execute/receipt。"""
        authz.require_scope(scopes, banking.READ_SCOPE)
        return self.chain.chain_summary(quote_id)


# ---------------------------------------------------------------------------
# Healthcare 治疗链编排：接 banking 回调 + 模式隔离 + 统一 ID 断言
# ---------------------------------------------------------------------------

#: fusion 私有字段：报价的**可信金额（分）**。随 quote 流入回调 request，
#: 回调只认它、不认领域从 total_cents/amount 提取的金额（见下方缺口说明）。
FUSION_AMOUNT_CENTS_KEY = "_fusion_amount_cents"


def _normalize_medical_quote(quote: dict[str, Any]) -> dict[str, Any]:
    """医疗报价归一（fusion 适配领域缺口，不改领域模块）。

    缺口：``healthcare.TreatmentChain.run`` 目前对 ``total_cents``（字段名即
    「分」，与 ``visit_quote`` 输出同口径）又做了一次 ``to_cents()``——金额被
    放大 100 倍（50 元报价变 5000 元）；领域侧已按其测试预期在修。fusion
    **不赌任何一种口径**：

    - ``total_cents`` 给了：按字段名口径直接当**分**；只给 ``amount``：按**元**
      口径 to_cents；
    - 归一后同时写入 ``total_cents``（分，int）与 ``amount``（元，Decimal），
      两种口径的领域实现都能拿到自洽值；
    - 可信金额另存 ``FUSION_AMOUNT_CENTS_KEY`` 私有字段，资金回调只认它——
      无论领域修不修，banking 扣款金额都以 fusion 归一结果为准。
    """
    normalized = dict(quote or {})
    raw_cents = normalized.get("total_cents")
    if raw_cents is not None:
        try:
            cents = int(str(raw_cents).strip())
        except (TypeError, ValueError):
            raise FusionError("医疗报价 total_cents 不是整数分: %r" % raw_cents) from None
    else:
        cents = banking.to_cents(normalized.get("amount", 0))
        if cents is None:
            raise FusionError("医疗报价金额不对: %r" % normalized.get("amount"))
    if cents <= 0:
        raise FusionError("医疗报价金额必须为正")
    normalized["total_cents"] = cents
    normalized["amount"] = banking.from_cents(cents)  # Decimal 元（无 float）
    normalized[FUSION_AMOUNT_CENTS_KEY] = cents
    return normalized


def _request_amount_cents(request: dict[str, Any]) -> int:
    """回调侧的可信金额（分）：只读 fusion 私有字段，兜底才用领域提取值。"""
    quote = request.get("quote") or {}
    raw = quote.get(FUSION_AMOUNT_CENTS_KEY)
    if raw is not None:
        try:
            return int(raw)
        except (TypeError, ValueError):
            pass
    return int(request.get("amount_cents") or 0)


class MedicalChainOrchestrator:
    """治疗链的跨域编排（healthcare × banking）。

    按 healthcare「授权 API 协作」约定注入 ``finance_authorize`` /
    ``finance_settle`` 回调（本类实现，接到 ``BankingChainOrchestrator`` 上）：

    - REAL 模式：run 前置要求 ``banking:write``；回调内再双检；必须有**真实
      回执**（simulated=False）才允许 ``TreatmentExecuted``（由 healthcare
      状态机保证，fusion 不绕过）；
    - SIMULATED 模式：不动真钱，不需要 banking scope；
    - 重放：同 ``idempotency_key`` 重复 run 返回首次结果（不重跑、不二次扣款）；
      回调自身也幂等（授权/回执按幂等键缓存）；
    - ``payer_person_id`` 过 ``identity.assert_person_reference``（统一 ID：
      只引用，非法即拒）；
    - 结果读取（``get_result`` / ``list_results``）要 ``health:read``
      （健康数据一律 PRIVATE）。
    """

    def __init__(self,
                 banking_flow: BankingChainOrchestrator | None = None,
                 bus: FusionEventBus | None = None, *,
                 account_resolver: Callable[[dict[str, Any]], str] | None = None,
                 approver: str = "medical-fusion",
                 medical_reason: str = "医疗缴费") -> None:
        self.banking = banking_flow if banking_flow is not None \
            else BankingChainOrchestrator()
        self.bus = bus if bus is not None else self.banking.bus
        self._account_resolver = account_resolver
        self._approver = str(approver or "medical-fusion")
        self._medical_reason = str(medical_reason or "医疗缴费")
        self._lock = threading.RLock()
        self._results: dict[str, healthcare.TreatmentChainResult] = {}
        self._authorize_by_key: dict[str, dict] = {}   # 幂等键 → 授权记录
        self._receipt_by_key: dict[str, dict] = {}     # 幂等键 → 回执（重放用）
        self._emitted: dict[tuple[str, str], FusionEvent] = {}

    # ---- 跑链 ----

    def run(self, quote: dict[str, Any], *,
            mode: str = healthcare.MODE_REAL, idempotency_key: str = "",
            payer_person_id: str = "", treatment_id: str | None = None,
            scopes: Iterable[str] = frozenset()) -> healthcare.TreatmentChainResult:
        """跑一条治疗链（REAL 模式会真实扣款，需要 ``banking:write``）。"""
        domain_mode = str(mode or healthcare.MODE_REAL).upper()
        if domain_mode not in healthcare.DOMAIN_MODES:
            raise FusionError("未知 domain mode: %r" % mode)
        # 统一 ID：payer 只引用、不铸造；非法直接拒（fusion 边界断言）
        if payer_person_id:
            identity.assert_person_reference(payer_person_id)
        key = str(idempotency_key or "").strip()
        if key:
            with self._lock:
                cached = self._results.get(key)
            if cached is not None:
                return cached  # 重放：返回首次结果，不重跑、不二次扣款
        if domain_mode == healthcare.MODE_REAL:
            authz.require_scope(scopes, banking.WRITE_SCOPE)
            if self._account_resolver is None:
                raise FusionError("REAL 模式必须注入 account_resolver（账户路由）")
        chain = healthcare.TreatmentChain(
            lambda request: self._finance_authorize(request, scopes),
            lambda request: self._finance_settle(request, scopes),
        )
        # 归一金额口径（领域缺口适配，见 _normalize_medical_quote）
        result = chain.run(_normalize_medical_quote(quote), mode=domain_mode,
                           idempotency_key=key,
                           payer_person_id=payer_person_id,
                           treatment_id=treatment_id)
        with self._lock:
            self._results[result.chain_id] = result
        self._publish_chain(result)
        return result

    # ---- 结果读取（health:read） ----

    def get_result(self, chain_id: str, *,
                   scopes: Iterable[str] = frozenset()
                   ) -> healthcare.TreatmentChainResult | None:
        authz.require_scope(scopes, healthcare.HEALTH_READ_SCOPE)
        with self._lock:
            return self._results.get(str(chain_id or ""))

    def list_results(self, *, scopes: Iterable[str] = frozenset()
                     ) -> tuple[healthcare.TreatmentChainResult, ...]:
        authz.require_scope(scopes, healthcare.HEALTH_READ_SCOPE)
        with self._lock:
            return tuple(self._results.values())

    # ---- banking 回调（授权 API 协作，幂等重放感知） ----

    def _finance_authorize(self, request: dict[str, Any],
                           scopes: Iterable[str]) -> dict[str, Any]:
        try:
            authz.require_scope(scopes, banking.WRITE_SCOPE)
        except PermissionError as exc:
            return {"ok": False, "reason": str(exc)}
        key = str(request.get("idempotency_key") or "")
        with self._lock:
            cached = self._authorize_by_key.get(key)
        if cached is not None:
            return {"ok": True, "authorization_id": cached["authorization_id"],
                    "replayed": True}
        try:
            # 金额走 fusion 归一后的可信口径（分 → Decimal 元，无 float）：
            # 不依赖领域从 total_cents/amount 提取的金额（领域缺口，见上）。
            quoted = self.banking.quote(
                banking.from_cents(_request_amount_cents(request)),
                reason=self._medical_reason,
                payee=str((request.get("quote") or {}).get("payee") or ""),
                idempotency_key=key, scopes=scopes)
            quote_id = (quoted.get("quote") or {}).get("quote_id") or ""
            authed = self.banking.authorize(quote_id, self._approver,
                                            note="医疗链授权", scopes=scopes)
        except banking.LedgerError as exc:  # 领域状态机拒绝：如实上报
            return {"ok": False, "reason": str(exc)}
        with self._lock:
            self._authorize_by_key[key] = {
                "authorization_id": authed.get("authorization_id", ""),
                "quote_id": quote_id,
            }
        return {"ok": True, "authorization_id": authed.get("authorization_id", "")}

    def _finance_settle(self, request: dict[str, Any],
                        scopes: Iterable[str]) -> dict[str, Any]:
        try:
            authz.require_scope(scopes, banking.WRITE_SCOPE)
        except PermissionError as exc:
            return {"ok": False, "reason": str(exc)}
        key = str(request.get("idempotency_key") or "")
        with self._lock:
            cached = self._receipt_by_key.get(key)
        if cached is not None:
            return dict(cached, replayed=True)
        try:
            account_id = self._resolve_account(request)
        except FusionError as exc:
            return {"ok": False, "reason": str(exc)}
        with self._lock:
            auth = dict(self._authorize_by_key.get(key) or {})
        quote_id = str(auth.get("quote_id") or "")
        if not quote_id:
            return {"ok": False, "reason": "无授权记录，不能结算"}
        try:
            result = self.banking.execute(quote_id, account_id, scopes=scopes)
        except banking.LedgerError as exc:
            return {"ok": False, "reason": str(exc)}
        if not result.get("ok"):
            return {"ok": False,
                    "reason": str(result.get("reason") or "支付未成功")}
        receipt = result.get("receipt") or {}
        payload = {"ok": True,
                   "receipt_id": str(receipt.get("receipt_id") or ""),
                   "tx_id": str(receipt.get("tx_id") or ""),
                   "simulated": False}  # 真实回执：绝不标 simulated
        with self._lock:
            self._receipt_by_key[key] = dict(payload)
        return payload

    def _resolve_account(self, request: dict[str, Any]) -> str:
        if self._account_resolver is None:
            raise FusionError("未注入 account_resolver")
        account_id = self._account_resolver(dict(request))
        text = str(account_id or "").strip()
        if not text:
            raise FusionError("账户路由返回空 account_id")
        return text

    # ---- 治疗链步骤事件路由 ----

    def _publish_chain(self, result: healthcare.TreatmentChainResult) -> None:
        """把 ``TreatmentChainResult.steps`` 路由到 fusion 总线（按链去重）。

        事件类型直接用 ``healthcare.TREATMENT_CHAIN_STEPS`` 词汇表
        （MedicalQuoteCreated → … → TreatmentExecuted），不另造名词。
        """
        for record in result.steps:
            with self._lock:
                if (result.chain_id, record.step) in self._emitted:
                    continue
                event = FusionEvent(
                    event_id=ids.new_id("EV"),
                    event_type=str(record.step),
                    source_domain=SOURCE_HEALTHCARE,
                    chain_id=result.chain_id, step=record.step,
                    occurred_at=record.at,
                    payload=dict(record.as_dict(), mode=result.mode,
                                 status=result.status, executed=result.executed),
                )
                self._emitted[(result.chain_id, record.step)] = event
            self.bus.publish(event)


# ---------------------------------------------------------------------------
# Relationship 领域事件桥：RelationshipChanged → fusion 总线（幂等同步）
# ---------------------------------------------------------------------------

class RelationshipEventBridge:
    """relationship 域 ``RelationshipChanged`` 事件 → fusion 总线路由。

    领域层只在内部列表追加领域事件（``RelationshipDomain._emit``），没有
    订阅/回调钩子（领域缺口，见交付报告）；fusion 用「轮询 + event_id 去重」
    适配：``sync()`` 可反复调用，已桥接事件跳过，**不重复投递**。

    桥接事件直接复用领域铸造的 ``event_id``（EV-，唯一），不二次铸造；
    ``chain_id`` 取关系边 relation_id（payload.after），供按边订阅。
    """

    def __init__(self,
                 domain: relationship.RelationshipDomain | None = None,
                 bus: FusionEventBus | None = None) -> None:
        self.domain = domain if domain is not None \
            else relationship.RelationshipDomain()
        self.bus = bus if bus is not None else FusionEventBus()
        self._lock = threading.RLock()
        self._bridged: set[str] = set()

    def sync(self, limit: int = 1000) -> dict[str, int]:
        """同步关系域领域事件到总线；返回 ``{"bridged", "skipped"}``。"""
        rows = self.domain.domain_events(
            relationship.EVENT_RELATIONSHIP_CHANGED, limit=limit)
        bridged = skipped = 0
        for domain_event in rows:
            with self._lock:
                if domain_event.event_id in self._bridged:
                    skipped += 1
                    continue
                self._bridged.add(domain_event.event_id)
            payload = dict(domain_event.payload or {})
            after = payload.get("after") or {}
            event = FusionEvent(
                event_id=domain_event.event_id,   # 复用领域 id，不重铸
                event_type=RELATIONSHIP_CHANGED,
                source_domain=SOURCE_RELATIONSHIP,
                chain_id=str(after.get("relation_id") or ""),
                step="relationship_changed",
                occurred_at=domain_event.occurred_at,
                payload=payload,
            )
            self.bus.publish(event)
            bridged += 1
        return {"bridged": bridged, "skipped": skipped}

    def is_bridged(self, domain_event_id: Any) -> bool:
        with self._lock:
            return str(domain_event_id or "") in self._bridged


__all__ = [
    "FusionError",
    "BANKING_STEP_EVENTS", "BankingChainOrchestrator",
    "MedicalChainOrchestrator", "RelationshipEventBridge",
]