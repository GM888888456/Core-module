# -*- coding: utf-8 -*-
"""fusion 编排层测试：banking 命令链全路径/幂等/scope 拒绝、医疗链跨域编排、
RelationshipChanged 事件桥幂等同步。"""

import pytest

from nucleus.domains import banking, healthcare, ids, relationship
from nucleus.fusion import events as fev
from nucleus.fusion.identity import FusionIdentityError
from nucleus.fusion.orchestration import (
    BankingChainOrchestrator, FusionError, MedicalChainOrchestrator,
    RelationshipEventBridge,
)

WRITE = frozenset({"banking:write"})
READ = frozenset({"banking:read"})
HEALTH_READ = frozenset({"health:read"})

#: 一份合规医疗报价（items 明细 + 总额 50 元）。
MEDICAL_QUOTE = {"items": [{"name": "血常规", "price_cents": 5000}],
                 "total_cents": 5000}


def _banking_setup(balance_yuan: str = "1000"):
    """账本 + 已入账账户 + banking 命令链。"""
    ledger = banking.BankingLedger()
    account = ledger.open_account("测试账户")
    ledger.apply(account.account_id, balance_yuan, kind="income", reason="初始入账")
    chain = banking.BankingCommandChain(ledger)
    return ledger, account, chain


# ---------------------------------------------------------------------------
# Banking 命令链：quote → authorize → execute → receipt 全路径
# ---------------------------------------------------------------------------

def test_banking_full_chain_path_emits_ordered_events():
    ledger, account, chain = _banking_setup()
    bus = fev.FusionEventBus()
    flow = BankingChainOrchestrator(chain, bus)

    quoted = flow.quote("50.00", reason="测试消费", payee="商户",
                        idempotency_key="K-full-1", scopes=WRITE)
    quote_id = quoted["quote"]["quote_id"]
    assert quoted["ok"] and not quoted["replayed"]

    authed = flow.authorize(quote_id, "审批人", scopes=WRITE)
    assert authed["ok"] and authed["authorization_id"].startswith("AZ-")

    executed = flow.execute(quote_id, account.account_id, scopes=WRITE)
    assert executed["ok"] and executed["receipt"]["receipt_id"].startswith("RC-")

    receipted = flow.receipt(quote_id, scopes=READ)
    assert receipted["ok"] and receipted["receipt"]["amount_cents"] == 5000

    # 钱真的扣了：1000 元 - 50 元
    assert ledger.recompute_balance(account.account_id) == 100000 - 5000
    # 事件全路径且顺序即契约
    history = bus.chain_history(quote_id)
    assert [e.event_type for e in history] == [
        fev.BANKING_QUOTE_CREATED, fev.BANKING_AUTHORIZED,
        fev.BANKING_EXECUTED, fev.BANKING_RECEIPT_ISSUED]
    assert all(e.source_domain == banking.DOMAIN for e in history)
    assert flow.chain_summary(quote_id, scopes=READ) == [
        "quote", "authorize", "execute", "receipt"]


def test_banking_scope_denial_paths():
    ledger, account, chain = _banking_setup()
    flow = BankingChainOrchestrator(chain)
    # quote/authorize/execute 是写：没有 banking:write 一律拒
    with pytest.raises(PermissionError):
        flow.quote("10.00", scopes=set())
    with pytest.raises(PermissionError):
        flow.quote("10.00", scopes=READ)
    quoted = flow.quote("10.00", scopes=WRITE)
    quote_id = quoted["quote"]["quote_id"]
    with pytest.raises(PermissionError):
        flow.execute(quote_id, account.account_id, scopes=READ)
    # receipt 是读：banking:write 不够，要 banking:read
    with pytest.raises(PermissionError):
        flow.receipt(quote_id, scopes=WRITE)
    # admin:* 通配放行（与领域 require_* 同语义）
    flow.authorize(quote_id, "管理员", scopes=frozenset({"admin:*"}))
    assert flow.execute(quote_id, account.account_id,
                        scopes=frozenset({"admin:*"}))["ok"]


def test_banking_replay_no_double_charge_no_duplicate_events():
    ledger, account, chain = _banking_setup()
    bus = fev.FusionEventBus()
    flow = BankingChainOrchestrator(chain, bus)
    key = "K-replay-1"

    q1 = flow.quote("30.00", reason="重放测试", idempotency_key=key, scopes=WRITE)
    quote_id = q1["quote"]["quote_id"]
    flow.authorize(quote_id, "审批人", scopes=WRITE)
    e1 = flow.execute(quote_id, account.account_id, scopes=WRITE)
    assert e1["ok"] and not e1["replayed"]
    balance_after_first = ledger.recompute_balance(account.account_id)

    # 重放 quote：同键同账 → 原报价，不新建
    q2 = flow.quote("30.00", reason="重放测试", idempotency_key=key, scopes=WRITE)
    assert q2["replayed"] and q2["quote"]["quote_id"] == quote_id
    # 重放 execute：返回首次结果，**不二次扣款**
    e2 = flow.execute(quote_id, account.account_id, scopes=WRITE)
    assert e2["replayed"] and e2["ok"]
    assert ledger.recompute_balance(account.account_id) == balance_after_first
    # 事件不重复：全链恰好 4 条
    history = bus.chain_history(quote_id)
    assert len(history) == 4
    assert sum(1 for e in history if e.event_type == fev.BANKING_EXECUTED) == 1

    # 同键不同账：领域幂等层拒绝（IdempotencyConflict），fusion 不吞
    with pytest.raises(banking.IdempotencyConflict):
        flow.quote("99.00", reason="重放测试", idempotency_key=key, scopes=WRITE)


