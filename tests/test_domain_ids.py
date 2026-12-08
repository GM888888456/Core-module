# -*- coding: utf-8 -*-
"""ids 领域测试：person_id/entity_id 铸造唯一性与格式、只读引用入口。

断言基于 src/nucleus/domains/ids.py 真实 API。
"""
import re

import pytest

from nucleus.domains import ids


class TestNewId:
    def test_all_prefixes_mint_with_correct_shape(self):
        pattern = re.compile(r"^[A-Z]{1,2}-[0-9a-zA-Z]{4,32}$")
        for prefix, category in ids.ID_PREFIXES.items():
            value = ids.new_id(prefix)
            assert value.startswith(prefix + "-"), (prefix, value)
            assert pattern.match(value), value
            assert ids.category_of(value) == category

    def test_uniqueness_across_many_mints(self):
        minted = [ids.new_id("P") for _ in range(2000)]
        assert len(set(minted)) == 2000          # 同进程内铸造过的不再发出
        assert all(ids.validate_id(v, "P") for v in minted)

    def test_prefix_case_insensitive_input(self):
        assert ids.new_id("p").startswith("P-")

    def test_unknown_prefix_rejected(self):
        with pytest.raises(ValueError):
            ids.new_id("ZZ")
        with pytest.raises(ValueError):
            ids.new_id("")


class TestValidateId:
    def test_valid_forms(self):
        assert ids.validate_id("P-abcdef123456")
        assert ids.validate_id("EV-abcd1234")
        assert ids.validate_id("TX-AB12")        # 4 位下界
        assert ids.validate_id("  P-abcdef123456  ")  # 去空白

    def test_invalid_forms(self):
        for bad in ("", None, "P-", "P-abc", "p-abcdef123456",  # 前缀须大写
                    "X-abcdef123456", "P-abc!def123456", "P-" + "a" * 33):
            assert not ids.validate_id(bad), bad

    def test_prefix_argument(self):
        assert ids.validate_id("P-abcdef123456", "P")
        assert not ids.validate_id("E-abcdef123456", "P")
        assert ids.validate_id("E-abcdef123456", prefix="E")

    def test_category_of(self):
        assert ids.category_of("P-abc123") == "person"
        assert ids.category_of("E-abc123") == "entity"
        assert ids.category_of("MQ-abc123") == "medical_quote"
        assert ids.category_of("garbage") is None
        assert ids.category_of("") is None


class TestRegisterExisting:
    def test_register_valid_legacy_id(self):
        assert ids.register_existing("P-legacy0001") is True
        # 登记后铸造不会撞号（_minted 防碰撞登记生效）
        assert "P-legacy0001" in ids._minted

    def test_register_invalid_rejected(self):
        assert ids.register_existing("not-an-id") is False
        assert ids.register_existing("") is False


class TestReferenceEntry:
    """其他模块只引用不铸造：reference_* 是唯一合法入口。"""

    def test_reference_person_id_passes_valid(self):
        pid = ids.new_id("P")
        assert ids.reference_person_id(pid) == pid
        assert ids.reference_person_id("  P-abcdef123456  ") == "P-abcdef123456"

    def test_reference_person_id_rejects_foreign_and_garbage(self):
        with pytest.raises(ValueError):
            ids.reference_person_id("E-abcdef123456")   # 实体 ID 不能当 person 引用
        with pytest.raises(ValueError):
            ids.reference_person_id("selfmade-person")   # 自造 ID 绕过登记 → 拒绝
        with pytest.raises(ValueError):
            ids.reference_person_id("")

    def test_reference_entity_id(self):
        eid = ids.new_id("E")
        assert ids.reference_entity_id(eid) == eid
        with pytest.raises(ValueError):
            ids.reference_entity_id("P-abcdef123456")
        with pytest.raises(ValueError):
            ids.reference_entity_id("E-bad")


class TestIdRegistry:
    def test_mint_and_contains(self):
        reg = ids.IdRegistry()
        value = reg.mint("P")
        assert value in reg
        assert reg.known == {value}

    def test_absorb_valid_and_invalid(self):
        reg = ids.IdRegistry()
        assert reg.absorb("P-absorbed1") is True
        assert "P-absorbed1" in reg
        assert reg.absorb("garbage") is False
        assert len(reg.known) == 1

    def test_absorb_registers_against_module_mint_collision(self):
        reg = ids.IdRegistry()
        legacy = "P-legacyabsorb"
        assert reg.absorb(legacy) is True
        assert legacy in ids._minted   # 后续铸造不会撞上它