# WebUI 结构审计与修复路线（2026-12-12）

## 当前基线

- 仓库：`GM888888456/Core-module`，分支基线：`main`，审计提交：`87e210a266384a63d62d149852675c6c0a04635c`。
- 统一插件入口：`plugins/DeepSeek_Harness_Amo/`。
- API 契约：`docs/API_unified_module.md`。
- 五个子系统：`amo_terminal`、`amo_relationship`、`amo_market`、`amo_medical`、`amo_finance`。

## 已确认的问题

1. 根面板 `plugins/DeepSeek_Harness_Amo/views/dashboard/index.html` 与 `amo_terminal/views/dashboard/index.html` 内容完全相同（相同 Git blob），但各自的 `shell.js` 和 `dashboard-base.css` 有差异。根 shell 为 587 行、终端 shell 为 557 行；根 CSS 为 1,074 行、终端 CSS 为 953 行。差异并非全部是随机漂移：根 shell 新增了官方宿主 iframe（opaque origin）下的父页 API bridge 回退，根 CSS 则是终端 CSS 的严格超集（终端 953 行全部相同，根文件额外 121 行）。不能盲目用一份覆盖另一份，需先明确统一插件与旧终端独立插件的运行环境。
2. 五个子系统各自保留 dashboard 资源，部分页面拥有独立结构和样式；没有统一、明确的共享设计系统与组件契约。
3. 面板资源已经有懒加载、页面级 JS/CSS、统一 API bridge 等良好基础，不应推倒重写；应保留现有 API、配置文件名、插件注册名、数据目录和兼容符号链接。
4. 当前最新提交将五个插件融合为统一模块。此时直接全量重写 WebUI 会把目录融合、API 接线和视觉重构混在一起，回归风险很高。

## 修复目标

- 选定唯一 dashboard shell、主题令牌、导航、通知/确认、请求桥接和错误呈现作为公共基线。
- 五个业务模块保留独立页面入口和领域逻辑；共享布局与组件通过稳定契约复用。
- 逐步消除根面板与 `amo_terminal` 的重复页面副本，或明确其中一个为生成/发布产物，禁止手工双份维护。
- 统一响应式断点、表单控件、空态/加载/错误态、危险操作确认、键盘可访问性。
- API 路由和字段以当前服务端实现与 `docs/API_unified_module.md` 为准，不因 UI 整理改动数据语义。

## 实施顺序

1. 建立页面/脚本/样式资源清单，记录各子系统入口、静态资源路径、注册名和 API 前缀。
2. 对比根 dashboard 与终端 dashboard 的 shell/CSS 差异，确认每一项差异的实际用途，再收敛到单一公共实现。
3. 提取公共 tokens、shell、导航、API bridge、表格/表单/弹窗/通知组件；领域页面继续独立懒加载。
4. 逐个迁移 Finance、Relationship、Medical、Market，最后迁移 Terminal；每迁移一个模块就验证其 API 路由、权限、缓存失效和移动端布局。
5. 增加静态资源完整性检查与浏览器端冒烟测试，确保打包后的插件能加载所有资源。
6. 删除重复文件必须等所有引用、打包路径和回滚点都验证后再做。

## 不做的事

- 不覆盖用户配置、插件数据目录或 SQLite 文件。
- 不改旧插件注册名、API 路径、请求/响应字段和权限范围。
- 不在没有验证的情况下删除兼容链接或历史面板。
- 不把数据库快照或真实用户数据提交到公开仓库。


## 差异复核补充

已逐行比对根 dashboard 与 `amo_terminal` 旧面板资源：根 CSS 完整包含终端 CSS，额外 121 行；根 shell 在原实现上增加官方宿主 iframe 的父页 API bridge 认证回退（本轮 2026-12-12 新增），并有少量配套调整。该差异有明确兼容目的，不能当作纯重复代码直接删除。后续应将“统一插件宿主”和“旧终端独立宿主”定义为两个明确运行目标，再决定是否用共享基础层 + 宿主适配器替代双份 shell。


## 第二轮：资源兼容性与自动化门禁

- 新增 `tests/test_dashboard_assets.py`：锁定统一面板与旧终端面板 HTML 同步关系；验证根 CSS 按顺序完整包含旧终端 CSS；明确根 shell 的官方 iframe bridge fallback 是有意差异；检查页面入口依赖的资源文件存在。
- 在 Core-module CI 中加入 dashboard JavaScript 语法检查，覆盖统一插件与旧终端两套 `views/dashboard/*.js`。
- 2026-12-12 工作分支 CI 已通过：导入 smoke test、全部 dashboard JS 语法检查、资源兼容性测试。
- 未更改线上 dashboard 行为、API、插件注册名或用户数据；本轮只增加回归测试和 CI 门禁。


## 第三轮：统一 WeChat 风格基础层

- 已将统一插件 dashboard 的完整基础样式同步到旧 `amo_terminal` dashboard。两者仍使用各自的 shell.js（保留宿主差异），但共享 HTML 与基础 CSS 现在完全一致。
- 旧终端面板因此获得统一插件已有的微信式灰底/白卡、绿色强调色、圆角令牌，以及窄屏底部 TabBar 和 safe-area 适配。
- 保留根 shell 官方宿主 iframe 的 API bridge fallback；没有用旧 shell 覆盖新 shell，也没有改变页面 API 或业务模块行为。
- CSS 兼容性测试现验证两份 CSS 的行内容完全可对齐；dashboard JS 语法与资源测试 CI 已通过。

- 补充测试要求统一插件与旧终端基础 CSS 字节级完全一致，并锁定微信绿 `#07c160`、760px 竖屏底部导航及 safe-area 适配。

- 最终 CI run `48968573728` 已通过，覆盖 import smoke、dashboard JavaScript 语法、HTML/CSS 一致性、WeChat 配色和 safe-area 测试。

- 进一步补齐 iOS 竖屏安全区：顶部栏计入 `safe-area-inset-top`，底部 TabBar 保留 `safe-area-inset-bottom`；移动端输入控件统一 16px，避免 Safari 聚焦缩放；主题按钮触控区域加大。

## Unified module code duplication beyond the UI

A Git-tree blob-hash inventory also found byte-identical cross-subsystem helpers in the merged plugin:

- `config_guard.py` and `knowledge_link.py` are repeated across the five domain packages.
- `tools/check_version.py` is repeated across all five packages.
- `chain.py`, `link.py`, and `config_watch.py` have multiple identical copies across Finance, Market, Medical, Terminal, and nested media/memory packages.
- Shared logo and dashboard theme assets are duplicated in several package locations.

The largest domain entry files are still substantial (Terminal `main.py` about 6,055 lines, Finance `main.py` about 3,437 lines, Medical `main.py` about 1,530 lines). This is a later maintainability target, but it should not be mixed into the dashboard styling change.

**Recommended next step:** introduce a small `amo_shared/` package for genuinely common helpers (configuration path resolution, API gateway/link client, version checks, config watch, and shared idempotency primitives). Keep compatibility shim modules at the old import paths so existing relative-import fallbacks and standalone plugin loading continue to work. Consolidate one helper family at a time with import smoke tests for each sub-package and unified plugin lifecycle tests. Do not merge domain-specific business rules into the shared package.