def test_banking_execute_failure_does_not_fake_success():
    ledger, account, chain = _banking_setup()  # 余额 1000 元
    bus = fev.FusionEventBus()
    flow = BankingChainOrchestrator(chain, bus)
    quoted = flow.quote("9999.00", idempotency_key="K-poor", scopes=WRITE)
    quote_id = quoted["quote"]["quote_id"]
    flow.authorize(quote_id, "审批人", scopes=WRITE)

    result = flow.execute(quote_id, account.account_id, scopes=WRITE)
    assert not result["ok"] and result["reason"] == "余额不足"

    receipted = flow.receipt(quote_id, scopes=READ)
    assert not receipted["ok"]
    events = bus.chain_history(quote_id)
    executed_events = [e for e in events if e.event_type == fev.BANKING_EXECUTED]
    assert len(executed_events) == 1 and executed_events[0].payload["ok"] is False
    assert not any(e.event_type == fev.BANKING_RECEIPT_ISSUED for e in events)
    assert ledger.recompute_balance(account.account_id) == 100000


def test_banking_unknown_quote_and_cancelled_state():
    chain = banking.BankingCommandChain(banking.BankingLedger())
    flow = BankingChainOrchestrator(chain)
    with pytest.raises(FusionError):
        flow.authorize("QU-nope", "审批人", scopes=WRITE)
    with pytest.raises(FusionError):
        flow.execute("QU-nope", "A-1", scopes=WRITE)
    # 已取消的报价不能再授权：领域状态机裁决，fusion 不圆谎
    quoted = flow.quote("12.00", scopes=WRITE)
    chain.cancel(quoted["quote"]["quote_id"], reason="不需要了")
    with pytest.raises(banking.ChainStateError):
        flow.authorize(quoted["quote"]["quote_id"], "审批人", scopes=WRITE)


# ---------------------------------------------------------------------------
# Medical 治疗链：MedicalQuoteCreated → FinanceAuthorizationRequested →
#               PaymentReceipt → TreatmentExecuted（跨域接 banking）
# ---------------------------------------------------------------------------

def _medical_setup(balance_yuan: str = "1000"):
    ledger, account, chain = _banking_setup(balance_yuan)
    flow = BankingChainOrchestrator(chain)
    bus = fev.FusionEventBus()
    medical = MedicalChainOrchestrator(
        flow, bus, account_resolver=lambda request: account.account_id)
    return ledger, account, flow, medical, bus


def test_medical_real_chain_full_path():
    ledger, account, flow, medical, bus = _medical_setup()
    person_id = ids.new_id("P")
    result = medical.run(dict(MEDICAL_QUOTE), mode=healthcare.MODE_REAL,
                        idempotency_key="MED-1", payer_person_id=person_id,
                        scopes=WRITE)
    assert result.status == "COMPLETED" and result.executed
    assert not result.simulated  # 真实模式：真实回执，绝不标模拟
    assert [s.step for s in result.steps] == list(healthcare.TREATMENT_CHAIN_STEPS)
    # 事件路由：四步顺序即契约，来源域 healthcare
    history = bus.chain_history(result.chain_id)
    assert [e.event_type for e in history] == list(healthcare.TREATMENT_CHAIN_STEPS)
    assert all(e.source_domain == healthcare.DOMAIN for e in history)
    # 钱真的扣了（经 banking 命令链）
    assert ledger.recompute_balance(account.account_id) == 100000 - 5000
    # 结果读取要 health:read（健康数据 PRIVATE）
    assert medical.get_result(result.chain_id, scopes=HEALTH_READ) is result
    with pytest.raises(PermissionError):
        medical.get_result(result.chain_id, scopes=WRITE)
    assert len(medical.list_results(scopes=HEALTH_READ)) == 1


def test_medical_replay_returns_first_result_no_double_charge():
    ledger, account, flow, medical, bus = _medical_setup()
    r1 = medical.run(dict(MEDICAL_QUOTE), idempotency_key="MED-2", scopes=WRITE)
    balance = ledger.recompute_balance(account.account_id)
    event_count = len(bus.chain_history(r1.chain_id))

    r2 = medical.run(dict(MEDICAL_QUOTE), idempotency_key="MED-2", scopes=WRITE)
    assert r2 is r1  # 重放：首次结果原样返回
    assert ledger.recompute_balance(account.account_id) == balance  # 不二次扣款
    assert len(bus.chain_history(r1.chain_id)) == event_count == 4  # 事件不重复


