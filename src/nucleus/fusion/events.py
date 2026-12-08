# -*- coding: utf-8 -*-
"""fusion 领域事件层：跨模块事件信封 + 纯内存事件总线（方案 5.2–5.5 融合）。

定位：领域层（domains/）已经铸造了各自的事件原语——

- relationship：``RelationshipChanged``（``relationship.DomainEvent``，EV- 前缀，
  before/after 快照）；
- banking：命令链 ``quote → authorize → execute → receipt``（``BankingCommandChain``
  只有状态机，**不发事件**）；
- healthcare：治疗链 ``MedicalQuoteCreated → FinanceAuthorizationRequested →
  PaymentReceipt → TreatmentExecuted``（``TreatmentChain`` 只记 ChainStepRecord，
  **不发事件**）。

本模块**不重复造领域内原语**：领域事件类型字符串直接复用（关系事件用
``relationship.EVENT_RELATIONSHIP_CHANGED``，医疗链步骤用
``healthcare.TREATMENT_CHAIN_STEPS``），fusion 只做两件事——

1. 统一信封：把各域事件/链步骤包成 ``FusionEvent``（带 chain_id 关联键与
   source_domain 来源域），跨模块订阅方只认这一种信封；
2. 事件路由：``FusionEventBus`` 纯内存订阅/分发，**按 event_id 去重**——
   重放（replay）同一条事件不会二次投递（幂等），处理器抛异常被隔离记录、
   不炸整条路由（fail-safe）。

纪律：纯计算、无 IO、无网络、无 FastAPI 依赖（与 domains 同纪律）。

事件 ID 说明：``ids.py`` 目前没有 fusion 专用前缀，本模块铸造融合事件时复用
``EV-`` 前缀（ids.ID_PREFIXES 中唯一的事件类前缀）；关系域桥接事件则**直接复用
领域铸造的 event_id**（不二次铸造）。前缀缺口已记录在交付报告。
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from ..domains import banking, healthcare, relationship

# ---------------------------------------------------------------------------
# 事件类型词汇表（跨模块订阅方只认这些字符串）
# ---------------------------------------------------------------------------

#: 关系变更（与 relationship.EVENT_RELATIONSHIP_CHANGED 同值，领域是权威来源）。
RELATIONSHIP_CHANGED = relationship.EVENT_RELATIONSHIP_CHANGED  # "RelationshipChanged"

#: Banking 命令链步骤事件（quote → authorize → execute → receipt）。
BANKING_QUOTE_CREATED = "BankingQuoteCreated"
BANKING_AUTHORIZED = "BankingAuthorized"
BANKING_EXECUTED = "BankingExecuted"
BANKING_RECEIPT_ISSUED = "BankingReceiptIssued"

#: 医疗治疗链步骤事件（顺序即 healthcare.TREATMENT_CHAIN_STEPS 契约）。
MEDICAL_QUOTE_CREATED = healthcare.TREATMENT_CHAIN_STEPS[0]        # MedicalQuoteCreated
FINANCE_AUTHORIZATION_REQUESTED = healthcare.TREATMENT_CHAIN_STEPS[1]
PAYMENT_RECEIPT = healthcare.TREATMENT_CHAIN_STEPS[2]
TREATMENT_EXECUTED = healthcare.TREATMENT_CHAIN_STEPS[3]

#: 全部已知事件类型（订阅方/审计可据此枚举）。
KNOWN_EVENT_TYPES = frozenset({
    RELATIONSHIP_CHANGED,
    BANKING_QUOTE_CREATED, BANKING_AUTHORIZED, BANKING_EXECUTED, BANKING_RECEIPT_ISSUED,
    MEDICAL_QUOTE_CREATED, FINANCE_AUTHORIZATION_REQUESTED,
    PAYMENT_RECEIPT, TREATMENT_EXECUTED,
})

#: 通配订阅符：订阅一切事件。
WILDCARD = "*"

#: 来源域标签（FusionEvent.source_domain 词汇表）。
SOURCE_BANKING = banking.DOMAIN        # "banking"
SOURCE_HEALTHCARE = healthcare.DOMAIN  # "healthcare"
SOURCE_RELATIONSHIP = relationship.DOMAIN
SOURCE_FUSION = "fusion"


class FusionEventError(ValueError):
    """fusion 事件层拒绝的一次操作（信封不合法等）。"""


# ---------------------------------------------------------------------------
# 事件信封
# ---------------------------------------------------------------------------

@dataclass
class FusionEvent:
    """跨模块统一事件信封。

    - ``event_id``：EV- 前缀（ids.py 铸造）或领域事件原 id（桥接复用，不重铸）；
      总线按它去重，是幂等/重放防线的键。
    - ``chain_id``：命令链关联键（banking=quote_id、医疗=链幂等键、
      关系=relation_id），同一步骤在一条链上只应出现一次。
    - ``step``：链步骤名（非链事件为空串）。
    - ``payload["ok"]``：步骤成败语义由编排层写入；**失败不假装成功**。
    """

    event_id: str
    event_type: str
    source_domain: str
    chain_id: str = ""
    step: str = ""
    occurred_at: float = field(default_factory=time.time)
    payload: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id, "event_type": self.event_type,
            "source_domain": self.source_domain, "chain_id": self.chain_id,
            "step": self.step, "occurred_at": self.occurred_at,
            "payload": dict(self.payload),
        }

    def __post_init__(self) -> None:
        if not str(self.event_id or "").strip():
            raise FusionEventError("FusionEvent.event_id 不能为空")
        if not str(self.event_type or "").strip():
            raise FusionEventError("FusionEvent.event_type 不能为空")


# ---------------------------------------------------------------------------
# 投递报告
# ---------------------------------------------------------------------------

@dataclass
class DeliveryReport:
    """一次 publish 的投递结果（重放/异常隔离都体现在这里）。"""

    event_id: str = ""
    event_type: str = ""
    delivered: int = 0          # 实际投递到的订阅者数
    duplicates: int = 0         # 1=该 event_id 已投递过，本次重放被去重
    errors: list[tuple[str, str]] = field(default_factory=list)  # (订阅者名, 异常文本)

    @property
    def ok(self) -> bool:
        return self.duplicates == 0 and not self.errors

    def as_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id, "event_type": self.event_type,
            "delivered": self.delivered, "duplicates": self.duplicates,
            "errors": list(self.errors), "ok": self.ok,
        }


# ---------------------------------------------------------------------------
# 纯内存事件总线
# ---------------------------------------------------------------------------

class FusionEventBus:
    """跨模块事件路由：订阅（按类型或 ``*`` 通配）+ 分发 + 历史。

    硬语义：

    1. **幂等/重放**：``event_id`` 唯一。重复 publish 同一 event_id 不二次投递，
       返回 ``duplicates=1`` 的报告（命令链重放、事件桥重同步都靠这条防线）。
    2. **fail-safe**：单个订阅处理器抛异常只记录进 ``DeliveryReport.errors``，
       不影响其余订阅者，也不向上炸调用方（路由层永远拿到完整报告）。
    3. **append-only 历史**：``history()`` 只读，事件一旦入总线不可改。
    4. 线程安全（RLock）；纯内存、无 IO。
    """

    MAX_HISTORY = 2000

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._subscribers: dict[str, list[tuple[str, Callable[[FusionEvent], Any]]]] = {}
        self._history: list[FusionEvent] = []
        self._by_event_id: dict[str, FusionEvent] = {}
        self._delivery_errors: list[DeliveryReport] = []

    # ---- 订阅 ----

    def subscribe(self, event_type: str, handler: Callable[[FusionEvent], Any],
                  name: str = "") -> str:
        """订阅一个事件类型（或 ``*``）。返回订阅 ID（退订/审计用）。"""
        kind = str(event_type or "").strip()
        if kind != WILDCARD and kind not in KNOWN_EVENT_TYPES:
            # 不拒绝未知类型（领域事件可能演进），但词汇表外的类型调用方自负。
            pass
        if not callable(handler):
            raise FusionEventError("handler 必须 callable")
        sub_id = "%s#%d" % (kind or WILDCARD, len(self._subscribers.get(kind, [])))
        with self._lock:
            self._subscribers.setdefault(kind, []).append(
                (str(name or sub_id), handler))
        return sub_id

    def subscriber_count(self, event_type: str | None = None) -> int:
        with self._lock:
            if event_type is None:
                return sum(len(v) for v in self._subscribers.values())
            return len(self._subscribers.get(str(event_type), []))

    # ---- 发布 ----

    def publish(self, event: FusionEvent) -> DeliveryReport:
        """投递一条事件；同 event_id 重放 → 去重（不二次调用订阅者）。"""
        if not isinstance(event, FusionEvent):
            raise FusionEventError("publish 只接受 FusionEvent")
        report = DeliveryReport(event_id=event.event_id, event_type=event.event_type)
        with self._lock:
            if event.event_id in self._by_event_id:
                report.duplicates = 1
                return report
            self._by_event_id[event.event_id] = event
            self._history.append(event)
            if len(self._history) > self.MAX_HISTORY:
                dropped = self._history.pop(0)
                self._by_event_id.pop(dropped.event_id, None)
            # 快照订阅者后在锁外调用，避免处理器重入总线造成锁竞争放大
            targets = [h for kind in (event.event_type, WILDCARD)
                       for h in self._subscribers.get(kind, [])]
        for sub_id, handler in targets:
            try:
                handler(event)
                report.delivered += 1
            except Exception as exc:  # 处理器炸了：隔离记录，不炸路由
                report.errors.append((sub_id, "%s: %s" % (type(exc).__name__, exc)))
        if report.errors:
            with self._lock:
                self._delivery_errors.append(report)
        return report

    # ---- 历史查询（只读） ----

    def has_event(self, event_id: str) -> bool:
        with self._lock:
            return str(event_id or "") in self._by_event_id

    def history(self, event_type: str | None = None, chain_id: str | None = None,
                limit: int = 500) -> tuple[FusionEvent, ...]:
        with self._lock:
            rows = list(self._history)
        if event_type:
            rows = [e for e in rows if e.event_type == str(event_type)]
        if chain_id:
            rows = [e for e in rows if e.chain_id == str(chain_id)]
        return tuple(rows[-max(1, int(limit)):])

    def chain_history(self, chain_id: str) -> tuple[FusionEvent, ...]:
        """一条命令链的完整事件序列（按投递顺序）。"""
        return self.history(chain_id=str(chain_id))

    def error_reports(self, limit: int = 100) -> tuple[DeliveryReport, ...]:
        with self._lock:
            return tuple(self._delivery_errors[-max(1, int(limit)):])


__all__ = [
    "RELATIONSHIP_CHANGED",
    "BANKING_QUOTE_CREATED", "BANKING_AUTHORIZED", "BANKING_EXECUTED",
    "BANKING_RECEIPT_ISSUED",
    "MEDICAL_QUOTE_CREATED", "FINANCE_AUTHORIZATION_REQUESTED",
    "PAYMENT_RECEIPT", "TREATMENT_EXECUTED",
    "KNOWN_EVENT_TYPES", "WILDCARD",
    "SOURCE_BANKING", "SOURCE_HEALTHCARE", "SOURCE_RELATIONSHIP", "SOURCE_FUSION",
    "FusionEventError", "FusionEvent", "DeliveryReport", "FusionEventBus",
]