# -*- coding: utf-8 -*-
"""NEXORA fusion 融合逻辑包（方案 5.2–5.5 融合核心）。

规格见本目录 README.md。四块能力，全部纯计算、无 IO、无网络、无 FastAPI
依赖（与 domains 同纪律）：

- ``events``：跨模块事件信封 ``FusionEvent`` + 纯内存事件总线
  ``FusionEventBus``（按 event_id 去重 → 幂等/重放；处理器异常隔离）。
  领域事件类型直接复用 domains 词汇表，不重复造原语。
- ``identity``：统一 ID 守卫——person_id/entity_id 只由 ids 铸造、他模块只
  引用；``assert_*_reference`` 断言 + ``ReferenceGuard`` 登记 + payload 扫描。
- ``authz``：授权 API 编排——scope 检查纯函数（契约来源
  ``domains.SCOPE_CONTRACT``）+ 跨模块只读 Quote API 守卫 ``QuoteApiGuard``。
- ``orchestration``：跨模块命令链编排——banking
  （quote→authorize→execute→receipt）、medical（治疗链四步接 banking 回调）、
  relationship（RelationshipChanged 事件桥，幂等同步）。
"""

from . import authz, events, identity, orchestration
from .authz import (
    ACTION_SCOPES, ADMIN_SCOPE, FusionAuthError, ScopeDecision,
    check_scope, require_scope, scope_for_action, validate_contract,
    QuoteApiGuard,
)
from .events import (
    DeliveryReport, FusionEvent, FusionEventBus, FusionEventError,
    KNOWN_EVENT_TYPES, WILDCARD,
    RELATIONSHIP_CHANGED,
    BANKING_QUOTE_CREATED, BANKING_AUTHORIZED, BANKING_EXECUTED,
    BANKING_RECEIPT_ISSUED,
    MEDICAL_QUOTE_CREATED, FINANCE_AUTHORIZATION_REQUESTED,
    PAYMENT_RECEIPT, TREATMENT_EXECUTED,
)
from .identity import (
    FusionIdentityError, ReferenceGuard,
    assert_entity_reference, assert_person_reference, validate_payload_ids,
)
from .orchestration import (
    FusionError, BankingChainOrchestrator, MedicalChainOrchestrator,
    RelationshipEventBridge,
)

__all__ = [
    # 子模块
    "authz", "events", "identity", "orchestration",
    # events
    "FusionEvent", "FusionEventBus", "FusionEventError", "DeliveryReport",
    "KNOWN_EVENT_TYPES", "WILDCARD",
    "RELATIONSHIP_CHANGED",
    "BANKING_QUOTE_CREATED", "BANKING_AUTHORIZED", "BANKING_EXECUTED",
    "BANKING_RECEIPT_ISSUED",
    "MEDICAL_QUOTE_CREATED", "FINANCE_AUTHORIZATION_REQUESTED",
    "PAYMENT_RECEIPT", "TREATMENT_EXECUTED",
    # identity
    "FusionIdentityError", "ReferenceGuard",
    "assert_person_reference", "assert_entity_reference", "validate_payload_ids",
    # authz
    "FusionAuthError", "ScopeDecision", "ACTION_SCOPES", "ADMIN_SCOPE",
    "check_scope", "require_scope", "scope_for_action", "validate_contract",
    "QuoteApiGuard",
    # orchestration
    "FusionError", "BankingChainOrchestrator", "MedicalChainOrchestrator",
    "RelationshipEventBridge",
]