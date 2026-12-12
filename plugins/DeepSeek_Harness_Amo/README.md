# 智慧幻方 · Amo 统一模块（DeepSeek_Harness_Amo）

**五合一**：终端（人格/记忆/日程/心流/影像/语音）＋ 关系 ＋ 公司（市场）＋ 医疗 ＋ 银行。
2026-12-11 由原五个插件融合而成，配置与数据目录全部原位保留。

## 子系统与面板

| 子包 | 原插件 | 注册名（跨模块引用用） |
|---|---|---|
| `amo_terminal/` | DeepSeek_Harness_Amo_Terminal | DeepSeek_Harness_Amo_Terminal |
| `amo_relationship/` | DeepSeek_Harness_Amo_Image | DeepSeek_Harness_Amo_Relationship |
| `amo_market/` | DeepSeek_Harness_Amo_Market | DeepSeek_Harness_Amo_Market |
| `amo_medical/` | DeepSeek_Harness_Amo_Medical | DeepSeek_Harness_Amo_Medical |
| `amo_finance/` | DeepSeek_Harness_Amo_Finance | DeepSeek_Harness_Amo_Finance |

WebUI 面板（插件详情 → 面板）：
- **智慧幻方：终端面板**（`views/dashboard/`）——人格档案、记忆、心情、照片、衣柜、银行、公司、医院、日程生活、她的世界
- **智慧幻方：关系面板**（`views/relationship/`）——人物身份、社会关系、信任熟悉度、互动历史

## 配置与数据（融合时保持不变）

- 配置：各子系统仍读写 `config/<原插件名>_config.json`（关系子系统沿用
  `DeepSeek_Harness_Amo_Image_config.json`）
- 数据：`plugin_data/<各自 PLUGIN_NAME>/` 原位不动（终端 kv 库仍在
  `plugin_data/Astrbot_Amo_forever/amo_forever.db`）
- 共享记忆：`amo-data-platform-api-1:8090`（记忆库容器，见
  `/data/astrbot/amo-data-platform/README.md`）

## 目录里的兼容符号链接

`DeepSeek_Harness_Amo_Terminal -> amo_terminal` 等 7 个链接，供散落在各处的
「按旧目录名找终端插件」逻辑（config_guard/link/chain 的 `_TERMINAL_DIRS`）继续命中。

## 回滚

`/data/astrbot/_backups/plugins_pre_merge_20261211-225144.tar.gz` 与
`/data/astrbot/plugins_backup_merged_20261211-225624/`（原五目录 + 脏目录备份）。
详见 `MERGE_NOTES.md`。