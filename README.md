# NEXORA_Amo_Nucleus

NEXORA 五模块融合核心（公开，源码框架）。

## 定位

五模块：**Terminal / Finance / Relationship / Medical / Market**。

认知数据平台不是第六业务模块、是所有模块共同依赖的数据基础设施。

本仓库承载领域逻辑与认知运行时的**纯计算权威实现**（Python 3.10+，
纯标准库、零第三方运行时依赖）；持久化、路由层（FastAPI）、Worker 宿主与
消息平台接线在平台侧，不在本仓库。

## 结构

```
src/nucleus/
├── domains/    领域层：五个业务子域 + 统一 ID 底座
│   ├── banking.py        Banking/Finance 域（账本命令链、幂等、整数分）
│   ├── relationship.py   Identity&Relationship 域（统一 person_id、关系治理）
│   ├── healthcare.py     Healthcare 域（治疗命令链、隐私/模式隔离）
│   ├── market.py         Market 子域（目录/报价，只答不扣；≠ company）
│   ├── company.py        Company 子域（企业组织/人员/报表；≠ market）
│   └── ids.py            统一 ID 底座（铸造 + 引用校验）
├── terminal/   Terminal 认知运行时（13 模块：上下文引擎/预算/人格/行为/
│               记忆/检索/摘要版本/工具/模型路由/Worker）
└── fusion/     融合层：领域事件总线（events）/ 统一 ID 守卫（identity）/
                授权 API 编排（authz）；纯计算，单向依赖 domains
```

## 五模块

1. **Terminal** —— 智慧体终端认知运行时（`terminal/`）
2. **Finance** —— 资金域（`domains/banking.py`）：quote→authorize→execute→receipt 命令链
3. **Relationship** —— 身份关系域（`domains/relationship.py`）：统一 ID、关系推断治理
4. **Medical** —— 健康域（`domains/healthcare.py`）：治疗命令链、模拟/真实模式隔离
5. **Market** —— 市场价格子域（`domains/market.py`）：只读报价，无扣款 API

## 快速开始

```bash
# 无需安装：src layout 直接跑
PYTHONPATH=src python3 -c "from nucleus import domains; print(sorted(domains.DOMAIN_REGISTRY))"

# 或可编辑安装（包名 nexora-amo-nucleus）
pip install -e .            # 核心
pip install -e ".[dev]"     # 含 pytest

# 运行测试（tests/ 为空时 pytest exit 5 属正常）
PYTHONPATH=src python3 -m pytest tests/ -q
```

最小示例（banking 命令链，实测可跑）与完整文档：

- [docs/usage.md](docs/usage.md) —— 安装/导入/测试/最小示例
- [docs/architecture.md](docs/architecture.md) —— 架构、统一 ID 与 scope 契约、领域事件链
- [docs/modules.md](docs/modules.md) —— domains 六模块 + terminal 13 模块清单

## 状态说明

这是**源码框架**，不是已验收产品：

- domains/terminal/fusion 为纯标准库实现，契约（SCOPE_CONTRACT、
  DOMAIN_REGISTRY、命令链状态机）以源码 docstring 为准；
- fusion/ 三模块（events/identity/authz）为新增内容，`__init__.py` 尚未
  重导出子模块，使用方需直接导入（`from nucleus.fusion import events`）；
- tests/ 由平台侧逐步补齐；持久化/路由/Worker 宿主在平台侧仓库。


## 统一模块（2026-12-12）

`plugins/DeepSeek_Harness_Amo/` —— 智慧幻方五合一统一模块现网全量代码
（终端/关系/公司/医疗/银行 + 微信风面板 views/），路由契约见
`docs/API_unified_module.md`。`src/nucleus/` 库形态保持不变。

## 外置认知记忆平台

长期记忆由独立仓库 [Module-database](https://github.com/GM888888456/Module-database)
提供，Terminal 负责唯一的对话记忆注入与上下文组装；Finance / Relationship /
Medical / Market 通过受限的模块 API 凭据按需读取各自授权域，避免五个模块
重复注入整份记忆。接入、权限和环境变量说明见
[`docs/MODULE_DATABASE_BRIDGE.md`](docs/MODULE_DATABASE_BRIDGE.md)。


## External Module-database memory integration

Finance, Medical, Market and Relationship each expose a module-scoped memory adapter backed by the shared `amo_terminal/amo_shared/knowledge_link.py` implementation. The adapters provide `memory_search()`, `memory_remember()`, `memory_status()` and the corresponding `/memory/search`, `/memory/remember`, `/memory/status` web APIs.

Runtime secrets belong in `/AstrBot/data/amo_data.env` (mode 0600), never in Git:
- `AMO_DATA_API_URL`
- `AMO_DATA_API_TOKEN_FINANCE` / `AMO_DATA_OWNER_ENTITY_ID_FINANCE`
- `AMO_DATA_API_TOKEN_MEDICAL` / `AMO_DATA_OWNER_ENTITY_ID_MEDICAL`
- `AMO_DATA_API_TOKEN_MARKET` / `AMO_DATA_OWNER_ENTITY_ID_MARKET`
- `AMO_DATA_API_TOKEN_RELATIONSHIP` / `AMO_DATA_OWNER_ENTITY_ID_RELATIONSHIP`

Each token must have its own least-privilege `data:read`, `data:read:private`, `data:read:domain:module.<name>`, `data:write:memory` and `data:write:domain:module.<name>` scopes. The database remains the source of truth; Terminal is the only automatic conversational injection point. Domain modules query only when their concrete workflow requires it.

The four domain modules' `/memory/status` responses include safe, non-secret configuration diagnostics so missing URL/token/owner settings can be identified without exposing credentials. See `plugins/DeepSeek_Harness_Amo/amo_terminal/amo_data.env.example` and the Module-database `docs/PLUGIN_INTEGRATION.md` for the complete deployment contract.
