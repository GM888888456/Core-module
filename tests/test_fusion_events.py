# -*- coding: utf-8 -*-
"""fusion 事件层测试：信封、总线订阅/分发、幂等去重、异常隔离、历史查询。"""

import pytest

from nucleus.domains import healthcare, relationship
from nucleus.fusion import events as fev
from nucleus.fusion.events import DeliveryReport, FusionEvent, FusionEventBus


# ---------------------------------------------------------------------------
# 事件类型词汇表：必须复用领域词汇，不另造名词
# ---------------------------------------------------------------------------

def test_event_vocabulary_reuses_domain_constants():
    assert fev.RELATIONSHIP_CHANGED == relationship.EVENT_RELATIONSHIP_CHANGED
    assert fev.MEDICAL_QUOTE_CREATED == healthcare.TREATMENT_CHAIN_STEPS[0]
    assert fev.FINANCE_AUTHORIZATION_REQUESTED == healthcare.TREATMENT_CHAIN_STEPS[1]
    assert fev.PAYMENT_RECEIPT == healthcare.TREATMENT_CHAIN_STEPS[2]
    assert fev.TREATMENT_EXECUTED == healthcare.TREATMENT_CHAIN_STEPS[3]
    assert tuple(healthcare.TREATMENT_CHAIN_STEPS) == (
        fev.MEDICAL_QUOTE_CREATED, fev.FINANCE_AUTHORIZATION_REQUESTED,
        fev.PAYMENT_RECEIPT, fev.TREATMENT_EXECUTED)


def test_event_requires_id_and_type():
    with pytest.raises(fev.FusionEventError):
        FusionEvent(event_id="", event_type="X", source_domain="fusion")
    with pytest.raises(fev.FusionEventError):
        FusionEvent(event_id="EV-abc", event_type=" ", source_domain="fusion")


def test_event_as_dict_roundtrip():
    event = FusionEvent(event_id="EV-abc123", event_type=fev.RELATIONSHIP_CHANGED,
                        source_domain=fev.SOURCE_RELATIONSHIP, chain_id="R-1",
                        step="relationship_changed", payload={"change": "created"})
    row = event.as_dict()
    assert row["event_id"] == "EV-abc123"
    assert row["payload"]["change"] == "created"
    row["payload"]["change"] = "mutated"  # 副本语义：改副本不伤原事件
    assert event.payload["change"] == "created"


# ---------------------------------------------------------------------------
# 总线：订阅 / 通配 / 分发
# ---------------------------------------------------------------------------

def _collect():
    seen = []
    return seen, seen.append


def test_publish_delivers_to_typed_and_wildcard_subscribers():
    bus = FusionEventBus()
    typed, typed_seen = _collect()
    wild, wild_seen = _collect()
    bus.subscribe(fev.RELATIONSHIP_CHANGED, typed_seen, name="typed")
    bus.subscribe(fev.WILDCARD, wild_seen, name="wild")
    event = FusionEvent(event_id="EV-d1", event_type=fev.RELATIONSHIP_CHANGED,
                        source_domain=fev.SOURCE_RELATIONSHIP)
    report = bus.publish(event)
    assert report.delivered == 2 and report.duplicates == 0 and not report.errors
    assert typed == [event] and wild == [event]
    assert bus.subscriber_count() == 2
    assert bus.subscriber_count(fev.RELATIONSHIP_CHANGED) == 1


def test_publish_rejects_non_event():
    bus = FusionEventBus()
    with pytest.raises(fev.FusionEventError):
        bus.publish({"event_id": "EV-x"})
    with pytest.raises(fev.FusionEventError):
        bus.subscribe(fev.WILDCARD, "not-callable")


# ---------------------------------------------------------------------------
# 幂等 / 重放：同 event_id 二次 publish 去重
# ---------------------------------------------------------------------------

def test_replay_same_event_id_is_deduplicated():
    bus = FusionEventBus()
    seen, sink = _collect()
    bus.subscribe(fev.WILDCARD, sink)
    event = FusionEvent(event_id="EV-replay1", event_type=fev.BANKING_EXECUTED,
                        source_domain=fev.SOURCE_BANKING, chain_id="QU-1")
    first = bus.publish(event)
    second = bus.publish(event)
    assert first.duplicates == 0 and first.ok
    assert second.duplicates == 1 and second.delivered == 0 and not second.ok
    assert seen == [event]                      # 订阅者只收到一次
    assert len(bus.history()) == 1              # 历史也只有一条
    assert bus.has_event("EV-replay1")


def test_different_event_ids_both_delivered():
    bus = FusionEventBus()
    seen, sink = _collect()
    bus.subscribe(fev.WILDCARD, sink)
    bus.publish(FusionEvent(event_id="EV-a1", event_type=fev.BANKING_EXECUTED,
                            source_domain=fev.SOURCE_BANKING))
    bus.publish(FusionEvent(event_id="EV-a2", event_type=fev.BANKING_EXECUTED,
                            source_domain=fev.SOURCE_BANKING))
    assert len(seen) == 2 and len(bus.history()) == 2


# ---------------------------------------------------------------------------
# fail-safe：处理器炸异常被隔离，不影响其他订阅者
# ---------------------------------------------------------------------------

def test_handler_exception_is_isolated():
    bus = FusionEventBus()
    good, good_seen = _collect()

    def bad(event):
        raise RuntimeError("boom")

    bus.subscribe(fev.WILDCARD, bad, name="bad")
    bus.subscribe(fev.WILDCARD, good_seen, name="good")
    event = FusionEvent(event_id="EV-err1", event_type=fev.PAYMENT_RECEIPT,
                        source_domain=fev.SOURCE_HEALTHCARE)
    report = bus.publish(event)
    assert report.delivered == 1                # 好订阅者照常收到
    assert len(report.errors) == 1
    assert report.errors[0][0] == "bad"
    assert "boom" in report.errors[0][1]
    assert not report.ok
    assert good == [event]
    # 异常报告可审计
    reports = bus.error_reports()
    assert len(reports) == 1 and isinstance(reports[0], DeliveryReport)
    # 事件已入历史（投递失败不改历史），重放仍去重
    assert len(bus.history()) == 1
    assert bus.publish(event).duplicates == 1


# ---------------------------------------------------------------------------
# 历史查询：按类型 / 链
# ---------------------------------------------------------------------------

def test_history_filters_by_type_and_chain():
    bus = FusionEventBus()
    bus.publish(FusionEvent(event_id="EV-h1", event_type=fev.RELATIONSHIP_CHANGED,
                            source_domain=fev.SOURCE_RELATIONSHIP, chain_id="R-1"))
    bus.publish(FusionEvent(event_id="EV-h2", event_type=fev.BANKING_QUOTE_CREATED,
                            source_domain=fev.SOURCE_BANKING, chain_id="QU-9"))
    bus.publish(FusionEvent(event_id="EV-h3", event_type=fev.BANKING_EXECUTED,
                            source_domain=fev.SOURCE_BANKING, chain_id="QU-9"))
    assert len(bus.history()) == 3
    assert len(bus.history(event_type=fev.BANKING_QUOTE_CREATED)) == 1
    assert len(bus.history(chain_id="QU-9")) == 2
    chain = bus.chain_history("QU-9")
    assert [e.event_type for e in chain] == [fev.BANKING_QUOTE_CREATED,
                                             fev.BANKING_EXECUTED]