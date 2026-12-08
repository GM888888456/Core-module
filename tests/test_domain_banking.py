# -*- coding: utf-8 -*-
"""banking 领域测试：Ledger.apply 唯一入口 / 整数分 / append-only / 命令链幂等 / scope。

断言全部基于 src/nucleus/domains/banking.py 的真实公开 API。
"""
import math
from decimal import Decimal

import pytest

from nucleus.domains import DOMAIN_REGISTRY, SCOPE_CONTRACT, banking


# ---------------------------------------------------------------------------
# 金额底座：整数分 + Decimal（禁 float 噪声）
# ---------------------------------------------------------------------------

class TestToCents:
    def test_int_yuan_to_cents(self):
        assert banking.to_cents(12) == 1200

    def test_half_up_rounding(self):
        # docstring 承诺：2.675 → 268（ROUND_HALF_UP，经 Decimal(str(float))）
        assert banking.to_cents(2.675) == 268
        assert banking.to_cents(Decimal("1.005")) == 101

    def test_float_noise_does_not_enter_ledger(self):
        # 0.1+0.2 的浮点噪声在分位被抹平，绝不进账本
        assert banking.to_cents(0.1 + 0.2) == 30
        assert banking.to_cents(0.1) == 10
        assert banking.to_cents(0.2) == 20

    def test_string_amounts_with_symbols(self):
        assert banking.to_cents("12.30") == 1230
        assert banking.to_cents("¥1,234.5") == 123450
        assert banking.to_cents(" 12，3 ") == 12300  # 全角逗号也认

    def test_rejects_bad_input(self):
        assert banking.to_cents(True) is None      # bool 不是金额
        assert banking.to_cents(float("nan")) is None
        assert banking.to_cents(float("inf")) is None
        assert banking.to_cents(None) is None
        assert banking.to_cents("abc") is None
        assert banking.to_cents("") is None
        assert banking.to_cents([]) is None

    def test_rejects_overflow(self):
        assert banking.to_cents(10 ** 15) is None   # 超过 MAX_ABS_CENTS（元口径）

    def test_negative_amount(self):
        assert banking.to_cents(-3.5) == -350


class TestMoneyText:
    def test_from_cents(self):
        assert banking.from_cents(12345) == Decimal("123.45")
        assert banking.from_cents(-500) == Decimal("-5.00")

    def test_money_text_strips_trailing_zeros(self):
        assert banking.money_text(12345) == "123.45"
        assert banking.money_text(100) == "1"
        assert banking.money_text(0) == "0"


# ---------------------------------------------------------------------------
# 幂等层：fresh / replay / conflict；失败单不锁死
# ---------------------------------------------------------------------------

class TestIdempotencyStore:
    def _probe(self, amount=100, reason="", payee=""):
        return banking.IdempotencyProbe(amount_cents=amount, reason=reason, payee=payee)

    def test_fresh_then_replay(self):
        store = banking.IdempotencyStore()
        probe = self._probe()
        assert store.check("K1", probe) == ("fresh", None)
        store.remember("K1", probe, {"ok": True, "tx_id": "TX-1"})
        status, payload = store.check("K1", probe)
        assert status == "replay"
        assert payload["tx_id"] == "TX-1" and payload["repeated"] is True

    def test_same_key_different_fingerprint_conflicts(self):
        store = banking.IdempotencyStore()
        probe = self._probe(amount=100, reason="工资")
        store.remember("K1", probe, {"ok": True})
        with pytest.raises(banking.IdempotencyConflict):
            store.check("K1", self._probe(amount=999, reason="工资"))
        with pytest.raises(banking.IdempotencyConflict):
            store.check("K1", self._probe(amount=100, reason="奖金"))

    def test_failed_result_not_remembered(self):
        store = banking.IdempotencyStore()
        probe = self._probe()
        assert store.remember("K1", probe, {"ok": False, "reason": "余额不足"}) is False
        assert store.check("K1", probe)[0] == "fresh"   # 失败单可重试

    def test_empty_key_is_always_fresh(self):
        store = banking.IdempotencyStore()
        store.remember("", self._probe(), {"ok": True})
        assert store.check("", self._probe()) == ("fresh", None)
        assert store.check("   ", self._probe())[0] == "fresh"

    def test_lookup_returns_copy(self):
        store = banking.IdempotencyStore()
        probe = self._probe()
        store.remember("K1", probe, {"ok": True, "n": 1})
        got = store.lookup("K1")
        assert got["result"]["n"] == 1
        assert store.lookup("missing") is None

    def test_cap_evicts_oldest(self):
        store = banking.IdempotencyStore()
        probe = self._probe()
        for i in range(banking.IdempotencyStore.MAX_ITEMS + 1):
            assert store.remember("K%d" % i, probe, {"ok": True}) is True
        assert store.lookup("K0") is None                 # 最老的被挤掉
        assert store.lookup("K%d" % banking.IdempotencyStore.MAX_ITEMS) is not None


