# -*- coding: utf-8 -*-
"""healthcare 领域测试：治疗命令链、health:read scope、模拟/真实 mode 隔离、
纯计算（挂号/报价/医保/生理期/周期规律）与药价三件套。

断言基于 src/nucleus/domains/healthcare.py 真实 API。
"""
from datetime import date

import pytest

from nucleus.domains import SCOPE_CONTRACT, healthcare


# ---------------------------------------------------------------------------
# 域常量与 scope
# ---------------------------------------------------------------------------

class TestConstants:
    def test_domain_modes_and_chain_steps(self):
        assert healthcare.DOMAIN == "healthcare"
        assert healthcare.MODE_SIMULATED == "SIMULATED_MEDICAL"
        assert healthcare.MODE_REAL == "REAL_MEDICAL"
        assert healthcare.DOMAIN_MODES == {"SIMULATED_MEDICAL", "REAL_MEDICAL"}
        assert healthcare.TREATMENT_CHAIN_STEPS == (
            "MedicalQuoteCreated", "FinanceAuthorizationRequested",
            "PaymentReceipt", "TreatmentExecuted")

    def test_scope_contract_alignment(self):
        assert healthcare.HEALTH_READ_SCOPE == "health:read"
        assert healthcare.HEALTH_WRITE_SCOPE == "health:write"
        assert healthcare.HEALTH_READ_SCOPE in SCOPE_CONTRACT
        assert healthcare.HEALTH_WRITE_SCOPE in SCOPE_CONTRACT

    def test_require_health_read(self):
        healthcare.require_health_read({"health:read"})
        healthcare.require_health_read({"admin:*"})
        with pytest.raises(PermissionError):
            healthcare.require_health_read(set())
        with pytest.raises(PermissionError):
            healthcare.require_health_read({"health:write"})

    def test_assert_private_record(self):
        healthcare.assert_private_record("PRIVATE")
        healthcare.assert_private_record("private")
        for bad in ("GROUP", "PUBLIC", "", None):
            with pytest.raises(healthcare.HealthcareError):
                healthcare.assert_private_record(bad)


# ---------------------------------------------------------------------------
# 纯计算：挂号 / 就诊报价 / 医保结算
# ---------------------------------------------------------------------------

class TestPureCalculations:
    def test_registration_fee(self):
        assert healthcare.registration_fee("普通") == 1200
        assert healthcare.registration_fee("专家") == 5000
        assert healthcare.registration_fee("特需") == 20000
        assert healthcare.registration_fee("不存在的号别") == 1200  # 兜底普通

    def test_visit_quote_sums_all_parts(self):
        quote = healthcare.visit_quote(
            {"普通": 12, "专家": 50}, tier="专家",
            exam_prices_cents=[1000, 2000], drug_total_cents=500)
        assert quote["registration_cents"] == 5000
        assert quote["consult_cents"] == 5000      # 50 元 → 分
        assert quote["exam_cents"] == 3000
        assert quote["drug_cents"] == 500
        assert quote["total_cents"] == 13500
        assert quote["currency"] == "CNY"

    def test_insurance_settle_below_deductible(self):
        r = healthcare.insurance_settle(15000)     # 起付线 200 元
        assert r["reimbursed_cents"] == 0
        assert r["self_pay_cents"] == 15000
        assert r["deductible_cents"] == 20000

    def test_insurance_settle_ratio(self):
        r = healthcare.insurance_settle(50000)     # 超起付线 300 元 × 0.55
        assert r["reimbursed_cents"] == 16500
        assert r["self_pay_cents"] == 33500

    def test_insurance_settle_annual_cap(self):
        r = healthcare.insurance_settle(50000, reimbursed_this_year_cents=1_990_000)
        assert r["annual_cap_left_cents"] == 10000
        assert r["reimbursed_cents"] == 10000      # 封顶收口

    def test_period_info(self):
        info = healthcare.period_info("2026-12-01", today=date(2026, 12, 8))
        assert info["day"] == 8
        assert info["phase"] == "卵泡期"           # 第 8 天：经后、排卵前
        assert info["start"] == "2026-12-01"
        assert info["next_start"] == "2026-12-29"  # 28 天周期
        assert info["today"] == "2026-12-08"

    def test_period_info_menstrual_phase(self):
        info = healthcare.period_info("2026-12-01", today=date(2026, 12, 3))
        assert info["phase"] == "月经期"
        assert 0 < info["pain"] <= 3

    def test_period_info_disabled_and_bad_start(self):
        off = healthcare.period_info("2026-12-01", enabled=False)
        assert off["day"] == 0 and off["phase"] == "非生理期"
        fallback = healthcare.period_info("不是日期", today=date(2026, 12, 8))
        assert fallback["day"] == 11               # 认不出 → today-10d 兜底

    def test_cycle_regularity(self):
        regular = healthcare.cycle_regularity([28, 29, 28])
        assert regular["regular"] is True
        assert regular["mean_days"] == 28.3
        assert regular["spread_days"] == 1
        irregular = healthcare.cycle_regularity([25, 40])
        assert irregular["regular"] is False
        insufficient = healthcare.cycle_regularity([30])
        assert insufficient["regular"] is None
        assert healthcare.cycle_regularity([])["samples"] == 0


