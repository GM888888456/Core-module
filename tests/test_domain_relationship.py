# -*- coding: utf-8 -*-
"""relationship 领域测试：people/edges/interactions/events CRUD 与
RelationshipChanged 事件、推断治理（INFERRED 永不自动 CONFIRMED）。

断言基于 src/nucleus/domains/relationship.py 真实 API。
"""
import time

import pytest

from nucleus.domains import ids, relationship
from nucleus.domains.relationship import RelationshipDomain


@pytest.fixture
def domain():
    return RelationshipDomain()


@pytest.fixture
def two_people(domain):
    a = domain.upsert_person("张三")
    b = domain.upsert_person("李四")
    return a, b


# ---------------------------------------------------------------------------
# 域常量
# ---------------------------------------------------------------------------

class TestConstants:
    def test_domain_and_scopes(self):
        assert relationship.DOMAIN == "identity.relationship"
        assert relationship.READ_SCOPE == "data:read:relationship"
        assert relationship.WRITE_SCOPE == "data:write:relationship"
        assert relationship.EVENT_RELATIONSHIP_CHANGED == "RelationshipChanged"

    def test_verification_vocabulary(self):
        assert relationship.CONFIRMED_LEVELS == {
            relationship.CONFIRMED_BY_USER, relationship.CONFIRMED_BY_ADMIN}
        assert relationship.INFERRED in relationship.INFERRED_LEVELS
        assert relationship.CONFIRMED_BY_USER not in relationship.INFERRED_LEVELS


# ---------------------------------------------------------------------------
# people CRUD
# ---------------------------------------------------------------------------

class TestPeople:
    def test_upsert_creates_with_unified_person_id(self, domain):
        person = domain.upsert_person("王五", aliases=["小王", "五哥"],
                                      attributes={"city": "贵阳"})
        assert ids.validate_id(person.person_id, "P")   # 统一 P- 前缀
        assert person.display_name == "王五"
        assert person.aliases == ["小王", "五哥"]
        assert person.attributes == {"city": "贵阳"}
        assert domain.get_person(person.person_id) is person

    def test_upsert_updates_existing(self, domain):
        person = domain.upsert_person("张三")
        # 更新必须显式带 person_id（同名不同人，不按名字合并）
        updated = domain.upsert_person("张三丰", person_id=person.person_id,
                                       attributes={"dept": "研发"})
        assert updated.person_id == person.person_id    # 同一 person_id 不重铸
        assert updated.display_name == "张三丰"
        assert updated.attributes["dept"] == "研发"
        assert updated.updated_at >= person.updated_at

    def test_upsert_rejects_empty_name_and_bad_person_id(self, domain):
        with pytest.raises(relationship.RelationshipError):
            domain.upsert_person("   ")
        with pytest.raises(relationship.RelationshipError):
            domain.upsert_person("外部", person_id="selfmade-id")

    def test_upsert_accepts_explicit_legacy_person_id(self, domain):
        legacy = ids.new_id("P")
        person = domain.upsert_person("存量用户", person_id=legacy)
        assert person.person_id == legacy

    def test_require_person_raises(self, domain):
        with pytest.raises(relationship.RelationshipError):
            domain.require_person("P-ghost")

    def test_find_people_by_name_and_alias(self, domain):
        domain.upsert_person("张三", aliases=["三哥"])
        domain.upsert_person("李四")
        domain.upsert_person("张三丰")
        by_name = domain.find_people("张三")
        assert {p.display_name for p in by_name} == {"张三", "张三丰"}
        by_alias = domain.find_people("三哥")
        assert [p.display_name for p in by_alias] == ["张三"]
        assert len(domain.find_people("")) == 3          # 空查询=全部


# ---------------------------------------------------------------------------
# relationships（边）CRUD + 治理
# ---------------------------------------------------------------------------