# ---------------------------------------------------------------------------
# Ledger：账户 / apply 唯一入口 / 余额=流水之和 / append-only + REVERSAL
# ---------------------------------------------------------------------------

@pytest.fixture
def ledger():
    return banking.BankingLedger()


@pytest.fixture
def funded(ledger):
    acc = ledger.open_account("主卡")
    ledger.apply_cents(acc.account_id, 100_000, kind="income", reason="期初充值")
    return acc


class TestAccounts:
    def test_open_account_defaults_private(self, ledger):
        acc = ledger.open_account("  主卡  ")
        assert acc.name == "主卡"
        assert acc.visibility == banking.ACCOUNT_VISIBILITY == "PRIVATE"
        assert acc.account_id.startswith("A-")

    def test_open_account_rejects_empty_and_bad_visibility(self, ledger):
        with pytest.raises(banking.LedgerError):
            ledger.open_account("   ")
        with pytest.raises(banking.LedgerError):
            ledger.open_account("群卡", visibility="EVERYONE")

    def test_visibility_case_insensitive_and_allowed_set(self, ledger):
        acc = ledger.open_account("群卡", visibility="group")
        assert acc.visibility == "GROUP"
        assert acc.visibility in banking.ALLOWED_VISIBILITIES

    def test_assert_private_blocks_non_private(self, ledger):
        acc = ledger.open_account("群卡", visibility="GROUP")
        with pytest.raises(banking.LedgerError):
            ledger.assert_private(acc.account_id)
        priv = ledger.open_account("私卡")
        assert ledger.assert_private(priv.account_id) is priv
        with pytest.raises(banking.LedgerError):
            ledger.assert_private("A-nonexistent")


class TestApplySingleEntry:
    def test_inflow_positive_outflow_negative(self, ledger, funded):
        inflow = ledger.apply(funded.account_id, "60.00", kind="income", reason="报销")
        outflow = ledger.apply(funded.account_id, "12.34", kind="expense", reason="午饭")
        assert inflow["ok"] and inflow["amount_cents"] == 6000
        assert outflow["ok"] and outflow["amount_cents"] == 1234
        # 余额永远等于流水重算之和（唯一真源）
        assert ledger.balance(funded.account_id) == 100_000 + 6000 - 1234
        assert ledger.recompute_balance(funded.account_id) == ledger.balance(funded.account_id)

    def test_all_inflow_outflow_kinds_signed(self, ledger, funded):
        for kind in banking.INFLOW_KINDS:
            r = ledger.apply_cents(funded.account_id, 100, kind=kind)
            assert r["ok"] and r["balance_cents"] > 0
        before = ledger.balance(funded.account_id)
        for kind in banking.OUTFLOW_KINDS:
            r = ledger.apply_cents(funded.account_id, 10, kind=kind)
            assert r["ok"]
        assert ledger.balance(funded.account_id) == before - 10 * len(banking.OUTFLOW_KINDS)

    def test_zero_and_invalid_amount_rejected(self, ledger, funded):
        assert ledger.apply(funded.account_id, 0)["ok"] is False
        assert ledger.apply(funded.account_id, "abc") == {"ok": False, "reason": "金额不对"}
        with pytest.raises(banking.LedgerError):
            ledger.apply_cents(funded.account_id, 100, kind="not_a_kind")
        with pytest.raises(banking.LedgerError):
            ledger.apply_cents(funded.account_id, 100, kind="reversal")  # 冲正只能走 reverse()
        with pytest.raises(banking.LedgerError):
            ledger.apply_cents("A-unknown", 100)

    def test_insufficient_balance_returns_short_without_raise(self, ledger):
        acc = ledger.open_account("穷卡")
        r = ledger.apply_cents(acc.account_id, 5_000, kind="expense")
        assert r["ok"] is False
        assert r["reason"] == "余额不足"
        assert r["need"] == 5_000 and r["short"] == 5_000 and r["balance_cents"] == 0
        assert ledger.balance(acc.account_id) == 0  # 失败不记账

    def test_balance_of_unknown_account_raises(self, ledger):
        with pytest.raises(banking.LedgerError):
            ledger.balance("A-ghost")

    def test_snapshot_shape(self, ledger, funded):
        snap = ledger.snapshot(funded.account_id)
        assert snap["account_id"] == funded.account_id
        assert snap["balance_cents"] == 100_000
        assert snap["balance"] == pytest.approx(1000.0)
        assert snap["transaction_count"] == 1
        assert snap["visibility"] == "PRIVATE"


