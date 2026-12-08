# 架构（architecture）

本文描述 NEXORA_Amo_Nucleus 的模块划分、分层职责与跨模块契约。
所有结论均以 `src/nucleus/` 当前源码为准；标注「现状」的条目反映仓库真实状态，不做夸大。

## 1. 总体定位：五模块 + 认知数据平台

NEXORA 是五模块融合核心：

1. **Terminal** —— 智慧体终端（认知运行时：上下文引擎/人格/行为/记忆/检索/工具/Worker）；
2. **Finance** —— 资金域（banking）：账本、命令链、幂等；
3. **Relationship** —— 身份与关系域（identity.relationship）：统一 ID、关系推断治理；
4. **Medical** —— 健康域（healthcare）：医疗纯计算、治疗命令链、隐私/模式隔离；
5. **Market** —— 市场价格子域（market）：目录/报价/来源/时间，只答不扣。

**认知数据平台不是第六业务模块、是所有模块共同依赖的数据基础设施。**
本仓库（nucleus）承载领域逻辑与认知运行时的**纯计算权威实现**；
持久化（SQLite/PG）、路由层（FastAPI routes）、Worker 宿主与消息平台接线在平台侧，不在本仓库。

## 2. 三层职责：domains / terminal / fusion

```
src/nucleus/
├── domains/    领域逻辑的唯一权威实现（纯计算、无平台依赖）
├── terminal/   Terminal 认知运行时（纯标准库、可注入存储/协议）
└── fusion/     融合层：事件总线 / 统一 ID 守卫 / 授权 API 编排（见 2.3）
```

### 2.1 domains —— 领域层

- 纯计算、无 AstrBot / FastAPI / 网络 / IO 依赖（`domain module autonomy`）；
- 路由层与插件侧只通过各模块公开 API 协作，**不 import 模块内部结构**
  （如 market 的 `PriceBook`/`DEFAULT_CITY_FACTORS` 不算公开契约）；
- 线程安全：各服务内部 `threading.RLock` 保护状态；
- 子域划分（避免名称误映射）：
  - `banking` —— Banking/Finance 领域；
  - `relationship` —— Identity&Relationship 领域；
  - `healthcare` —— Healthcare 领域；
  - `market` —— Market 子域；
  - `company` —— Company（企业）子域。⚠️ **market ≠ company**：
    两个独立子域、独立 `DOMAIN` 常量、独立 scope；公司不报价，市场不开人；
  - `ids` —— 统一 ID 底座（公共依赖，不是业务子域）。

### 2.2 terminal —— 认知运行时层

- 13 个模块，覆盖上下文引擎、动态 token 预算、人格/行为模型分离、
  记忆分层与生命周期、检索引擎、摘要版本、工具注册、模型路由、Worker 任务；
- 设计原则：**模型不是人格本身**——人格状态/经历/行为历史由外部
  psyche/state 系统维护，terminal 模块只存路由观测数据，从不持有状态真源；
- 存储/网络一律协议注入（`MessageSource`/`RetrievalStore`/`SummaryStore`/
  `EventSink`/`worker.submit` 等），模块内不联网、不落盘，可独立单测。

### 2.3 fusion —— 融合层

融合层的三项契约——领域事件、统一 ID、授权 API——对应三个模块
（`fusion/README.md` 为契约文字说明）：

- `fusion/events.py` —— 跨模块事件信封 + 纯内存事件总线：
  领域层已铸造各自事件原语（relationship 的 `RelationshipChanged`；
  banking/healthcare 命令链只有状态机、不发事件），fusion 不重复造原语，
  只做统一信封 `FusionEvent`（chain_id 关联键 + source_domain 来源域）与
  `FusionEventBus` 订阅/分发（按 event_id 去重幂等、处理器异常隔离不炸路由）；
- `fusion/identity.py` —— 统一 ID 守卫：`assert_person_reference` /
  `assert_entity_reference` 委托 `ids.reference_*` 做跨模块入口断言，
  `ReferenceGuard` 登记合法引用，payload 出现未登记 ID 即判疑似自造
  （fusion 只校验/登记，**不铸造**）；