class TestRelationships:
    def test_set_relationship_creates_edge(self, domain, two_people):
        a, b = two_people
        rel = domain.set_relationship(a.person_id, b.person_id, "朋友",
                                      trust=60, familiarity=40, intimacy=10)
        assert ids.validate_id(rel.relation_id, "R")
        assert rel.status == "active"
        assert (rel.trust, rel.familiarity, rel.intimacy) == (60.0, 40.0, 10.0)
        assert rel.verification == relationship.UNCONFIRMED  # 手动写入默认也不确认
        assert not rel.is_confirmed()

    def test_values_clamped(self, domain, two_people):
        a, b = two_people
        rel = domain.set_relationship(a.person_id, b.person_id, "同事",
                                      trust=150, familiarity=-5, intimacy=50,
                                      confidence=2.0)
        assert rel.trust == 100.0
        assert rel.familiarity == 0.0
        assert rel.confidence == 1.0

    def test_same_edge_key_updates_in_place(self, domain, two_people):
        a, b = two_people
        first = domain.set_relationship(a.person_id, b.person_id, "朋友", trust=30)
        second = domain.set_relationship(a.person_id, b.person_id, "朋友", trust=80)
        assert second.relation_id == first.relation_id   # (subj,obj,type) 唯一键
        assert second.trust == 80.0
        assert len(domain.list_relationships(a.person_id)) == 1

    def test_invalid_edges_rejected(self, domain, two_people):
        a, b = two_people
        with pytest.raises(relationship.RelationshipError):
            domain.set_relationship(a.person_id, a.person_id, "朋友")  # 自己→自己
        with pytest.raises(relationship.RelationshipError):
            domain.set_relationship(a.person_id, b.person_id, "")      # 空类型
        with pytest.raises(relationship.RelationshipError):
            domain.set_relationship(a.person_id, "P-ghost", "朋友")    # 未知人
        with pytest.raises(relationship.RelationshipError):
            domain.set_relationship("", b.person_id, "朋友")

    def test_list_relationships_filters(self, domain, two_people):
        a, b = two_people
        c = domain.upsert_person("王五")
        domain.set_relationship(a.person_id, b.person_id, "朋友")
        domain.set_relationship(a.person_id, c.person_id, "同事", status="inactive")
        active = domain.list_relationships(a.person_id)
        assert len(active) == 1 and active[0].relation_type == "朋友"
        everything = domain.list_relationships(a.person_id, include_inactive=True)
        assert len(everything) == 2
        assert len(domain.list_relationships(b.person_id)) == 1  # 反向也查得到


class TestInferenceGovernance:
    def test_infer_relationship_is_never_confirmed(self, domain, two_people):
        a, b = two_people
        rel = domain.infer_relationship(a.person_id, b.person_id, "同事",
                                        confidence=0.6)
        assert rel.verification == relationship.INFERRED
        assert rel.is_inferred() and not rel.is_confirmed()
        assert rel.status == "pending"
        assert rel.source == "inference"
        assert rel.confidence == pytest.approx(0.6)

    def test_confirm_requires_explicit_call(self, domain, two_people):
        a, b = two_people
        rel = domain.infer_relationship(a.person_id, b.person_id, "同事",
                                        confidence=0.6)
        confirmed = domain.confirm_relationship(rel.relation_id, "user-1")
        assert confirmed.verification == relationship.CONFIRMED_BY_USER
        assert confirmed.is_confirmed()
        assert confirmed.status == "active"       # 确认即生效
        admin_confirmed = domain.confirm_relationship(
            rel.relation_id, "admin-1", verification=relationship.CONFIRMED_BY_ADMIN)
        assert admin_confirmed.verification == relationship.CONFIRMED_BY_ADMIN

    def test_confirm_rejects_bad_input(self, domain, two_people):
        a, b = two_people
        rel = domain.set_relationship(a.person_id, b.person_id, "朋友")
        with pytest.raises(relationship.RelationshipError):
            domain.confirm_relationship(rel.relation_id, "")            # 必须记录确认人
        with pytest.raises(relationship.RelationshipError):
            domain.confirm_relationship(rel.relation_id, "u", verification="OBSERVED")
        with pytest.raises(relationship.RelationshipError):
            domain.confirm_relationship("R-ghost", "u")

    def test_plain_update_overwrites_governance_defaults(self, domain, two_people):
        """现状行为（见交付报告）：更新路径的 source/verification/confidence
        默认值是 truthy，普通更新会把推断治理标记覆盖成默认值。"""
        a, b = two_people
        rel = domain.infer_relationship(a.person_id, b.person_id, "同事",
                                        confidence=0.6)
        assert rel.source == "inference" and rel.confidence == pytest.approx(0.6)
        updated = domain.set_relationship(a.person_id, b.person_id, "同事", trust=55)
        assert updated.source == "manual"                 # 被默认值覆盖
        assert updated.verification == relationship.UNCONFIRMED
        assert updated.confidence == 1.0
        # 显式传参才保留治理标记
        again = domain.set_relationship(a.person_id, b.person_id, "同事",
                                        trust=56, source="inference",
                                        verification=relationship.INFERRED,
                                        confidence=0.7)
        assert again.source == "inference"
        assert again.confidence == pytest.approx(0.7)


# ---------------------------------------------------------------------------
# RelationshipChanged 领域事件
# ---------------------------------------------------------------------------

