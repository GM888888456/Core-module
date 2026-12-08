# 模块清单（modules）

逐模块清单：每个模块一句话职责 + 关键公开 API。
内容提取自各模块 docstring 与 `__all__`，与源码保持一致。

## 一、domains —— 六模块

### 1. `domains/banking.py` —— Banking/Finance 领域

账本命令链的唯一权威实现：`Ledger.apply()` 唯一资金变更入口、整数分金额、
append-only 流水、quote→authorize→execute→receipt 命令链全链同一幂等号。

关键公开 API：

- 常量：`DOMAIN` / `LEDGER_DOMAIN` / `FINANCE_DOMAIN`、`WRITE_SCOPE` / `READ_SCOPE`、
  `INFLOW_KINDS` / `OUTFLOW_KINDS` / `KINDS`、`ACCOUNT_VISIBILITY`
- 金额底座：`to_cents` / `from_cents` / `money_text`
- 幂等：`IdempotencyProbe`、`IdempotencyStore`（check/remember/lookup）
- 账本：`Account`、`Transaction`、`BankingLedger`
  （`open_account` / `get_account` / `apply` / `apply_cents` / `reverse` /
  `recompute_balance` / `balance` / `snapshot` / `assert_private`）
- 命令链：`Quote`、`Authorization`、`PaymentReceipt`、`BankingCommandChain`
  （`quote` / `authorize` / `execute` / `receipt` / `cancel` / `chain_summary`）
- scope 守卫：`require_banking_write` / `require_banking_read`
- 异常：`LedgerError`、`IdempotencyConflict`、`ChainStateError`

### 2. `domains/relationship.py` —— Identity&Relationship 领域

统一 ID + 关系推断治理：people/relationships/interactions/events 四类记录、
`source_event_id` 唯一幂等、推断永不自动 CONFIRMED、trust/familiarity/intimacy
三独立维度、每次变更发 `RelationshipChanged` 领域事件。

关键公开 API：

- 常量：`DOMAIN`、`READ_SCOPE` / `WRITE_SCOPE`、验证级词汇表
  （`CONFIRMED_BY_USER` / `CONFIRMED_BY_ADMIN` / `OBSERVED` / `PROPOSED` /
  `UNCONFIRMED` / `INFERRED` / `DISPUTED`）、`EVENT_RELATIONSHIP_CHANGED`
- 记录：`Person`、`Relationship`（`is_confirmed` / `is_inferred` / `valid_at`）、
  `Interaction`、`SocialEvent`、`DomainEvent`
- 领域服务：`RelationshipDomain`
  （`upsert_person` / `get_person` / `find_people` / `set_relationship` /
  `infer_relationship` / `confirm_relationship` / `list_relationships` /
  `record_interaction` / `list_interactions` / `record_social_event` /
  `list_social_events` / `domain_events` / `snapshot`）
- 异常：`RelationshipError`

### 3. `domains/healthcare.py` —— Healthcare 领域

医疗纯计算 + 治疗命令链 + 隐私/模式治理：挂号/就诊报价/医保结算/生理期/
周期规律评估全纯函数；药价三件套（quote_source/quoted_at/price_version）缺一拒收；
治疗链失败不假装成功；模拟/真实医疗 mode 隔离；健康数据一律 PRIVATE。

关键公开 API：

- 常量：`DOMAIN`、`HEALTH_READ_SCOPE` / `HEALTH_WRITE_SCOPE`、
  `MODE_SIMULATED` / `MODE_REAL` / `DOMAIN_MODES`、`TREATMENT_CHAIN_STEPS`、
  `REGISTRATION_FEES`、`INSURANCE_RULES`、`PERIOD_PHASES`
- 纯计算：`registration_fee` / `visit_quote` / `insurance_settle` /
  `period_info` / `cycle_regularity`
- 药价：`DrugPriceQuote`、`drug_price_quote`（三件套强制）
- 治疗链：`ChainStepRecord`、`TreatmentChainResult`、
  `TreatmentChain(finance_authorize, finance_settle)`（`run` / `get`，
  跨域协作走注入回调，不 import Finance/Market 内部）