# ---------------------------------------------------------------------------
# 药价三件套：quote_source / quoted_at / price_version 缺一拒收
# ---------------------------------------------------------------------------

class TestDrugPriceQuote:
    def test_valid_quote_traceable(self):
        quote = healthcare.drug_price_quote(
            "D-1", "布洛芬", "12.50", "医院目录", price_version="v2026-12")
        assert quote.price_cents == 1250
        assert quote.quote_source == "医院目录"
        assert quote.price_version == "v2026-12"
        assert quote.quoted_at > 0

    def test_missing_source_or_version_rejected(self):
        with pytest.raises(healthcare.HealthcareError):
            healthcare.drug_price_quote("D-1", "药", "10", "", price_version="v1")
        with pytest.raises(healthcare.HealthcareError):
            healthcare.drug_price_quote("D-1", "药", "10", "新发地", price_version="  ")

    def test_bad_price_rejected(self):
        for bad in ("-1", "abc", None, -5):
            with pytest.raises(healthcare.HealthcareError):
                healthcare.drug_price_quote("D-1", "药", bad, "新发地",
                                            price_version="v1")


# ---------------------------------------------------------------------------
# 治疗命令链：失败即止、失败不假装成功、模拟/真实隔离
# ---------------------------------------------------------------------------

def _ok_authorize(request):
    return {"ok": True, "authorization_id": "AZ-1"}


def _ok_settle(request):
    return {"ok": True, "receipt_id": "RC-1", "tx_id": "TX-1"}