class TestAppendOnlyAndReversal:
    def test_transactions_are_append_only_frozen(self, ledger, funded):
        txn = ledger.apply(funded.account_id, "5.00", kind="expense")["tx_id"]
        txns = ledger.transactions
        assert isinstance(txns, tuple)
        target = next(t for t in txns if t.tx_id == txn)
        assert target.amount_cents == -500          # 出账为负
        assert target.idempotency_key == ""
        with pytest.raises(AttributeError):         # frozen dataclass：旧流水不可改
            target.amount_cents = 0

    def test_reverse_appends_compensation_keeps_original(self, ledger, funded):
        original = ledger.apply(funded.account_id, "88.00", kind="expense",
                                reason="误操作", payee="商家")
        before_txns = list(ledger.transactions)
        rev = ledger.reverse(original["tx_id"], reason="手滑")
        assert rev.kind == "reversal"
        assert rev.amount_cents == +8800            # 反向补偿
        assert rev.reverses_tx_id == original["tx_id"]
        assert rev.payee == "商家"
        after = ledger.transactions
        assert len(after) == len(before_txns) + 1   # 只追加，不修改
        old = next(t for t in after if t.tx_id == original["tx_id"])
        assert old.amount_cents == -8800            # 旧流水原封不动
        assert ledger.balance(funded.account_id) == 100_000  # 冲正后回到期初

    def test_reversal_rules(self, ledger, funded):
        tx_id = ledger.apply(funded.account_id, "1.00", kind="income")["tx_id"]
        rev = ledger.reverse(tx_id)
        with pytest.raises(banking.LedgerError):    # 冲正流水不可再冲正
            ledger.reverse(rev.tx_id)
        with pytest.raises(banking.LedgerError):    # 未知流水
            ledger.reverse("TX-ghost")