- scope 守卫：`require_health_read`、`assert_private_record`
- 异常：`HealthcareError`

### 4. `domains/market.py` —— Market 子域

市场价格目录：价格目录/城市系数/缓存 → MarketService；只答「有什么/报价/来源/
时间」四件事，**不存在任何扣款 API**；网络请求进 Worker、Runtime 只做纯计算；
刷新失败用昨日缓存 ±3% 漂移不重试。⚠️ market ≠ company。

关键公开 API：

- 常量：`DOMAIN`、`READ_SCOPE`、`TAKEOUT_MARKUP` / `STALE_DRIFT` / `CACHE_TTL`、
  `DEFAULT_CITY_FACTORS`
- 记录：`CatalogItem`、`PriceQuote`（价格/来源/时间/版本四要素）
- 数据与门面：`PriceBook`、`MarketService`（`refresh` / `mark_stale` /
  `available` / `quote` / `sources`）
- 跨域只读门面：`QuoteAPI`、`build_quote_api`（catalog/quote/sources 三个只读方法）
- scope 守卫：`require_market_read`
- 异常：`MarketError`

### 5. `domains/company.py` —— Company（企业）子域

企业组织子域：GROUP/部门/人员名册/招聘/经营报表/企业文化，全部纯函数、
不落库不联网；所有写入带治理标记（`reality_mode` + `verification`）；
人员一律引用统一 person_id（只登记岗位，不铸造 ID）。
⚠️ company ≠ market：公司不报价，市场不开人。

关键公开 API：

- 常量：`DOMAIN`、`READ_SCOPE` / `WRITE_SCOPE`、`REALITY_MODES`、
  `DEFAULT_REALITY_MODE` / `DEFAULT_VERIFICATION`、`GROUP`、`CULTURE`、`DEPARTMENTS`
- 记录：`StaffMember`
- 领域服务：`CompanyDomain`（`departments` / `department` / `update_department` /
  `hire` / `fire` / `staff_of` / `recruitable` / `monthly_report` / `culture` /
  `president_cognition`）
- scope 守卫：`require_company_read` / `require_company_write`
- 异常：`CompanyError`

### 6. `domains/ids.py` —— 统一 ID 底座

跨模块唯一 ID 的铸造与校验：前缀标明类别（P-/E-/R-/I-/EV-/A-/TX-/QU-/AZ-/RC-/
TR-/MQ-），`new_id` 铸造 + 进程内防碰撞登记，`validate_id` 格式校验，
其他模块一律走 `reference_*` 只读引用。

关键公开 API：

- `ID_PREFIXES`、`new_id` / `validate_id` / `register_existing` / `category_of`
- 只读引用入口：`reference_person_id` / `reference_entity_id`
- `IdRegistry`（可选显式登记处：`mint` / `absorb`）

### 附：`domains/__init__.py` —— 领域包入口

- `DOMAIN_REGISTRY`：域名 → 模块注册表（跨域路由/授权按这里取 scope 前缀）
- `SCOPE_CONTRACT`：跨域协作 scope 契约（与 amo_data.permissions / auth 命名对齐）

## 二、terminal —— 13 模块

### 1. `context_engine.py` —— Context Engine（方案 4.4）

智慧体核心：十路上下文（system_rules/session_state/recent_messages/task_history/
summaries/topic_history/user_facts/tool_results/transient_info/provider_format）
+ 十一步构建流程 + 每次请求产出可解释的 `ContextManifest`。

关键公开 API：`ContextEngine.build`、`ContextRequest` / `ResolvedRequest` /
`ContextBuildResult` / `ContextManifest`（`explain` 调试视图）、
`LANE_SPECS` / `CONTEXT_LANES`、协议接口 `MessageSource` / `FactSource` /
`ToolSource` / `ProviderRegistry` / `ManifestStore` / `RequestSender`、
内存实现 `InMemoryMessageSource` / `InMemoryFactSource` / `InMemoryToolSource` /
`InMemoryManifestStore`、`OpenAIStyleProvider` / `DefaultProviderRegistry`。

