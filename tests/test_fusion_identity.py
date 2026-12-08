# -*- coding: utf-8 -*-
"""fusion 统一 ID 守卫测试：引用断言、payload 扫描、ReferenceGuard 策略检查。"""

import pytest

from nucleus.domains import ids
from nucleus.fusion import identity
from nucleus.fusion.identity import (
    ReferenceGuard, assert_entity_reference, assert_person_reference,
    validate_payload_ids,
)


# ---------------------------------------------------------------------------
# 引用断言：委托 ids.reference_*，只校验不铸造
# ---------------------------------------------------------------------------

def test_assert_person_reference_accepts_minted_id():
    pid = ids.new_id("P")
    assert assert_person_reference(pid) == pid


def test_assert_person_reference_rejects_bad_values():
    for bad in ("", None, "P-", "XX-abc123", "E-abc123", "我自己拼的P-1234"):
        with pytest.raises(identity.FusionIdentityError):
            assert_person_reference(bad)


def test_assert_entity_reference():
    eid = ids.new_id("E")
    assert assert_entity_reference(eid) == eid
    with pytest.raises(identity.FusionIdentityError):
        assert_entity_reference("P-abc1234")  # 类别不对


def test_assert_is_validate_only_not_mint():
    """断言只校验格式（ids 契约），绝不铸造新 ID；登记强制由 ReferenceGuard 承担。"""
    minted_before = ids.new_id("P")  # 铸造走 ids，fusion 不参与
    assert assert_person_reference(minted_before) == minted_before
    with pytest.raises(identity.FusionIdentityError):
        assert_person_reference("P-000")  # 格式不合法（后缀 <4 位）→ 拒


# ---------------------------------------------------------------------------
# payload 扫描（纯函数）
# ---------------------------------------------------------------------------

def test_validate_payload_ids_finds_violations_in_nested_payloads():
    payload = {
        "payer_person_id": "P-good1234",          # 合规
        "quote": {"payee_person_id": "not-an-id"},  # 字段未收录 → 跳过（不误报）
        "items": [
            {"person_id": "E-wrong-prefix"},      # 违规：P 字段给了 E 前缀
            {"account_id": "A-1234abcd"},         # 合规
            {"relation_id": "R-xyz1"},            # 合规
        ],
        "entity_id": "E-",                        # 违规：后缀太短
    }
    violations = validate_payload_ids(payload)
    fields = {(v["field"], v["value"]) for v in violations}
    assert ("person_id", "E-wrong-prefix") in fields
    assert ("entity_id", "E-") in fields
    assert len(violations) == 2
    assert violations[0]["expected_prefix"] in ("P", "E")


def test_validate_payload_ids_clean_payload():
    assert validate_payload_ids({"person_id": "P-abc1234", "tx_id": "TX-deadbeef"}) == []
    assert validate_payload_ids(None) == []
    assert validate_payload_ids([]) == []


# ---------------------------------------------------------------------------
# ReferenceGuard：ids 铸造、他模块只引用
# ---------------------------------------------------------------------------

def test_guard_registers_only_via_reference_validation():
    guard = ReferenceGuard()
    pid = ids.new_id("P")
    eid = ids.new_id("E")
    guard.observe_person(pid)
    guard.observe_entity(eid)
    assert guard.is_known_person(pid) and guard.is_known_entity(eid)
    assert guard.known_person_count == 1 and guard.known_entity_count == 1
    # 非法引用进不了登记处
    with pytest.raises(identity.FusionIdentityError):
        guard.observe_person("E-not-a-person")


def test_check_payload_flags_unregistered_person_reference():
    """跨模块 payload 出现未登记的 person_id → 违反『只引用不铸造』策略。"""
    guard = ReferenceGuard()
    known = ids.new_id("P")
    guard.observe_person(known)
    report = guard.check_payload({
        "person_id": known,             # 已登记 → 合规
        "payer_person_id": "P-sneaky01",  # 未登记 → 疑似自造
    })
    assert not report["ok"]
    assert report["violations"] == []
    unregistered = {(u["field"], u["value"]) for u in report["unregistered_references"]}
    assert ("payer_person_id", "P-sneaky01") in unregistered


def test_check_payload_all_ok_after_observation():
    guard = ReferenceGuard()
    payload = {"person_id": "P-aaa1111", "entity_id": "E-bbb2222"}
    report = guard.check_payload(payload)
    assert not report["ok"]  # 都没登记
    guard.observe_person(payload["person_id"])
    guard.observe_entity(payload["entity_id"])
    report = guard.check_payload(payload)
    assert report["ok"] and not report["violations"]
    assert report["unregistered_references"] == []


def test_check_payload_format_violation_not_double_counted():
    guard = ReferenceGuard()
    report = guard.check_payload({"person_id": "garbage"})
    assert len(report["violations"]) == 1
    assert report["unregistered_references"] == []  # 格式违规不重复计入未登记