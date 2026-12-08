# 使用指南（usage）

## 环境要求

- Python **3.10+**（`from __future__ import annotations` + `X | Y` 类型语法）；
- 运行时**零第三方依赖**（domains/terminal 全部纯标准库）；
- 测试用 pytest（开发依赖：`pip install -e ".[dev]"`，本地验证环境为 pytest 6.2.5）。

## 安装与导入

本仓库是 src layout 的源码框架（包名 `nexora-amo-nucleus`，导入名 `nucleus`）。
两种方式任选：

### 方式一：PYTHONPATH 直接跑（无需安装）

```bash
cd NEXORA_Amo_Nucleus
PYTHONPATH=src python3 -c "from nucleus import domains; print(sorted(domains.DOMAIN_REGISTRY))"
# ['banking', 'company', 'healthcare', 'identity.relationship', 'market']
```

### 方式二：可编辑安装

```bash
pip install -e .            # 仅核心（无第三方依赖）
pip install -e ".[dev]"     # 含 pytest 开发依赖
python3 -c "from nucleus import domains, terminal; print('ok')"
```

导入示例：

```python
from nucleus import domains                      # 领域包入口
from nucleus.domains import banking, ids         # 各业务子域
from nucleus.domains import healthcare, market, company, relationship
# from nucleus import terminal                   # Terminal 认知运行时（13 模块）
```

## 运行测试

测试位于 `tests/`（平台侧逐步补齐中）。src layout 的导入路径用环境变量提供
（pytest 6.x 没有内置 `pythonpath` ini 选项，`pyproject.toml` 中已注明）：

```bash
PYTHONPATH=src python3 -m pytest tests/ -q
```

注意：`tests/` 为空时 pytest 返回 exit code **5**（no tests collected），
这是正常状态，不是失败。CI（`.github/workflows/ci.yml`）已按
「先 collect 计数、有用例才跑」处理。

## 最小示例：banking 命令链

`quote → authorize → execute → receipt` 走一遍，并验证两条幂等保证
（重放不二次扣款、同 key 不同账拒绝）。以下代码在仓库根目录
`PYTHONPATH=src python3 <文件>` 直接可跑（已在 Python 3.10.12 实测）：

```python
# -*- coding: utf-8 -*-
from nucleus.domains import banking

# 1) 账本 + 私有账户（默认 PRIVATE），先入账一笔初始资金
ledger = banking.BankingLedger()
account = ledger.open_account("我的钱包")
funded = ledger.apply(account.account_id, "1000", kind="income", reason="初始入账")
assert funded["ok"], funded

# 2) 命令链：quote → authorize → execute → receipt
#    全链共用同一个 idempotency_key（不传则 quote 自动生成）
chain = banking.BankingCommandChain(ledger)
quote = chain.quote("68.5", reason="买键盘", payee="某电子商城",
                    idempotency_key="demo-order-001")
chain.authorize(quote.quote_id, approved_by="admin", note="批准")
result = chain.execute(quote.quote_id, account.account_id)
assert result["ok"], result
receipt = chain.receipt(quote.quote_id)

# 3) 幂等重放：同 idempotency_key、同账 → 返回首次结果（repeated=True），不二次扣款
replay = ledger.apply_cents(
    account.account_id, quote.amount_cents, kind="expense",
    reason=quote.reason, payee=quote.payee,
    idempotency_key=quote.idempotency_key,
)
assert replay.get("repeated") is True, replay

# 4) 同 key 不同账 → 拒绝（IdempotencyConflict），绝不静默复用
try:
    ledger.apply_cents(account.account_id, 999999, kind="expense",
                       reason=quote.reason, payee=quote.payee,
                       idempotency_key="demo-order-001")
except banking.IdempotencyConflict as exc:
    print("conflict 拒绝:", exc)

print("quote:  ", quote.as_dict())
print("receipt:", receipt.as_dict())
print("余额(分):", ledger.balance(account.account_id))
print("链状态: ", chain.chain_summary(quote.quote_id))
```

实际运行输出（ID 为 uuid 派生，每次运行不同）：

```text
conflict 拒绝: 同一幂等号的账目不一致（demo-order-001）
quote:   {'quote_id': 'QU-69a424d45d8b493b', 'idempotency_key': 'demo-order-001', 'amount_cents': 6850, 'reason': '买键盘', 'payee': '某电子商城', 'status': 'EXECUTED'}
receipt: {'receipt_id': 'RC-a6d17eb19b1f4e2e', 'quote_id': 'QU-69a424d45d8b493b', 'tx_id': 'TX-06a7f1b227a24b36', 'account_id': 'A-7562cea68b13497d', 'amount_cents': 6850, 'balance_cents': 93150}
余额(分): 93150
链状态:  ['quote', 'authorize', 'execute', 'receipt']
```

要点对照：

- 1000 元入账（+100000 分）→ 支出 68.5 元（-6850 分）→ 余额 93150 分（931.5 元），
  余额永远可由 append-only 流水重算（`recompute_balance`）；
- 第 3 步重放返回首次结果且 `repeated=True`——**没有二次扣款**；
- 第 4 步同 key 换金额被 `IdempotencyConflict` 拒绝；
- 状态机：未 `authorize` 直接 `execute` 抛 `ChainStateError`；
  已执行的报价不可 `cancel`。

## 更多示例

- 关系域：`RelationshipDomain.upsert_person` → `infer_relationship`
  （验证级固定 INFERRED）→ `confirm_relationship` 才能升级确认；
- 医疗域：`TreatmentChain(finance_authorize=..., finance_settle=...)`
  回调注入跑治疗链（模拟模式 `MODE_SIMULATED` 不动真钱）；
- 市场域：`build_quote_api(MarketService(...))` 只读 catalog/quote/sources，
  刷新走 `refresh(fetcher)` 提交 Worker。

各模块完整 API 见 [modules.md](modules.md)，契约与事件链见
[architecture.md](architecture.md)。