class TestApplyIdempotency:
    def test_replay_does_not_double_charge(self, ledger, funded):
        r1 = ledger.apply_cents(funded.account_id, 500, kind="expense",
                                reason="续费", idempotency_key="idem-1")
        assert r1["ok"] is True
        r2 = ledger.apply_cents(funded.account_id, 500, kind="expense",
                                reason="续费", idempotency_key="idem-1")
        assert r2["ok"] is True and r2["repeated"] is True
        assert r2["tx_id"] == r1["tx_id"]           # 重放返回首次结果
        assert ledger.balance(funded.account_id) == 100_000 - 500  # 只扣一次
        assert sum(1 for t in ledger.transactions if t.idempotency_key == "idem-1") == 1

    def test_same_key_different_amount_conflicts(self, ledger, funded):
        ledger.apply_cents(funded.account_id, 500, kind="expense",
                           reason="续费", idempotency_key="idem-2")
        with pytest.raises(banking.IdempotencyConflict):
            ledger.apply_cents(funded.account_id, 600, kind="expense",
                               reason="续费", idempotency_key="idem-2")

    def test_failed_apply_not_locked_retry_after_funding(self, ledger):
        poor = ledger.open_account("穷卡")
        r1 = ledger.apply_cents(poor.account_id, 5_000, kind="expense",
                                idempotency_key="retry-1")
        assert r1["ok"] is False
        ledger.apply_cents(poor.account_id, 6_000, kind="income", reason="充值")
        r2 = ledger.apply_cents(poor.account_id, 5_000, kind="expense",
                                idempotency_key="retry-1")
        assert r2["ok"] is True                     # 补钱后同号可重试

    def test_cross_account_same_key_same_fingerprint_replays(self, ledger, funded):
        """现状行为（与 docstring「同 key 不同账拒绝」有出入，见交付报告）：
        指纹不含 account_id，同 key 同金额跨账户重放返回首账户结果，
        第二账户不会被扣款（钱不会错扣，但也不报 conflict）。"""
        other = ledger.open_account("第二张卡")
        ledger.apply_cents(funded.account_id, 700, kind="expense",
                           reason="同一笔", idempotency_key="cross-1")
        r = ledger.apply_cents(other.account_id, 700, kind="expense",
                               reason="同一笔", idempotency_key="cross-1")
        assert r["repeated"] is True
        assert r["tx_id"].startswith("TX-")
        assert ledger.balance(other.account_id) == 0  # 第二账户未被扣款
        # 金额不同才会触发 conflict
        with pytest.raises(banking.IdempotencyConflict):
            ledger.apply_cents(other.account_id, 800, kind="expense",
                               reason="同一笔", idempotency_key="cross-1")


# ---------------------------------------------------------------------------
# 命令链：quote → authorize → execute → receipt（全链同一 idempotency_key）
# ---------------------------------------------------------------------------

@pytest.fixture
def chain(ledger, funded):
    return banking.BankingCommandChain(ledger)


