# 五模块外置记忆接入说明

## 目标

Terminal、Finance、Medical、Market、Relationship 共用 Module-database，但各领域插件使用各自的 API Token 和 `module.<name>` 命名空间。模块本地账本、健康状态、关系图等原有数据结构不被替换。

## 配置

将 `amo_terminal/amo_data.env.example` 复制为 AstrBot 数据目录下的 `amo_data.env`，权限设为仅运行用户可读写（例如 `chmod 600`）。

每个模块需要：

- `AMO_DATA_API_URL`：Module-database 根地址；
- `AMO_DATA_API_TOKEN_<MODULE>`：该模块独立 Bearer Token；
- `AMO_DATA_OWNER_ENTITY_ID_<MODULE>`：该模块所属实体 UUID。

Token 至少需要下列范围（以模块名替换 `<module>`）：

- `data:read`
- `data:read:private`
- `data:read:domain:module.<module>`
- `data:write:memory`
- `data:write:domain:module.<module>`

例如 Finance 的领域范围为 `module.finance`，Medical 为 `module.medical`。服务端仍会对 owner、visibility 和 domain 进行二次授权；客户端传入 owner UUID 不会绕过权限。

## 插件接口

四个领域插件均提供相同的 Python 接口：

- `memory_search(query, limit=5, budget_chars=1200)`
- `memory_remember(content, kind="MODULE_RESULT", origin_id="", metadata=None)`
- `memory_status()`

并注册对应的 Web API：

- `GET /<PLUGIN_NAME>/memory/status`
- `POST /<PLUGIN_NAME>/memory/search`，JSON: `{"query":"...","limit":5,"budget_chars":1200}`
- `POST /<PLUGIN_NAME>/memory/remember`，JSON: `{"content":"...","kind":"MODULE_RESULT","origin_id":"...","metadata":{}}`

Market 插件如果设置了 `web_prefix`，该前缀会位于插件名与路由之间。

Terminal 原有自主召回仍然使用自己的主记忆网关。领域插件的独立检索接口用于按领域读取其私有命名空间；当前接口可供 Terminal/编排器或管理端调用，但**不代表 Terminal 已自动把四个领域的结果全部合并进每轮上下文**。自动跨域编排应在确认各模块 Token 权限、召回触发条件和上下文预算后单独启用，避免把医疗、金融等敏感信息无条件注入所有对话。

## 行为约束

- 远端不可用时返回结构化失败，不阻断模块业务。
- `enable_knowledge_module=false` 时不进行远端读写。
- 模块写入仅写入自己的 `module.<module>` 域。
- 搜索结果遵循服务端证据包和 abstain 结果；不得把空结果解释为“数据库没有任何相关记忆”。
- 模块原有本地状态和账本不迁移、不删除。