### 2. `context_budget_policy.py` —— 动态 Token 预算策略（方案 4.4.4）

一次模型请求的总预算怎么来、怎么分、不够了怎么办：Provider 窗口读取、
输出/工具/系统预留、按任务类型十路动态分配、四级升级阶梯
（去重→压缩→调整检索→按优先级截断）、用量记录、按模型策略配置。

关键公开 API：`DynamicTokenBudget`（`allocate` / `dedupe` / `compress` /
`retrieval_adjust` / `truncate_by_priority` / `record_usage` / `usage_history`）、
`ProviderProfile`、`StrategyConfig` / `TaskBudgetProfile` / `StrategyRegistry`、
`BudgetItem`（鸭子类型协议）、`BudgetUsage`。

### 3. `context_budget.py` —— 单轮共享预算器（方案 5.1 ④）

一轮对话里六层（core/state/memory/task/dialogue/tools）配额共享预算器：
fit/trim/audit、行边界截断、配额之和 ≤ 总预算硬约束；token 估算走
`TokenEstimator` 插件（Provider tokenizer 注册即用，字符启发式兜底）。

关键公开 API：`ContextBudget`（`fit` / `trim_text` / `check` / `audit` /
`audit_tokens` / `adjust_budget` / `layer_of`）、`TokenEstimator` /
`CharHeuristicEstimator` / `ProviderTokenizer` / `TokenEstimatorRegistry`、
`count_tokens`、`BudgetExceeded`。

### 4. `persona_models.py` —— 人格/行为模型分离（方案 5.1 ②）

把混在一起的 PersonaProfile/短时状态/情绪/回复策略拆成五个显式对象：
persona 事实来自 data 平台（不可被运行时覆盖）、state 可写可回放、policy 可换。

关键公开 API：`PersonaProfile`（`from_facts` / `to_block`）、`PersonaState`
（`apply_event` / `to_events`）、`EmotionState`（`decay` / `blend` /
`dominant_label`）、`ReplyPolicy`、`ConversationPolicy`、
`PersonaRuntime`（装配点：`from_source` / `update_state` / `replay_events`）。

### 5. `behavior_policy.py` —— 行为裁决策略化（方案 5.1 ③）

行为裁决从写死权重改为显式 `BehaviorPolicy`：权重/门槛/硬闸都是数据，
可配置、可版本化（`POLICY_VERSION` 对账），支持离线评测对比策略版本。

关键公开 API：`BehaviorSignals`、`BehaviorPolicy`（`with_weights`）、
`arbitrate`（纯函数：信号 + 策略 → 裁决）、`ArbitrationResult`
（`should_reply` / `to_dict`）、`evaluate_offline`（命中率/误报漏报/信号贡献）。

### 6. `memory_tiers.py` —— 记忆轻重分层 + 摘要链

imprint/important/normal 三档：词表命中定档 + 防误判护栏（单命中不钉死、
群聊摘要封顶、自动 imprint 证据门禁）、人工档不可推翻、归档豁免保护；
摘要链「到点没有」判定。本模块不碰存储。

关键公开 API：`TIER_IMPRINT` / `TIER_IMPORTANT` / `TIER_NORMAL`、
`classify_tier` / `tier_of` / `durability_for_tier` / `apply_tier_to_entry` /
`is_protected_from_retention` / `marker_hits` / `compact` / `normalize_llm_tier`、
`SummaryChain`（`interval_elapsed` / `append` / `chain_for` / `recent`，
kv_get/kv_set 回调注入）。

### 7. `memory_lifecycle.py` —— 记忆生命周期

遗忘曲线（分档半衰期指数衰减、下限 0.05 只降排名不静默删除）、强化热度、
open-loop（承诺/待办/情感债）TTL 保护、退休候选只报不动手。不碰任何存储。