def test_medical_failure_stops_chain_no_treatment_executed():
    """余额不足：链在 PaymentReceipt 终止，绝不出 TreatmentExecuted。"""
    ledger, account, flow, medical, bus = _medical_setup(balance_yuan="10")
    result = medical.run(dict(MEDICAL_QUOTE), idempotency_key="MED-3", scopes=WRITE)
    assert result.status == "FAILED"
    assert result.failure_step == "PaymentReceipt"
    assert not result.executed
    assert not any(s.step == "TreatmentExecuted" for s in result.steps)
    assert ledger.recompute_balance(account.account_id) == 1000  # 一分钱没动


def test_medical_simulated_mode_does_not_touch_money():
    ledger, account, flow, medical, bus = _medical_setup()
    before = ledger.recompute_balance(account.account_id)
    # 模拟模式：不传 banking scope 也能跑，不动真钱
    result = medical.run(dict(MEDICAL_QUOTE), mode=healthcare.MODE_SIMULATED,
                         idempotency_key="MED-4")
    assert result.status == "COMPLETED" and result.executed and result.simulated
    assert ledger.recompute_balance(account.account_id) == before
    assert len(medical.list_results(scopes=HEALTH_READ)) == 1


def test_medical_real_mode_requires_banking_write_and_resolver():
    ledger, account, flow, medical, bus = _medical_setup()
    # REAL 模式没有 banking:write → 前置拒绝（连链都不起）
    with pytest.raises(PermissionError):
        medical.run(dict(MEDICAL_QUOTE), idempotency_key="MED-5",
                    scopes=HEALTH_READ)
    # REAL 模式没有 account_resolver → 编排拒绝
    bare = MedicalChainOrchestrator(flow)
    with pytest.raises(FusionError):
        bare.run(dict(MEDICAL_QUOTE), idempotency_key="MED-6", scopes=WRITE)


def test_medical_quote_amount_yuan_is_normalized_to_cents():
    """amount（元口径）报价也走归一：50 元 = 5000 分，不多扣不少扣。"""
    ledger, account, flow, medical, bus = _medical_setup()
    result = medical.run(
        {"items": [{"name": "问诊", "price_cents": 5000}], "amount": "50.00"},
        idempotency_key="MED-9", scopes=WRITE)
    assert result.status == "COMPLETED" and result.executed
    assert ledger.recompute_balance(account.account_id) == 100000 - 5000
    # 非法金额：拒绝（fusion 前置，不起链）
    with pytest.raises(FusionError):
        medical.run({"items": [{}], "total_cents": 0},
                    idempotency_key="MED-10", scopes=WRITE)
    with pytest.raises(FusionError):
        medical.run({"items": [{}], "total_cents": "五十元"},
                    idempotency_key="MED-11", scopes=WRITE)


def test_medical_payer_person_id_must_be_valid_reference():
    """统一 ID：payer_person_id 只引用、不铸造；非法直接拒。"""
    ledger, account, flow, medical, bus = _medical_setup()
    with pytest.raises(FusionIdentityError):
        medical.run(dict(MEDICAL_QUOTE), idempotency_key="MED-7",
                    payer_person_id="医疗自己拼的P-1234", scopes=WRITE)
    with pytest.raises(FusionIdentityError):
        medical.run(dict(MEDICAL_QUOTE), idempotency_key="MED-8",
                    payer_person_id="E-wrong-prefix", scopes=WRITE)


# ---------------------------------------------------------------------------
# RelationshipChanged 事件桥：领域事件 → fusion 总线（幂等同步）
# ---------------------------------------------------------------------------

def test_relationship_bridge_idempotent_sync():
    domain = relationship.RelationshipDomain()
    bus = fev.FusionEventBus()
    bridge = RelationshipEventBridge(domain, bus)
    seen = []
    bus.subscribe(fev.RELATIONSHIP_CHANGED, seen.append)

    a = domain.upsert_person("甲")
    b = domain.upsert_person("乙")
    assert bridge.sync() == {"bridged": 0, "skipped": 0}  # 还没有关系事件

    rel = domain.set_relationship(a.person_id, b.person_id, "朋友", trust=70)
    domain.confirm_relationship(rel.relation_id, "管理员")

    first = bridge.sync()
    assert first == {"bridged": 2, "skipped": 0}
    history = bus.history(event_type=fev.RELATIONSHIP_CHANGED)
    assert len(history) == 2
    assert all(e.chain_id == rel.relation_id for e in history)
    assert all(e.source_domain == relationship.DOMAIN for e in history)
    assert history[0].payload["change"] == "created"
    assert history[1].payload["change"] == "confirmed"
    assert list(seen) == list(history)  # 订阅者收到且只收到一次

    # 重放同步：全跳过，不重复投递（event_id 去重双防线）
    assert bridge.sync() == {"bridged": 0, "skipped": 2}
    assert len(bus.history(event_type=fev.RELATIONSHIP_CHANGED)) == 2

    # 桥接事件复用领域铸造的 event_id（不二次铸造）
    domain_events = domain.domain_events(relationship.EVENT_RELATIONSHIP_CHANGED)
    assert [e.event_id for e in history] == [d.event_id for d in domain_events]
    assert bridge.is_bridged(domain_events[0].event_id)