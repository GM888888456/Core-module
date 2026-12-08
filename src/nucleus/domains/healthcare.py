# -*- coding: utf-8 -*-
"""Healthcare 领域（方案 5.4）：医疗纯计算 + 治疗命令链 + 隐私/模式治理。

从 Medical 插件（hospital.py / catalog.py / period.py / endocrine_engine.py）
原生迁入：**拆掉 AstrBot API 依赖**，全部为纯函数/纯状态类，路由层
（health_routes）与插件只调本模块公开 API。

硬约束（方案 ③）：

1. 治疗命令链 ``MedicalQuoteCreated → FinanceAuthorizationRequested →
   PaymentReceipt → TreatmentExecuted``；任一步失败链即终止并记录原因，
   **失败不假装成功**——没有真实回执绝不出 ``TreatmentExecuted``。
2. 健康数据一律 ``PRIVATE``；读取需 ``health:read`` scope
   （``HEALTH_READ_SCOPE``，与 auth.require_scope / permissions 命名对齐）。
3. 药价必须带 ``quote_source`` / ``quoted_at`` / ``price_version`` 三件套，
   缺一拒收（报价可追溯）。
4. **模拟医疗 vs 真实医疗 domain mode 隔离**：``SIMULATED_MEDICAL`` 模式
   不动真钱、回执打 simulated 标记、执行记录标模拟；``REAL_MEDICAL``
   模式必须有真实 Finance 回执才允许执行。两种模式的数据不得互串。
5. 跨域资金协作只走注入的授权回调（authorized API collaboration）：
   本模块**不 import** banking/market 内部实现，回调由路由层接线。
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Callable

from . import ids
from .banking import to_cents


def _cents_passthrough(value: Any) -> int | None:
    """分值原样归一（``total_cents`` 字段口径即整数分，**不得**再乘 100）。

    整数/整数值数值 → int 分；bool/非数/亚分小数/非有限 → None。
    """
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, Decimal):
        number = value
    elif isinstance(value, float):
        number = Decimal(str(value))
    else:
        try:
            number = Decimal(str(value).strip())
        except (ArithmeticError, TypeError, ValueError):
            return None
    if not number.is_finite() or number != number.to_integral_value():
        return None
    return int(number)

DOMAIN = "healthcare"
HEALTH_READ_SCOPE = "health:read"
HEALTH_WRITE_SCOPE = "health:write"
VISIBILITY_PRIVATE = "PRIVATE"

#: domain mode：模拟医疗 / 真实医疗（隔离，见模块 docstring 第 4 条）。
MODE_SIMULATED = "SIMULATED_MEDICAL"
MODE_REAL = "REAL_MEDICAL"
DOMAIN_MODES = frozenset({MODE_SIMULATED, MODE_REAL})

#: 治疗链事件序列（顺序即契约）。
TREATMENT_CHAIN_STEPS = (
    "MedicalQuoteCreated",
    "FinanceAuthorizationRequested",
    "PaymentReceipt",
    "TreatmentExecuted",
)


class HealthcareError(ValueError):
    """医疗域拒绝的一次操作。"""


# ---------------------------------------------------------------------------
# 纯计算：挂号 / 就诊报价 / 医保结算（迁自 hospital.py / catalog.py）
# ---------------------------------------------------------------------------

#: 号别挂号费（元）。目录数据在插件 catalog.py，这里只留结算规则。
REGISTRATION_FEES = {"普通": 1200, "专家": 5000, "特需": 20000}  # 分

#: 医保规则（迁自 hospital.py HOSPITAL["rules"]）：起付线 / 报销比例 / 年度封顶。
INSURANCE_RULES = {
    "outpatient": {"deductible_cents": 20000, "ratio": 0.55, "annual_cap_cents": 2_000_000},
    "inpatient": {"deductible_cents": 80000, "ratio": 0.82, "annual_cap_cents": 10_000_000},
}


def registration_fee(tier: str = "普通") -> int:
    """挂号费（分）。认不出的号别按普通。"""
    return int(REGISTRATION_FEES.get(str(tier or "普通"), REGISTRATION_FEES["普通"]))


def visit_quote(department_fees: dict[str, Any], tier: str = "普通",
                exam_prices_cents: list[int] | None = None,
                drug_total_cents: int = 0) -> dict[str, Any]:
    """一次门诊 = 挂号费 + 诊疗费 + 检查费 + 药费（全整数分）。

    ``department_fees`` 是科室的号别价目（{"普通": 12, "专家": 50, ...}，元），
    由目录层（catalog）注入；本函数只做算术，不查目录。
    """
    reg_cents = registration_fee(tier)
    raw_consult = (department_fees or {}).get(str(tier or "普通"), 0)
    consult_cents = to_cents(raw_consult) or 0
    exam_cents = sum(int(x) for x in (exam_prices_cents or []))
    drug_cents = int(drug_total_cents or 0)
    total = reg_cents + consult_cents + exam_cents + drug_cents
    return {
        "registration_cents": reg_cents,
        "consult_cents": consult_cents,
        "exam_cents": exam_cents,
        "drug_cents": drug_cents,
        "total_cents": total,
        "currency": "CNY",
    }


def insurance_settle(total_cents: int, rule: str = "outpatient",
                     reimbursed_this_year_cents: int = 0) -> dict[str, Any]:
    """医保结算：起付线以下自付，以上按比例报销，年度封顶收口。"""
    rule_row = INSURANCE_RULES.get(str(rule or "outpatient"), INSURANCE_RULES["outpatient"])
    total = int(total_cents or 0)
    above = max(0, total - int(rule_row["deductible_cents"]))
    reimbursable = int(above * float(rule_row["ratio"]))
    cap_left = max(0, int(rule_row["annual_cap_cents"]) - int(reimbursed_this_year_cents))
    reimbursed = min(reimbursable, cap_left)
    return {
        "total_cents": total,
        "deductible_cents": int(rule_row["deductible_cents"]),
        "reimbursed_cents": reimbursed,
        "self_pay_cents": total - reimbursed,
        "annual_cap_left_cents": cap_left,
    }


# ---------------------------------------------------------------------------
# 纯计算：生理期（迁自 period.py，去 AstrBot）
# ---------------------------------------------------------------------------

PERIOD_PHASES = ("月经期", "卵泡期", "排卵期", "黄体期")
PERIOD_DEFAULTS = {
    "cycle_days": 28, "bleed_days": 5, "ovulation_day": 14, "ovulation_window": 3,
}


def period_info(start: str | date | None, today: date | None = None,
                cycle_days: int = 28, bleed_days: int = 5,
                ovulation_day: int = 14, ovulation_window: int = 3,
                enabled: bool = True) -> dict[str, Any]:
    """今天处在周期第几天/什么阶段/下次哪天来。纯计算，无 IO。"""
    cycle = max(10, int(cycle_days or 28))
    bleed = max(1, min(int(bleed_days or 5), cycle - 6))
    today = today or date.today()
    if isinstance(start, str):
        try:
            begin = date.fromisoformat(start[:10])
        except (TypeError, ValueError):
            begin = today - timedelta(days=10)
    elif isinstance(start, date):
        begin = start
    else:
        begin = today - timedelta(days=10)
    if not enabled:
        return {"day": 0, "phase": "非生理期", "pain": 0, "cycle_days": cycle,
                "bleed_days": 0, "next_start": "", "start": str(start or "")}
    day = (today - begin).days % cycle + 1
    ovu_day = max(bleed + 1, min(cycle - 1, int(ovulation_day or 14)))
    window = max(1, min(9, int(ovulation_window or 3)))
    if day <= bleed:
        phase, pain = PERIOD_PHASES[0], min(3, bleed - day + 1)
    elif day < ovu_day - (window - 1) // 2:
        phase, pain = PERIOD_PHASES[1], 0
    elif ovu_day - (window - 1) // 2 <= day <= ovu_day + window // 2:
        phase, pain = PERIOD_PHASES[2], 0
    else:
        phase, pain = PERIOD_PHASES[3], 1
    next_start = (begin + timedelta(days=cycle)).isoformat()
    while next_start < today.isoformat():
        nxt = date.fromisoformat(next_start) + timedelta(days=cycle)
        next_start = nxt.isoformat()
    return {
        "day": day, "phase": phase, "pain": pain, "cycle_days": cycle,
        "bleed_days": bleed, "next_start": next_start,
        "start": begin.isoformat(), "today": today.isoformat(),
    }


# ---------------------------------------------------------------------------
# 纯计算：内分泌（迁自 endocrine_engine.py 的周期规律评估，去运行时依赖）
# ---------------------------------------------------------------------------

def cycle_regularity(cycle_lengths: list[int]) -> dict[str, Any]:
    """最近若干次周期长度的规律性评估（纯函数）。

    返回均值/极差/是否规律（极差 ≤ 7 天视为规律）。样本不足 2 次不判定。
    """
    samples = [int(x) for x in (cycle_lengths or []) if int(x) > 0]
    if len(samples) < 2:
        return {"samples": len(samples), "regular": None,
                "reason": "样本不足，不判定"}
    mean = sum(samples) / len(samples)
    spread = max(samples) - min(samples)
    return {
        "samples": len(samples),
        "mean_days": round(mean, 1),
        "min_days": min(samples),
        "max_days": max(samples),
        "spread_days": spread,
        "regular": spread <= 7,
    }


# ---------------------------------------------------------------------------
# 药价报价：三件套强制（quote_source / quoted_at / price_version）
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class DrugPriceQuote:
    """一条可追溯的药价报价。三件套缺一拒收。"""

    drug_id: str
    name: str
    price_cents: int
    quote_source: str      # 来源（新发地/药监/医院目录…）
    quoted_at: float       # 报价时间（epoch 秒）
    price_version: str     # 价格版本号

    def as_dict(self) -> dict[str, Any]:
        return {
            "drug_id": self.drug_id, "name": self.name,
            "price_cents": self.price_cents, "quote_source": self.quote_source,
            "quoted_at": self.quoted_at, "price_version": self.price_version,
        }


def drug_price_quote(drug_id: str, name: str, price, quote_source: str,
                     quoted_at: float | None = None,
                     price_version: str = "") -> DrugPriceQuote:
    source = str(quote_source or "").strip()
    version = str(price_version or "").strip()
    if not source:
        raise HealthcareError("药价缺 quote_source：报价必须可追溯")
    if not version:
        raise HealthcareError("药价缺 price_version：报价必须带版本")
    cents = to_cents(price)
    if cents is None or cents < 0:
        raise HealthcareError("药价金额不对: %r" % price)
    return DrugPriceQuote(
        drug_id=str(drug_id or ""), name=str(name or ""), price_cents=cents,
        quote_source=source,
        quoted_at=float(quoted_at if quoted_at is not None else time.time()),
        price_version=version,
    )


# ---------------------------------------------------------------------------
# 治疗命令链：MedicalQuoteCreated → FinanceAuthorizationRequested →
#              PaymentReceipt → TreatmentExecuted
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ChainStepRecord:
    step: str
    ok: bool
    detail: str = ""
    at: float = field(default_factory=time.time)

    def as_dict(self) -> dict[str, Any]:
        return {"step": self.step, "ok": self.ok, "detail": self.detail, "at": self.at}


@dataclass
class TreatmentChainResult:
    chain_id: str
    status: str                       # COMPLETED / FAILED
    mode: str
    steps: list[ChainStepRecord] = field(default_factory=list)
    failure_step: str = ""
    failure_reason: str = ""
    executed: bool = False            # 只有真实执行成功才为 True
    simulated: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "chain_id": self.chain_id, "status": self.status, "mode": self.mode,
            "steps": [s.as_dict() for s in self.steps],
            "failure_step": self.failure_step, "failure_reason": self.failure_reason,
            "executed": self.executed, "simulated": self.simulated,
        }


class TreatmentChain:
    """治疗命令链编排器。

    跨域协作走注入回调（授权 API 协作），**不 import Finance/Market 内部**：

    - ``finance_authorize(request) -> dict``：发起 FinanceAuthorizationRequested，
      期望 ``{"ok": bool, "authorization_id"?, "reason"?}``；
    - ``finance_settle(request) -> dict``：拿 PaymentReceipt，
      期望 ``{"ok": bool, "receipt_id"?, "tx_id"?, "reason"?}``。

    路由层把这两个回调接到 banking 命令链（quote→authorize→execute→receipt）上；
    领域层只认回执里的 ``ok``。
    """

    def __init__(self,
                 finance_authorize: Callable[[dict[str, Any]], dict[str, Any]],
                 finance_settle: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
        if not callable(finance_authorize) or not callable(finance_settle):
            raise HealthcareError("必须注入 finance_authorize / finance_settle 回调")
        self._authorize = finance_authorize
        self._settle = finance_settle
        self._lock = threading.RLock()
        self._chains: dict[str, TreatmentChainResult] = {}

    def run(self, quote: dict[str, Any], *, mode: str = MODE_REAL,
            idempotency_key: str = "", payer_person_id: str = "",
            treatment_id: str | None = None) -> TreatmentChainResult:
        """跑一条治疗链。失败即止：任何一步不 ok，链 FAILED，不出 TreatmentExecuted。"""
        domain_mode = str(mode or MODE_REAL).upper()
        if domain_mode not in DOMAIN_MODES:
            raise HealthcareError("未知 domain mode: %r" % domain_mode)
        # 金额口径修复（2026-12-08，Agent000 发现）：total_cents 已是「分」，
        # 原样取用；amount 是「元」，才经 to_cents 换算。原实现对 total_cents
        # 再做 to_cents，金额放大 100 倍（50 元 → 5000 元）。
        if "total_cents" in quote:
            amount_cents = _cents_passthrough(quote.get("total_cents"))
            if amount_cents is None:
                raise HealthcareError("total_cents 必须为有效整数分值: %r"
                                      % (quote.get("total_cents"),))
        else:
            amount_cents = to_cents(quote.get("amount", 0))
        if amount_cents is None or amount_cents <= 0:
            raise HealthcareError("治疗报价金额必须为正")
        key = str(idempotency_key or "").strip() or ids.new_id("TR")
        result = TreatmentChainResult(chain_id=key, status="COMPLETED",
                                      mode=domain_mode)
        with self._lock:
            self._chains[key] = result

        request = {
            "idempotency_key": key,
            "amount_cents": amount_cents,
            "quote": dict(quote),
            "payer_person_id": str(payer_person_id or ""),
            "mode": domain_mode,
        }

        def fail(step: str, reason: str) -> TreatmentChainResult:
            result.steps.append(ChainStepRecord(step, False, str(reason)))
            result.status = "FAILED"
            result.failure_step = step
            result.failure_reason = str(reason)
            return result

        # 1. MedicalQuoteCreated
        if not quote.get("drug_quotes") and not quote.get("items"):
            return fail("MedicalQuoteCreated", "报价缺明细（items/drug_quotes）")
        result.steps.append(ChainStepRecord("MedicalQuoteCreated", True,
                                            "金额 %d 分" % amount_cents))

        # 2. FinanceAuthorizationRequested（模拟模式不动真钱，跳过资金授权）
        if domain_mode == MODE_SIMULATED:
            result.steps.append(ChainStepRecord(
                "FinanceAuthorizationRequested", True, "模拟模式：不动真钱"))
            result.steps.append(ChainStepRecord(
                "PaymentReceipt", True, "模拟模式：合成回执，simulated=True"))
        else:
            try:
                auth = self._authorize(dict(request)) or {}
            except Exception as exc:  # 回调炸了也是失败，不装成功
                return fail("FinanceAuthorizationRequested",
                            "%s: %s" % (type(exc).__name__, exc))
            if not auth.get("ok"):
                return fail("FinanceAuthorizationRequested",
                            str(auth.get("reason") or "授权被拒绝"))
            result.steps.append(ChainStepRecord(
                "FinanceAuthorizationRequested", True,
                str(auth.get("authorization_id") or "authorized")))

            # 3. PaymentReceipt：必须拿到真实回执
            try:
                receipt = self._settle(dict(request)) or {}
            except Exception as exc:
                return fail("PaymentReceipt", "%s: %s" % (type(exc).__name__, exc))
            if not receipt.get("ok"):
                return fail("PaymentReceipt",
                            str(receipt.get("reason") or "支付未成功"))
            if receipt.get("simulated"):
                return fail("PaymentReceipt", "真实模式收到模拟回执，拒绝执行")
            result.steps.append(ChainStepRecord(
                "PaymentReceipt", True,
                str(receipt.get("receipt_id") or receipt.get("tx_id") or "paid")))

        # 4. TreatmentExecuted：只有前三步全过才到这里
        executed_id = treatment_id or ids.new_id("TR")
        result.steps.append(ChainStepRecord(
            "TreatmentExecuted", True,
            ("模拟执行 " if domain_mode == MODE_SIMULATED else "真实执行 ") + executed_id))
        result.executed = True
        result.simulated = domain_mode == MODE_SIMULATED
        with self._lock:
            self._chains[key] = result
        return result

    def get(self, chain_id: str) -> TreatmentChainResult | None:
        with self._lock:
            return self._chains.get(str(chain_id or ""))


# ---- scope 辅助（路由层把 Principal.scopes 传进来） -------------------------

def require_health_read(scopes: frozenset[str] | set[str]) -> None:
    """健康数据（PRIVATE）读取守卫：``health:read`` 或 ``admin:*``。"""
    if HEALTH_READ_SCOPE in scopes or "admin:*" in scopes:
        return
    raise PermissionError("insufficient_scope: 需要 %s" % HEALTH_READ_SCOPE)


def assert_private_record(visibility: str) -> None:
    """健康记录一律 PRIVATE；想公开必须走显式治理流程，不是默认。"""
    if str(visibility or "").upper() != VISIBILITY_PRIVATE:
        raise HealthcareError("健康数据必须 PRIVATE，收到 %r" % visibility)


__all__ = [
    "DOMAIN", "HEALTH_READ_SCOPE", "HEALTH_WRITE_SCOPE", "VISIBILITY_PRIVATE",
    "MODE_SIMULATED", "MODE_REAL", "DOMAIN_MODES", "TREATMENT_CHAIN_STEPS",
    "HealthcareError",
    "REGISTRATION_FEES", "INSURANCE_RULES",
    "registration_fee", "visit_quote", "insurance_settle",
    "PERIOD_PHASES", "PERIOD_DEFAULTS", "period_info", "cycle_regularity",
    "DrugPriceQuote", "drug_price_quote",
    "ChainStepRecord", "TreatmentChainResult", "TreatmentChain",
    "require_health_read", "assert_private_record",
]