关键公开 API：`HALF_LIFE_DAYS` / `DECAY_FLOOR` / `OPEN_LOOP_DEFAULT_TTL_DAYS`、
`compute_decayed_reinforcement` / `decay_factor_for` / `decay_multiplier_for` /
`apply_decay_to_importance` / `apply_lifecycle_score` / `evaluate_lifecycle` /
`LifecycleScore`、`is_open_loop_candidate` / `is_open_loop_resolved` /
`open_loop_expired` / `is_protected_from_retention`、`retirement_candidates`。

### 8. `memory_service.py` —— Memory Lifecycle 服务（方案 5.1 ⑤）

把 memory_tiers + memory_lifecycle 收成一个可注入服务：分档（词表 + 人工档
护栏）、衰减只影响检索权重（无 delete/archive API）、强化按半衰期冷却、
承诺保护、退休候选只报。

关键公开 API：`MemoryLifecycle`（`classify_entry` / `tier_of` /
`retrieval_weight` / `rank` / `reinforce` / `promise_guard` /
`retirement_candidates` / `audit`）、`RetrievalScore`。

### 9. `retrieval_engine.py` —— 检索引擎（方案 4.4.6）

并行四路召回（FTS/vector/entity/time）→ RRF 融合 → 冲突检测 →
信任/时效重排 → 证据包 token 截断；证据不足 abstain（六类原因）；
每次检索写审计轨迹。存储协议 `RetrievalStore` 可注入，纯逻辑步骤可单测。

关键公开 API：`NexoraRetrievalEngine.retrieve`、`RetrievalQuery` /
`RetrievalHit` / `FusedHit` / `ConflictReport` / `RankedHit` / `EvidenceRecord` /
`EvidencePack` / `AbstainDecision` / `RetrievalTrace` / `RetrievalResult`、
纯函数 `rrf_fuse` / `detect_conflicts` / `rerank` / `build_evidence_pack` /
`should_abstain`、abstain 常量（`ABSTAIN_NO_EVIDENCE` 等六种）、
`RetrievalStore` / `InMemoryStore`、`TraceSink` / `InMemoryTraceSink`。

### 10. `summary_versions.py` —— 摘要与版本系统（方案 4.4.5）

摘要不是覆盖原始历史的替代品：版本链（supersedes 回指、rollback/regenerate）、
回链校验（新摘要必须带 source_message_ids 指向原文，未通过校验拒绝覆盖）、
ACTIVE/STALE/SUPERSEDED/RETRACTED 状态机。

关键公开 API：`SummaryRecord`、`SummaryStore` 协议 / `InMemorySummaryStore`
（`add_summary` / `supersede` / `rollback` / `mark_stale` / `active_summaries` /
`get_summary`）、`validate_supersede` / `SupersedeCheck`、
`STATE_ACTIVE` / `STATE_STALE` / `STATE_SUPERSEDED` / `STATE_RETRACTED`。

### 11. `tool_registry.py` —— Tool Registry / Tool Executor（方案 5.1 ⑦）

行为指引/指令处理/零散工具函数迁出为显式 Tool 体系：注册查询列举、
带超时与错误分类的执行器（结构化结果）、动作库指引作为普通工具注册。

关键公开 API：`ToolSpec`（`to_manifest`）、`ToolRegistry`（`register` /
`unregister` / `get` / `list` / `manifest` / `register_commands`）、
`ToolExecutor.execute` / `ToolResult`、`classify_error` / `ERROR_KINDS`、
`action_library_hint`、`register_default_tools`。

### 12. `model_router.py` —— Model Router（方案 5.1 ⑦）

辅助模型路由与错误分类 + 五档认知路由（轻量/中等/强推理/生成/嵌入）：
不写死任何 provider/模型名（候选只来自配置）、失败分得清、
选谁/为什么降级都要能说出 reason；健康状态只在内存记，重启清空。