- `fusion/authz.py` —— 授权 API 编排：`check_scope` / `require_scope` 纯函数
  （精确匹配 + `admin:*` 通配，不另立 scope 词汇表）、`ACTION_SCOPES` 动作映射、
  `validate_contract` 契约漂移检查、`QuoteApiGuard` 包装 market 只读 Quote API
  （每次调用先过 `market:read`）。

与 domains 同纪律：纯计算、无 IO、无网络、无 FastAPI 依赖。
注意：`fusion/__init__.py` 当前不重导出子模块，使用方需直接导入
（`from nucleus.fusion import events`）。

路由层（平台侧）负责把上述契约接线成跨域协作（例如把 banking 命令链
注入 healthcare 的 `TreatmentChain` 回调；把 fusion 事件总线接到审计/回放）。

## 3. 域常量与注册表

`domains/__init__.py` 提供 `DOMAIN_REGISTRY`（域名 → 模块），跨域路由/授权按这里取 scope 前缀：

| 模块 | `DOMAIN` 常量 | 说明 |
| --- | --- | --- |
| `banking` | `banking` | 另有 `banking.ledger` / `banking.finance` 两个子域常量 |
| `relationship` | `identity.relationship` | 统一 person_id 的唯一铸造域 |
| `healthcare` | `healthcare` | 健康数据一律 PRIVATE |
| `market` | `market` | 只读报价，无扣款 API |
| `company` | `company` | 企业组织子域，与 market 零共享 |

## 4. 统一 ID 契约（ids.py）

规则（摘自 `domains/ids.py` 模块 docstring）：

1. **跨模块唯一**：person_id / entity_id 全平台唯一，由 `IdRegistry`
   （或平台身份注册处）铸造；前缀标明类别，杜绝「医疗又发一个 P-xxx」。
2. **只引用不铸造**：其他模块（Finance/Medical/Market/Company）拿到 ID 后一律走
   `reference_person_id` / `reference_entity_id` 做格式校验与引用，
   **不得**自己拼一个 `"P-" + ...` 塞进数据里——那会绕过唯一性登记。
3. **兼容存量**：legacy 导入允许显式传入既有 ID，但必须过 `validate_id`
   格式校验，并登记进 registry 防碰撞（`register_existing`）。

前缀约定（与 RelationshipStore / finance_routes 现网格式一致）：

| 前缀 | 类别 | 前缀 | 类别 |
| --- | --- | --- | --- |
| `P-` | 人（person） | `A-` | 银行账户（account） |
| `E-` | 组织/实体（entity） | `TX-` | 账本流水（transaction） |
| `R-` | 关系边（relationship edge） | `QU-` | 报价（quote） |
| `I-` | 互动（interaction） | `AZ-` | 授权（authorization） |
| `EV-` | 社交事件（social event） | `RC-` | 回执（receipt） |
| `TR-` | 治疗（treatment） | `MQ-` | 医疗报价（medical quote） |

ID 形态：`前缀-uuid4hex16`（如 `P-3f2a...`），进程内模块级 `_minted`
集合做铸造防碰撞；持久层（DB 主键）是最终裁判。

## 5. Scope 契约（SCOPE_CONTRACT）

`domains/__init__.py` 的 `SCOPE_CONTRACT` 定义跨域协作 scope，
与平台 `amo_data.permissions` / `auth` 的命名
（`data:write:*` / `data:read:*` / `domain:` 前缀约定）保持一致：

| scope | 含义 |
| --- | --- |
| `banking:write` | Banking 域写（Ledger.apply / 命令链 execute） |
| `banking:read` | Banking 域读（余额/流水重算） |
| `data:write:relationship` | Relationship 域写（people/edges/interactions） |
| `data:read:relationship` | Relationship 域读 |
| `health:read` | 健康数据读取（health_records 等一律 PRIVATE） |
| `health:write` | 健康数据写入 |
| `market:read` | Market 目录/报价只读（Quote API） |
| `company:read` | Company 域读 |
| `company:write` | Company 域写（人员/招聘/部门，带 reality_mode/verification） |