class TestTreatmentChain:
    def test_requires_callable_callbacks(self):
        with pytest.raises(healthcare.HealthcareError):
            healthcare.TreatmentChain(None, _ok_settle)
        with pytest.raises(healthcare.HealthcareError):
            healthcare.TreatmentChain(_ok_authorize, "not-callable")

    def test_real_mode_full_chain(self):
        seen = []
        chain = healthcare.TreatmentChain(
            lambda req: (seen.append(("authorize", req)), _ok_authorize(req))[1],
            lambda req: (seen.append(("settle", req)), _ok_settle(req))[1],
        )
        result = chain.run({"total_cents": 5000, "items": [{"name": "药"}]},
                           payer_person_id="P-1")
        assert result.status == "COMPLETED"
        assert result.executed is True and result.simulated is False
        assert [s.step for s in result.steps] == list(healthcare.TREATMENT_CHAIN_STEPS)
        assert all(s.ok for s in result.steps)
        # 回调收到完整请求（含幂等键与 mode）
        kinds = [k for k, _ in seen]
        assert kinds == ["authorize", "settle"]
        request = seen[0][1]
        assert request["mode"] == "REAL_MEDICAL"
        # 已修复（2026-12-08）：total_cents 原样取用，不再 ×100
        assert request["amount_cents"] == 5000
        assert request["payer_person_id"] == "P-1"
        assert request["idempotency_key"]
        assert chain.get(result.chain_id) is result

    def test_simulated_mode_never_touches_finance(self):
        calls = {"authorize": 0, "settle": 0}

        def auth(req):
            calls["authorize"] += 1
            return {"ok": True}

        def settle(req):
            calls["settle"] += 1
            return {"ok": True}

        chain = healthcare.TreatmentChain(auth, settle)
        result = chain.run({"total_cents": 5000, "items": [{}]},
                           mode=healthcare.MODE_SIMULATED)
        assert calls == {"authorize": 0, "settle": 0}   # 模拟模式不动真钱
        assert result.status == "COMPLETED"
        assert result.executed is True
        assert result.simulated is True                 # 回执打模拟标记
        assert result.mode == "SIMULATED_MEDICAL"
        details = " ".join(s.detail for s in result.steps)
        assert "模拟" in details

    def test_real_mode_rejects_simulated_receipt(self):
        chain = healthcare.TreatmentChain(
            _ok_authorize,
            lambda req: {"ok": True, "receipt_id": "RC", "simulated": True},
        )
        result = chain.run({"total_cents": 100, "items": [1]})
        assert result.status == "FAILED"
        assert result.failure_step == "PaymentReceipt"
        assert result.executed is False                 # 绝不出 TreatmentExecuted
        assert "TreatmentExecuted" not in [s.step for s in result.steps]

    def test_authorize_failure_stops_chain(self):
        chain = healthcare.TreatmentChain(
            lambda req: {"ok": False, "reason": "余额不足"}, _ok_settle)
        result = chain.run({"total_cents": 100, "items": [1]})
        assert result.status == "FAILED"
        assert result.failure_step == "FinanceAuthorizationRequested"
        assert result.failure_reason == "余额不足"
        assert [s.step for s in result.steps] == [
            "MedicalQuoteCreated", "FinanceAuthorizationRequested"]

    def test_settle_failure_and_callback_exception(self):
        chain = healthcare.TreatmentChain(_ok_authorize,
                                          lambda req: {"ok": False, "reason": "支付失败"})
        result = chain.run({"total_cents": 100, "items": [1]})
        assert result.failure_step == "PaymentReceipt"

        def boom(req):
            raise RuntimeError("finance down")

        chain2 = healthcare.TreatmentChain(boom, _ok_settle)
        r2 = chain2.run({"total_cents": 100, "items": [1]})
        assert r2.status == "FAILED"
        assert r2.failure_step == "FinanceAuthorizationRequested"
        assert "RuntimeError" in r2.failure_reason and "finance down" in r2.failure_reason

        chain3 = healthcare.TreatmentChain(_ok_authorize, boom)
        r3 = chain3.run({"total_cents": 100, "items": [1]})
        assert r3.failure_step == "PaymentReceipt"

    def test_quote_without_details_fails_first_step(self):
        chain = healthcare.TreatmentChain(_ok_authorize, _ok_settle)
        result = chain.run({"total_cents": 100})
        assert result.status == "FAILED"
        assert result.failure_step == "MedicalQuoteCreated"

    def test_mode_and_amount_validation(self):
        chain = healthcare.TreatmentChain(_ok_authorize, _ok_settle)
        with pytest.raises(healthcare.HealthcareError):
            chain.run({"total_cents": 100, "items": [1]}, mode="HALF_MEDICAL")
        for bad_quote in ({"total_cents": 0, "items": [1]},
                          {"amount": -5, "items": [1]},
                          {"items": [1]}):
            with pytest.raises(healthcare.HealthcareError):
                chain.run(bad_quote)

    def test_total_cents_passthrough_boundaries(self):
        """_cents_passthrough 边界（2026-12-08 金额口径修复）：
        total_cents 原样取用；亚分小数/bool/非数拒绝；amount（元）才换算。"""
        chain = healthcare.TreatmentChain(_ok_authorize, _ok_settle)
        # 整数字符串通过（整数值）
        result = chain.run({"total_cents": "5000", "items": [1]})
        assert result.status == "COMPLETED"
        # 亚分小数拒绝
        with pytest.raises(healthcare.HealthcareError):
            chain.run({"total_cents": 5000.5, "items": [1]})
        # bool 拒绝
        with pytest.raises(healthcare.HealthcareError):
            chain.run({"total_cents": True, "items": [1]})
        # 非数拒绝
        with pytest.raises(healthcare.HealthcareError):
            chain.run({"total_cents": "很多钱", "items": [1]})
        # amount 是「元」：50 元 → 5000 分（to_cents 换算仍保留）
        seen = []

        def auth(req):
            seen.append(req)
            return {"ok": True}

        chain2 = healthcare.TreatmentChain(auth, _ok_settle)
        chain2.run({"amount": "50.00", "items": [1]})
        assert seen[0]["amount_cents"] == 5000

    def test_explicit_idempotency_key_becomes_chain_id(self):
        chain = healthcare.TreatmentChain(_ok_authorize, _ok_settle)
        result = chain.run({"total_cents": 100, "items": [1]},
                           idempotency_key="TR-KEY-1")
        assert result.chain_id == "TR-KEY-1"
        assert chain.get("TR-KEY-1") is result
        assert chain.get("nope") is None