关键公开 API：`ProviderRouter`（`tier_for_task` / `needs_model` /
`tier_candidates` / `pick_tier` / `candidates` / `healthy` / `note` /
`health` / `pick` / `stats`）、`classify_error` / `ERROR_KINDS`、
`MODEL_TIERS` / `TIER_LABELS` / `TASK_TIER_MAP` / `NO_MODEL_TASKS` /
`TIER_FALLBACK` / `HEALTH_TTL`。

### 13. `worker_jobs.py` —— Worker Job（方案 5.1 ⑥）

媒体/语音/图片理解从消息主循环剥离：主链只做轻判，重活提交成 `WorkerJob`
立即返回；`WorkerPool` 异步消费、handler 由宿主注册（核心不 import 媒体实现）；
任务结果经事件回流。

关键公开 API：`WorkerPool`（`register` / `unregister` / `start` / `stop` /
`submit` / `status` / `result` / `pending_count` / `recent`）、`WorkerJob` /
`JobStatus`、`MediaJobDispatcher`（`detect_media` / `dispatch` /
`understanding_text`）。

## 三、fusion —— 三模块（融合层）

`fusion/__init__.py` 当前为空（不重导出子模块），使用方直接导入子模块
（`from nucleus.fusion import events`）。`fusion/README.md` 为契约文字说明。

### 1. `fusion/events.py` —— 领域事件层

跨模块事件信封 + 纯内存事件总线：不重复造领域内事件原语（关系事件复用
`relationship.EVENT_RELATIONSHIP_CHANGED`、医疗链步骤复用
`healthcare.TREATMENT_CHAIN_STEPS`），只做统一信封与路由——重放按 event_id
去重不二次投递，处理器异常被隔离记录、不炸整条路由。

关键公开 API：事件类型常量（`RELATIONSHIP_CHANGED` / `BANKING_QUOTE_CREATED` /
`BANKING_AUTHORIZED` / `BANKING_EXECUTED` / `BANKING_RECEIPT_ISSUED` /
`MEDICAL_QUOTE_CREATED` / `FINANCE_AUTHORIZATION_REQUESTED` / `PAYMENT_RECEIPT` /
`TREATMENT_EXECUTED` / `KNOWN_EVENT_TYPES` / `WILDCARD`）、来源域常量
（`SOURCE_BANKING` / `SOURCE_HEALTHCARE` / `SOURCE_RELATIONSHIP` / `SOURCE_FUSION`）、
`FusionEvent`（`as_dict`）、`FusionEventBus`（`subscribe` / `publish` /
`has_event` / `history` / `chain_history` / `error_reports` / `subscriber_count`）、
`DeliveryReport`、`FusionEventError`。

### 2. `fusion/identity.py` —— 统一 ID 守卫

person_id/entity_id 跨模块唯一的守卫层：只校验/登记、**不铸造**——
跨模块入口断言委托 `ids.reference_*`，`ReferenceGuard` 登记合法引用，
payload 出现未登记 ID 即判疑似绕过 ids 自造。

关键公开 API：`assert_person_reference` / `assert_entity_reference` /
`validate_payload_ids`、`ReferenceGuard`（`observe_person` / `observe_entity` /
`is_known_person` / `is_known_entity` / `known_person_count` /
`known_entity_count` / `check_payload`）、`FusionIdentityError`。

### 3. `fusion/authz.py` —— 授权 API 编排

scope 检查纯函数 + 跨模块只读 Quote API 守卫：不另立 scope 词汇表，
`ACTION_SCOPES` 把 fusion 动作名映射到 `SCOPE_CONTRACT` 键，
`validate_contract` 做契约漂移检查（领域契约变了立刻报警）。

关键公开 API：`check_scope` / `require_scope` / `scope_for_action`、
`ADMIN_SCOPE`、`ScopeDecision`（`as_dict`）、`QuoteApiGuard`
（包装 market 只读 Quote API，每次调用先过 `market:read`；
只透出 catalog/quote/sources）、`validate_contract`、`FusionAuthError`。