守卫形态：各模块给出 `require_*` **纯函数**（如
`banking.require_banking_write(scopes)`、`healthcare.require_health_read(scopes)`），
路由层把 Principal 的 scopes 传进来即可；scope 不足抛 `PermissionError`
（`insufficient_scope: 需要 <scope>`）。领域层不感知 FastAPI。
`admin:*` 为通配超级 scope。

## 6. 领域事件链

### 6.1 RelationshipChanged（关系域）

每次关系变更（创建/更新/确认）追加一条 `RelationshipChanged` 领域事件，
payload 带 before/after 快照，供事件桥（event_bridge）与审计消费：

- 发射点：`RelationshipDomain.set_relationship()`（created/updated）、
  `confirm_relationship()`（confirmed）；
- 消费方式：`domain_events(event_type=...)` 只读拉取；
- 相关治理：推断关系验证级固定 `INFERRED`，**永不自动 CONFIRMED**，
  只有显式 `confirm_relationship()` 才能升级验证级。

### 6.2 banking 命令链（quote → authorize → execute → receipt）

全链共用同一个 `idempotency_key`（quote 时生成或外部传入）：

```
quote(QUOTED) → authorize(AUTHORIZED) → execute(EXECUTED + PaymentReceipt) → receipt
                     │                        │
                     │                        └─ 失败 → FAILED（余额不足等）
                     └─ cancel → CANCELLED（已执行不可取消）
```

- `Ledger.apply()` 是唯一资金变更入口：余额永远可由 append-only 流水
  `recompute_balance()` 重算；冲正只追加 `REVERSAL` 补偿流水；
- 金额一律整数分（`to_cents`/`from_cents`，中间计算 Decimal，禁 float 累加）；
- 重放语义：同 key 同账返回首次结果（`repeated=True`），
  同 key 不同账抛 `IdempotencyConflict`；失败单不锁死（补钱后同号可重试）。

### 6.3 医疗治疗链（跨域协作的回调注入范式）

`healthcare.TreatmentChain` 的治疗链事件序列（`TREATMENT_CHAIN_STEPS`，顺序即契约）：

```
MedicalQuoteCreated → FinanceAuthorizationRequested → PaymentReceipt → TreatmentExecuted
```

- **失败不假装成功**：任一步不 ok 链即 FAILED 并记录原因，
  没有真实回执绝不出 `TreatmentExecuted`；
- **跨域协作只走注入回调**（授权 API collaboration）：
  `finance_authorize(request)` / `finance_settle(request)` 由路由层接到
  banking 命令链上；healthcare **不 import** banking/market 内部实现；
- **模拟/真实模式隔离**：`SIMULATED_MEDICAL` 不动真钱、回执打 simulated 标记；
  `REAL_MEDICAL` 必须有真实 Finance 回执才允许执行；真实模式收到模拟回执直接拒绝。
  两种模式的数据不得互串。

### 6.4 Market 的边界

Market 子域**不存在任何扣款 API**——扣款是 Banking 域的事，Market 连方法都不提供。
跨域价格一律走只读 `QuoteAPI`（`build_quote_api` 构造，只有 catalog/quote/sources
三个只读方法）。网络请求进 Worker（`MarketService.refresh(fetcher)` 提交给
`worker.submit`），Runtime 侧 `tick()` 只做纯计算。

## 7. 依赖方向

```
domains/ids  ←  domains/{banking,relationship,healthcare,market,company}   （ID 底座）
domains/banking.to_cents  ←  domains/{healthcare,market}                    （金额底座）
fusion/{events,identity,authz}  ←  domains/*                                 （契约编排，单向依赖 domains）
terminal/*  ←→  外部存储/网络：仅协议注入，无平台依赖
```

- domains 内部只允许 `ids` 与 `banking.to_cents` 这类**底座级**依赖；
  业务域之间不互相 import（跨域协作走回调/门面/scope 契约）；
- fusion 单向依赖 domains（复用事件类型字符串/SCOPE_CONTRACT/ids/QuoteAPI），
  domains 不反向依赖 fusion；
- 全仓库无第三方运行时依赖（Python 3.10+ 纯标准库），pytest 仅 dev extra。