class TestCommandChain:
    def test_quote_validation_and_replay(self, chain):
        q1 = chain.quote("88.80", reason="购物", payee="商家", idempotency_key="qk-1")
        assert q1.amount_cents == 8880 and q1.status == "QUOTED"
        assert q1.idempotency_key == "qk-1"
        q2 = chain.quote("88.80", reason="购物", payee="商家", idempotency_key="qk-1")
        assert q2.quote_id == q1.quote_id           # 重放返回原报价，不新建
        with pytest.raises(banking.IdempotencyConflict):
            chain.quote("99.90", reason="购物", payee="商家", idempotency_key="qk-1")
        for bad in (0, -5, "abc", None):
            with pytest.raises(banking.LedgerError):
                chain.quote(bad)

    def test_quote_generates_key_when_absent(self, chain):
        q = chain.quote("10.00")
        assert q.idempotency_key.startswith("QU-")

    def test_full_chain_debits_once_and_receipt(self, chain, ledger, funded):
        q = chain.quote("88.80", reason="购物", payee="商家", idempotency_key="chain-1")
        auth = chain.authorize(q.quote_id, "admin", note="批准")
        assert auth.quote_id == q.quote_id and q.status == "AUTHORIZED"
        result = chain.execute(q.quote_id, funded.account_id)
        assert result["ok"] is True
        assert result["balance_cents"] == 100_000 - 8880
        assert q.status == "EXECUTED"
        receipt = chain.receipt(q.quote_id)
        assert receipt is not None
        assert receipt.tx_id == result["tx_id"]
        assert receipt.account_id == funded.account_id
        assert receipt.amount_cents == 8880
        assert result["receipt"]["receipt_id"] == receipt.receipt_id
        # execute 透传 quote 的幂等键给 Ledger.apply
        tx = next(t for t in ledger.transactions if t.tx_id == receipt.tx_id)
        assert tx.idempotency_key == "chain-1"
        assert ledger.balance(funded.account_id) == 100_000 - 8880
        assert chain.chain_summary(q.quote_id) == ["quote", "authorize", "execute", "receipt"]

    def test_execute_without_authorize_rejected(self, chain, funded):
        q = chain.quote("10.00")
        with pytest.raises(banking.ChainStateError):
            chain.execute(q.quote_id, funded.account_id)

    def test_authorize_requires_approver_and_single_shot(self, chain):
        q = chain.quote("10.00")
        with pytest.raises(banking.ChainStateError):
            chain.authorize(q.quote_id, "")          # 必须记录审批人
        chain.authorize(q.quote_id, "admin")
        with pytest.raises(banking.ChainStateError):  # 重复 authorize
            chain.authorize(q.quote_id, "admin2")
        with pytest.raises(banking.ChainStateError):  # 未知报价
            chain.authorize("QU-ghost", "admin")

    def test_double_execute_rejected(self, chain, funded):
        q = chain.quote("20.00")
        chain.authorize(q.quote_id, "admin")
        chain.execute(q.quote_id, funded.account_id)
        with pytest.raises(banking.ChainStateError):
            chain.execute(q.quote_id, funded.account_id)
        assert ledger_balance(chain.ledger, funded.account_id) == 100_000 - 2000

    def test_execute_insufficient_balance_marks_failed(self, chain, ledger):
        empty = ledger.open_account("空卡")
        q = chain.quote("500.00")
        chain.authorize(q.quote_id, "admin")
        result = chain.execute(q.quote_id, empty.account_id)
        assert result["ok"] is False and q.status == "FAILED"
        assert chain.receipt(q.quote_id) is None      # 失败不出回执
        assert "FAILED" in chain.chain_summary(q.quote_id)

    def test_cancel_rules(self, chain, funded):
        q = chain.quote("10.00")
        chain.cancel(q.quote_id, reason="不买了")
        assert q.status == "CANCELLED"
        with pytest.raises(banking.ChainStateError):  # 取消后不可执行
            chain.execute(q.quote_id, funded.account_id)
        q2 = chain.quote("10.00")
        chain.authorize(q2.quote_id, "admin")
        chain.execute(q2.quote_id, funded.account_id)
        with pytest.raises(banking.ChainStateError):  # 已执行不可取消
            chain.cancel(q2.quote_id)

    def test_unknown_quote_raises(self, chain):
        assert chain.get_quote("QU-ghost") is None   # 查询返回 None
        with pytest.raises(banking.ChainStateError):  # 操作未知报价拒绝
            chain.chain_summary("QU-ghost")
        with pytest.raises(banking.ChainStateError):
            chain.execute("QU-ghost", "A-x")


def ledger_balance(ledger, account_id):
    return ledger.balance(account_id)


# ---------------------------------------------------------------------------
# scope 常量与注册表契约
# ---------------------------------------------------------------------------

class TestScopeContract:
    def test_domain_and_scope_constants(self):
        assert banking.DOMAIN == "banking"
        assert banking.WRITE_SCOPE == "banking:write"
        assert banking.READ_SCOPE == "banking:read"
        assert banking.LEDGER_DOMAIN == "banking.ledger"
        assert banking.FINANCE_DOMAIN == "banking.finance"
        assert banking.ACCOUNT_VISIBILITY == "PRIVATE"

    def test_kind_vocabulary_disjoint(self):
        assert not (banking.INFLOW_KINDS & banking.OUTFLOW_KINDS)
        assert "reversal" in banking.KINDS
        assert banking.INFLOW_KINDS | banking.OUTFLOW_KINDS | {"reversal"} == banking.KINDS

    def test_require_banking_write_read(self):
        banking.require_banking_write({"banking:write"})
        banking.require_banking_read({"banking:read"})
        banking.require_banking_write({"admin:*"})
        banking.require_banking_read(frozenset({"admin:*"}))
        with pytest.raises(PermissionError):
            banking.require_banking_write(set())
        with pytest.raises(PermissionError):
            banking.require_banking_read({"banking:write"})

    def test_domain_registry_and_scope_contract(self):
        assert set(DOMAIN_REGISTRY) == {
            "banking", "identity.relationship", "healthcare", "market", "company",
        }
        assert DOMAIN_REGISTRY["banking"] is banking
        for scope in (banking.WRITE_SCOPE, banking.READ_SCOPE):
            assert scope in SCOPE_CONTRACT