# -*- coding: utf-8 -*-
"""Banking / Finance 领域（方案 5.2）：账本命令链的唯一权威实现。

从 Finance 插件（ledger.py / idempotency.py / money.py）原生迁入，纯计算、
无 AstrBot / 网络 / IO 依赖；路由层（finance_routes）与插件只调本模块公开 API。

硬约束（方案 ①）：

1. ``Ledger.apply()`` 是**唯一资金变更入口**——余额、储蓄、 owed_to_user 的
   任何变化都必须经过它追加一条流水；不存在旁路 setter。
2. 金额一律**整数分**（``amount_cents``），中间计算用 ``Decimal``；
   禁止 float 累加（浮点 0.1+0.2 的噪声会被用户看到）。
3. 流水 **append-only**：余额永远可由 ``recompute_balance()`` 从流水重算；
   冲正只能追加 ``REVERSAL`` 补偿流水，不改旧流水。
4. 命令链 ``quote → authorize/approve → execute → receipt`` 全链共用
   **同一个 ``idempotency_key``**：重放不二次扣款，同 key 不同账拒绝。
5. ``banking`` domain scope（``banking:write`` / ``banking:read``，与
   ``permissions.require_domain_scope`` 的 ``data:<action>:domain:banking``
   前缀约定兼容）；账户默认 ``PRIVATE``（私有账户不进群可见面）。
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Callable

from amo_data.domains import ids

# ---------------------------------------------------------------------------
# 域常量与 scope
# ---------------------------------------------------------------------------

DOMAIN = "banking"
LEDGER_DOMAIN = "banking.ledger"
FINANCE_DOMAIN = "banking.finance"

WRITE_SCOPE = "banking:write"
READ_SCOPE = "banking:read"
#: 私有账户可见性（与 amo_data.enums.Visibility.PRIVATE 同值）。
ACCOUNT_VISIBILITY = "PRIVATE"
ALLOWED_VISIBILITIES = frozenset({"PRIVATE", "RELATIONSHIP", "GROUP", "PUBLIC"})

#: 入账/出账方向（apply 的 kind 词汇表，与 finance_routes TransactionType 对齐）。
INFLOW_KINDS = frozenset({
    "income", "transfer_in", "refund", "gift_in", "interest", "loan_disburse",
})
OUTFLOW_KINDS = frozenset({
    "expense", "transfer_out", "tax", "payment", "fee", "loan_repayment",
})
KINDS = INFLOW_KINDS | OUTFLOW_KINDS | {"reversal"}

CENT = Decimal("0.01")
MAX_ABS_CENTS = 100_000_000_000_000  # 一万亿元（分），超限拒收


class LedgerError(ValueError):
    """账本拒绝的一笔变更（金额不对/余额不足/状态不对）。"""


class IdempotencyConflict(LedgerError):
    """同一幂等号、不同账：拒绝执行，绝不静默复用。"""


class ChainStateError(LedgerError):
    """命令链状态机拒绝（未报价就 execute、重复 authorize 等）。"""


# ---------------------------------------------------------------------------
# 金额底座：整数分 + Decimal（禁 float 累加）
# ---------------------------------------------------------------------------

def to_cents(value: Any) -> int | None:
    """外部金额 → 整数分（ROUND_HALF_UP）；非有限数字/bool/超限 → None。

    与插件 money.to_decimal 同语义，但直接落到分：``2.675 → 268``，
    ``0.1+0.2`` 的浮点噪声不会进账本。
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        number = value
    elif isinstance(value, int):
        number = Decimal(value)
    elif isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        number = Decimal(str(value))
    elif isinstance(value, str):
        text = value.strip().replace(",", "").replace("，", "")
        text = text.replace("¥", "").replace("￥", "")
        if not text:
            return None
        try:
            number = Decimal(text)
        except (InvalidOperation, ValueError):
            return None
    else:
        return None
    if not number.is_finite() or abs(number) > MAX_ABS_CENTS:
        return None
    return int((number * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def from_cents(cents: int) -> Decimal:
    return (Decimal(int(cents)) / 100).quantize(CENT)


def money_text(cents: int) -> str:
    text = format(from_cents(cents), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


# ---------------------------------------------------------------------------
# 幂等层（语义对齐插件 idempotency.py：fresh / replay / conflict）
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class IdempotencyProbe:
    """一次写请求的「账目指纹」：同 key 必须同指纹，否则 conflict。"""

    amount_cents: int | None = None
    reason: str = ""
    payee: str = ""

    def fingerprint(self) -> tuple:
        return (self.amount_cents, str(self.reason or "").strip(),
                str(self.payee or "").strip())


class IdempotencyStore:
    """幂等号 → 首次结果。成功才记；失败单不锁死（补钱后同号可重试）。"""

    MAX_ITEMS = 500

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._records: dict[str, dict[str, Any]] = {}

    def check(self, key: str, probe: IdempotencyProbe) -> tuple[str, dict | None]:
        text = str(key or "").strip()
        if not text:
            return "fresh", None
        with self._lock:
            record = self._records.get(text)
        if record is None:
            return "fresh", None
        if not record.get("ok"):
            return "fresh", None  # 失败单可重试
        if record.get("fingerprint") != probe.fingerprint():
            raise IdempotencyConflict(
                "同一幂等号的账目不一致（%s）" % text,
            )
        return "replay", dict(record.get("result") or {}, repeated=True)

    def remember(self, key: str, probe: IdempotencyProbe, result: dict) -> bool:
        text = str(key or "").strip()
        if not text or not isinstance(result, dict) or not result.get("ok"):
            return False
        with self._lock:
            self._records[text] = {
                "ts": time.time(),
                "ok": True,
                "fingerprint": probe.fingerprint(),
                "result": dict(result),
            }
            if len(self._records) > self.MAX_ITEMS:
                for stale in sorted(self._records,
                                    key=lambda k: self._records[k].get("ts") or 0)[: len(self._records) - self.MAX_ITEMS]:
                    self._records.pop(stale, None)
        return True

    def lookup(self, key: str) -> dict | None:
        with self._lock:
            record = self._records.get(str(key or "").strip())
        return dict(record) if record else None


# ---------------------------------------------------------------------------
# 账户与流水（append-only）
# ---------------------------------------------------------------------------

@dataclass
class Account:
    account_id: str
    name: str
    visibility: str = ACCOUNT_VISIBILITY  # 私有账户默认 PRIVATE
    institution: str = ""
    created_at: float = field(default_factory=time.time)

    def as_dict(self) -> dict[str, Any]:
        return {
            "account_id": self.account_id, "name": self.name,
            "visibility": self.visibility, "institution": self.institution,
        }


@dataclass(frozen=True)
class Transaction:
    """一条流水。append-only：字段全只读，纠错走 REVERSAL 补偿流水。"""

    tx_id: str
    account_id: str
    kind: str
    amount_cents: int          # 有符号：入正出负
    reason: str = ""
    payee: str = ""
    idempotency_key: str = ""
    reverses_tx_id: str = ""
    created_at: float = field(default_factory=time.time)

    def as_dict(self) -> dict[str, Any]:
        return {
            "tx_id": self.tx_id, "account_id": self.account_id, "kind": self.kind,
            "amount_cents": self.amount_cents, "reason": self.reason,
            "payee": self.payee, "idempotency_key": self.idempotency_key,
            "reverses_tx_id": self.reverses_tx_id, "created_at": self.created_at,
        }


class BankingLedger:
    """账本状态 + 变更逻辑。所有变更都经 ``apply()`` 追加流水。"""

    def __init__(self, idempotency: IdempotencyStore | None = None) -> None:
        self._lock = threading.RLock()
        self._accounts: dict[str, Account] = {}
        self._transactions: list[Transaction] = []
        self.idempotency = idempotency or IdempotencyStore()

    # ---- 账户 ----

    def open_account(self, name: str, *, account_id: str | None = None,
                     visibility: str = ACCOUNT_VISIBILITY,
                     institution: str = "") -> Account:
        text = str(name or "").strip()
        if not text:
            raise LedgerError("账户名不能为空")
        vis = str(visibility or ACCOUNT_VISIBILITY).upper()
        if vis not in ALLOWED_VISIBILITIES:
            raise LedgerError("未知账户可见性: %r" % visibility)
        account = Account(
            account_id=account_id or ids.new_id("A"),
            name=text, visibility=vis, institution=str(institution or ""),
        )
        with self._lock:
            self._accounts[account.account_id] = account
        return account

    def get_account(self, account_id: str) -> Account | None:
        with self._lock:
            return self._accounts.get(str(account_id or ""))

    def assert_private(self, account_id: str) -> Account:
        """私有账户检查：非 PRIVATE 账户不得进入私域资金面。"""
        account = self.get_account(account_id)
        if account is None:
            raise LedgerError("unknown account: %r" % account_id)
        if account.visibility != ACCOUNT_VISIBILITY:
            raise LedgerError("账户 %s 非 PRIVATE，禁止私域操作" % account.account_id)
        return account

    # ---- 查询（余额永远等于流水之和） ----

    @property
    def transactions(self) -> tuple[Transaction, ...]:
        with self._lock:
            return tuple(self._transactions)

    def recompute_balance(self, account_id: str) -> int:
        """从 append-only 流水重算余额（分）。这是余额的**唯一**真源。"""
        account_id = str(account_id or "")
        total = 0
        with self._lock:
            for txn in self._transactions:
                if txn.account_id == account_id:
                    total += txn.amount_cents
        return total

    def balance(self, account_id: str) -> int:
        if self.get_account(account_id) is None:
            raise LedgerError("unknown account: %r" % account_id)
        return self.recompute_balance(account_id)

    def snapshot(self, account_id: str) -> dict[str, Any]:
        account = self.get_account(account_id)
        if account is None:
            raise LedgerError("unknown account: %r" % account_id)
        balance = self.recompute_balance(account_id)
        return {
            **account.as_dict(),
            "balance_cents": balance,
            "balance": float(from_cents(balance)),
            "transaction_count": sum(
                1 for t in self._transactions if t.account_id == account.account_id),
        }

    # ---- 唯一变更入口 ----

    def apply(self, account_id: str, amount, kind: str = "expense",
              reason: str = "", payee: str = "",
              idempotency_key: str = "") -> dict[str, Any]:
        """记一笔。``amount`` 为正数（元或分字符串/Decimal），方向由 kind 决定。

        返回 ``{"ok": True/False, ...}``；余额不足不抛异常，带 ``short`` 返回。
        同一 ``idempotency_key`` 重放返回首次结果（``repeated=True``），
        同 key 不同账抛 ``IdempotencyConflict``。
        """
        cents = to_cents(amount)
        if cents is None:
            return {"ok": False, "reason": "金额不对"}
        return self.apply_cents(account_id, cents, kind=kind, reason=reason,
                                payee=payee, idempotency_key=idempotency_key)

    def apply_cents(self, account_id: str, amount_cents: int,
                    kind: str = "expense", reason: str = "", payee: str = "",
                    idempotency_key: str = "") -> dict[str, Any]:
        """整数分入口：命令链 execute 走这里，全程不经过 float。"""
        kind = str(kind or "expense").strip()
        if kind not in KINDS:
            raise LedgerError("未知流水类型: %r" % kind)
        cents = abs(int(amount_cents))
        if kind == "reversal":
            raise LedgerError("冲正请走 reverse()，不能直接 apply(reversal)")
        account = self.get_account(account_id)
        if account is None:
            raise LedgerError("unknown account: %r" % account_id)
        signed = cents if kind in INFLOW_KINDS else -cents
        if signed == 0:
            return {"ok": False, "reason": "金额必须大于 0"}

        probe = IdempotencyProbe(amount_cents=abs(cents), reason=reason, payee=payee)
        status, payload = self.idempotency.check(idempotency_key, probe)
        if status == "replay":
            return payload
        # fresh：先查重算余额，再追加流水（余额不足不抛异常）
        with self._lock:
            balance = self.recompute_balance(account.account_id)
            if signed < 0 and balance + signed < 0:
                result = {
                    "ok": False, "reason": "余额不足",
                    "need": abs(cents), "balance_cents": balance,
                    "short": abs(cents) - balance,
                }
                return result
            txn = Transaction(
                tx_id=ids.new_id("TX"),
                account_id=account.account_id,
                kind=kind,
                amount_cents=signed,
                reason=str(reason or ""),
                payee=str(payee or ""),
                idempotency_key=str(idempotency_key or ""),
            )
            self._transactions.append(txn)
            result = {
                "ok": True, "kind": kind, "amount_cents": abs(cents),
                "amount": float(from_cents(abs(cents))),
                "balance_cents": balance + signed,
                "tx_id": txn.tx_id, "reason": txn.reason, "payee": txn.payee,
            }
        self.idempotency.remember(idempotency_key, probe, result)
        return result

    def reverse(self, tx_id: str, reason: str = "") -> Transaction:
        """冲正：追加一条反向补偿流水。旧流水永不修改。"""
        with self._lock:
            original = next((t for t in self._transactions if t.tx_id == tx_id), None)
        if original is None:
            raise LedgerError("unknown transaction: %r" % tx_id)
        if original.kind == "reversal":
            raise LedgerError("冲正流水不可再冲正")
        reversal = Transaction(
            tx_id=ids.new_id("TX"),
            account_id=original.account_id,
            kind="reversal",
            amount_cents=-original.amount_cents,
            reason=str(reason or "冲正 %s" % original.tx_id),
            payee=original.payee,
            reverses_tx_id=original.tx_id,
        )
        with self._lock:
            self._transactions.append(reversal)
        return reversal


# ---------------------------------------------------------------------------
# 命令链：quote → authorize/approve → execute → receipt（同一 idempotency_key）
# ---------------------------------------------------------------------------

QUOTE_STATUS = ("QUOTED", "AUTHORIZED", "EXECUTED", "RECEIPTED", "FAILED", "CANCELLED")


@dataclass
class Quote:
    quote_id: str
    idempotency_key: str
    amount_cents: int
    reason: str = ""
    payee: str = ""
    status: str = "QUOTED"
    created_at: float = field(default_factory=time.time)

    def as_dict(self) -> dict[str, Any]:
        return {
            "quote_id": self.quote_id, "idempotency_key": self.idempotency_key,
            "amount_cents": self.amount_cents, "reason": self.reason,
            "payee": self.payee, "status": self.status,
        }


@dataclass
class Authorization:
    auth_id: str
    quote_id: str
    approved_by: str
    note: str = ""
    created_at: float = field(default_factory=time.time)


@dataclass
class PaymentReceipt:
    receipt_id: str
    quote_id: str
    tx_id: str
    account_id: str
    amount_cents: int
    balance_cents: int
    created_at: float = field(default_factory=time.time)

    def as_dict(self) -> dict[str, Any]:
        return {
            "receipt_id": self.receipt_id, "quote_id": self.quote_id,
            "tx_id": self.tx_id, "account_id": self.account_id,
            "amount_cents": self.amount_cents,
            "balance_cents": self.balance_cents,
        }


class BankingCommandChain:
    """quote → authorize/approve → execute → receipt。

    全链共用 quote 时生成的**同一个 ``idempotency_key``**：execute 把它透传给
    ``Ledger.apply()``，因此重放 execute 不会二次扣款；authorize 需要
    ``banking:write``（或审批人 scope），领域层只做状态机，scope 校验由路由层
    ``require_scope(WRITE_SCOPE)`` / ``require_domain_scope(..., "banking")`` 完成。
    """

    def __init__(self, ledger: BankingLedger) -> None:
        self.ledger = ledger
        self._lock = threading.RLock()
        self._quotes: dict[str, Quote] = {}
        self._by_key: dict[str, str] = {}
        self._authorizations: dict[str, Authorization] = {}
        self._receipts: dict[str, PaymentReceipt] = {}

    # ---- quote ----

    def quote(self, amount, reason: str = "", payee: str = "",
              idempotency_key: str = "") -> Quote:
        cents = to_cents(amount)
        if cents is None or cents <= 0:
            raise LedgerError("报价金额必须为正")
        key = str(idempotency_key or "").strip() or ids.new_id("QU")
        with self._lock:
            existing_quote_id = self._by_key.get(key)
            if existing_quote_id:
                existing = self._quotes[existing_quote_id]
                if (existing.amount_cents, existing.reason, existing.payee) != (
                        cents, str(reason or ""), str(payee or "")):
                    raise IdempotencyConflict("同一幂等号的报价账目不一致（%s）" % key)
                return existing  # 重放：返回原报价，不新建
            quote = Quote(
                quote_id=ids.new_id("QU"), idempotency_key=key,
                amount_cents=cents, reason=str(reason or ""), payee=str(payee or ""),
            )
            self._quotes[quote.quote_id] = quote
            self._by_key[key] = quote.quote_id
        return quote

    # ---- authorize / approve ----

    def authorize(self, quote_id: str, approved_by: str, note: str = "") -> Authorization:
        quote = self._require_quote(quote_id)
        with self._lock:
            if quote.status != "QUOTED":
                raise ChainStateError("报价当前状态 %s，不能授权" % quote.status)
            auth = Authorization(
                auth_id=ids.new_id("AZ"), quote_id=quote.quote_id,
                approved_by=str(approved_by or ""), note=str(note or ""),
            )
            if not auth.approved_by:
                raise ChainStateError("授权必须记录审批人")
            quote.status = "AUTHORIZED"
            self._authorizations[quote.quote_id] = auth
        return auth

    # ---- execute（唯一动钱的一步，透传同一 idempotency_key） ----

    def execute(self, quote_id: str, account_id: str,
                kind: str = "expense") -> dict[str, Any]:
        quote = self._require_quote(quote_id)
        with self._lock:
            if quote.status not in ("AUTHORIZED", "QUOTED"):
                raise ChainStateError("报价当前状态 %s，不能执行" % quote.status)
            if quote.status == "QUOTED":
                raise ChainStateError("未授权（authorize/approve）不得执行")
        result = self.ledger.apply_cents(
            account_id, quote.amount_cents, kind=kind,
            reason=quote.reason, payee=quote.payee,
            idempotency_key=quote.idempotency_key,  # ← 全链同一把钥匙
        )
        with self._lock:
            if result.get("ok"):
                quote.status = "EXECUTED"
                receipt = PaymentReceipt(
                    receipt_id=ids.new_id("RC"), quote_id=quote.quote_id,
                    tx_id=result["tx_id"], account_id=account_id,
                    amount_cents=quote.amount_cents,
                    balance_cents=result["balance_cents"],
                )
                self._receipts[quote.quote_id] = receipt
                result["receipt"] = receipt.as_dict()
            else:
                quote.status = "FAILED"
        return result

    # ---- receipt ----

    def receipt(self, quote_id: str) -> PaymentReceipt | None:
        with self._lock:
            return self._receipts.get(str(quote_id or ""))

    def cancel(self, quote_id: str, reason: str = "") -> Quote:
        quote = self._require_quote(quote_id)
        with self._lock:
            if quote.status in ("EXECUTED", "RECEIPTED"):
                raise ChainStateError("已执行的报价不可取消")
            quote.status = "CANCELLED"
        return quote

    # ---- 查询 ----

    def get_quote(self, quote_id: str) -> Quote | None:
        with self._lock:
            return self._quotes.get(str(quote_id or ""))

    def chain_summary(self, quote_id: str) -> list[str]:
        quote = self._require_quote(quote_id)
        steps = ["quote"]
        if quote.status in ("AUTHORIZED", "EXECUTED", "RECEIPTED"):
            steps.append("authorize")
        if quote.status in ("EXECUTED", "RECEIPTED"):
            steps.append("execute")
        if self.receipt(quote.quote_id):
            steps.append("receipt")
        if quote.status == "FAILED":
            steps.append("FAILED")
        return steps

    def _require_quote(self, quote_id: str) -> Quote:
        with self._lock:
            quote = self._quotes.get(str(quote_id or ""))
        if quote is None:
            raise ChainStateError("unknown quote: %r" % quote_id)
        return quote


# ---- scope 辅助（路由层把 Principal.scopes 传进来） -------------------------

def require_banking_write(scopes: frozenset[str] | set[str]) -> None:
    if WRITE_SCOPE in scopes or "admin:*" in scopes:
        return
    raise PermissionError("insufficient_scope: 需要 %s" % WRITE_SCOPE)


def require_banking_read(scopes: frozenset[str] | set[str]) -> None:
    if READ_SCOPE in scopes or "admin:*" in scopes:
        return
    raise PermissionError("insufficient_scope: 需要 %s" % READ_SCOPE)


__all__ = [
    "DOMAIN", "LEDGER_DOMAIN", "FINANCE_DOMAIN", "WRITE_SCOPE", "READ_SCOPE",
    "ACCOUNT_VISIBILITY", "INFLOW_KINDS", "OUTFLOW_KINDS", "KINDS",
    "LedgerError", "IdempotencyConflict", "ChainStateError",
    "to_cents", "from_cents", "money_text",
    "IdempotencyProbe", "IdempotencyStore",
    "Account", "Transaction", "BankingLedger",
    "Quote", "Authorization", "PaymentReceipt", "BankingCommandChain",
    "require_banking_write", "require_banking_read",
]