class TestDomainEvents:
    def test_created_and_updated_events(self, domain, two_people):
        a, b = two_people
        assert domain.domain_events(relationship.EVENT_RELATIONSHIP_CHANGED) == []
        rel = domain.set_relationship(a.person_id, b.person_id, "朋友", trust=60)
        events = domain.domain_events(relationship.EVENT_RELATIONSHIP_CHANGED)
        assert len(events) == 1
        created = events[0]
        assert created.event_type == "RelationshipChanged"
        assert ids.validate_id(created.event_id, "EV")
        assert created.payload["change"] == "created"
        assert created.payload["before"] is None
        assert created.payload["after"]["relation_id"] == rel.relation_id
        # 更新事件带 before/after 快照
        domain.set_relationship(a.person_id, b.person_id, "朋友", trust=70)
        events = domain.domain_events(relationship.EVENT_RELATIONSHIP_CHANGED)
        assert len(events) == 2
        updated = events[1].payload
        assert updated["change"] == "updated"
        assert updated["before"]["trust"] == 60.0
        assert updated["after"]["trust"] == 70.0

    def test_confirm_event_records_who(self, domain, two_people):
        a, b = two_people
        rel = domain.set_relationship(a.person_id, b.person_id, "朋友")
        domain.confirm_relationship(rel.relation_id, "user-9")
        events = domain.domain_events(relationship.EVENT_RELATIONSHIP_CHANGED)
        assert events[-1].payload["change"] == "confirmed"
        assert events[-1].payload["confirmed_by"] == "user-9"

    def test_domain_events_filter_and_limit(self, domain, two_people):
        a, b = two_people
        for i in range(5):
            domain.set_relationship(a.person_id, b.person_id, "朋友%d" % i, trust=i)
        all_events = domain.domain_events()
        assert len(all_events) == 5
        assert len(domain.domain_events(limit=2)) == 2      # 取最新 2 条
        assert domain.domain_events("NoSuchEvent") == []


# ---------------------------------------------------------------------------
# interactions（source_event_id 唯一幂等）
# ---------------------------------------------------------------------------

class TestInteractions:
    def test_record_and_list(self, domain, two_people):
        a, _b = two_people
        first = domain.record_interaction(a.person_id, summary="聊了天气",
                                          channel="qq", sentiment=0.8)
        assert ids.validate_id(first.interaction_id, "I")
        assert first.sentiment == pytest.approx(0.8)
        second = domain.record_interaction(a.person_id, summary="聊了游戏",
                                           occurred_at=time.time() + 10)
        listed = domain.list_interactions(a.person_id)
        assert [i.interaction_id for i in listed] == [second.interaction_id,
                                                      first.interaction_id]  # 新→旧

    def test_source_event_id_idempotent(self, domain, two_people):
        a, _b = two_people
        first = domain.record_interaction(a.person_id, summary="第一条",
                                          source_event_id="EVT-1")
        replay = domain.record_interaction(a.person_id, summary="重放不记账",
                                           source_event_id="EVT-1")
        assert replay.interaction_id == first.interaction_id
        assert len(domain.list_interactions(a.person_id)) == 1

    def test_sentiment_clamped_and_person_required(self, domain, two_people):
        a, _b = two_people
        hi = domain.record_interaction(a.person_id, sentiment=5)
        lo = domain.record_interaction(a.person_id, sentiment=-5)
        assert hi.sentiment == 1.0 and lo.sentiment == -1.0
        none_sent = domain.record_interaction(a.person_id)
        assert none_sent.sentiment is None
        with pytest.raises(relationship.RelationshipError):
            domain.record_interaction("P-ghost")


# ---------------------------------------------------------------------------
# social events
# ---------------------------------------------------------------------------

class TestSocialEvents:
    def test_record_event_with_participants(self, domain, two_people):
        a, b = two_people
        event = domain.record_social_event("生日聚会", starts_at=1000.0,
                                           location="家里",
                                           participant_ids=[a.person_id, b.person_id])
        assert ids.validate_id(event.event_id, "EV")
        assert event.status == "planned"
        assert event.participant_ids == [a.person_id, b.person_id]
        assert domain.list_social_events()[0].event_id == event.event_id

    def test_participants_and_title_validated(self, domain, two_people):
        a, _b = two_people
        with pytest.raises(relationship.RelationshipError):
            domain.record_social_event("   ")
        with pytest.raises(relationship.RelationshipError):
            domain.record_social_event("聚会", participant_ids=["P-ghost"])
        with pytest.raises(relationship.RelationshipError):
            domain.record_social_event("聚会", event_id="bad-id")

    def test_upsert_by_explicit_event_id(self, domain):
        eid = ids.new_id("EV")
        domain.record_social_event("第一次", event_id=eid)
        updated = domain.record_social_event("第二次", event_id=eid, status="done")
        assert updated.event_id == eid
        assert updated.title == "第二次" and updated.status == "done"
        assert len(domain.list_social_events()) == 1


# ---------------------------------------------------------------------------
# snapshot
# ---------------------------------------------------------------------------

def test_snapshot_counts(domain, two_people):
    a, b = two_people
    domain.set_relationship(a.person_id, b.person_id, "朋友")
    domain.record_interaction(a.person_id, summary="x")
    domain.record_social_event("聚会")
    snap = domain.snapshot()
    assert snap["people"] == 2
    assert snap["relationships"] == 1
    assert snap["interactions"] == 1
    assert snap["social_events"] == 1
    assert snap["domain_events"] == 1   # 只有 set_relationship 发了事件