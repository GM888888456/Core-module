# 智慧幻方 · 统一模块（DeepSeek_Harness_Amo 2.0.0）

2026-12-11 融合：原五个插件合并为一个 AstrBot 插件。

## 结构

```
DeepSeek_Harness_Amo/
├── metadata.yaml          # name: DeepSeek_Harness_Amo（面板显示「智慧幻方」）
├── main.py                # AmoUnifiedPlugin：装载/绑定/生命周期（唯一入口）
├── amo_terminal/          ← 原 DeepSeek_Harness_Amo_Terminal（终端：人格/记忆/日程/影像/语音）
├── amo_relationship/      ← 原 DeepSeek_Harness_Amo_Image（关系；注册名一直是 ..._Relationship）
├── amo_market/            ← 原 DeepSeek_Harness_Amo_Market（公司）
├── amo_medical/           ← 原 DeepSeek_Harness_Amo_Medical（医疗）
├── amo_finance/           ← 原 DeepSeek_Harness_Amo_Finance（银行）
└── DeepSeek_Harness_Amo_Terminal -> amo_terminal   等 7 个符号链接
```

符号链接（含 `Astrbot_Amo_forever -> amo_terminal`）是为了让散落在各处的
「按旧目录名找终端插件」的查找逻辑（config_guard/link/chain 的 `_TERMINAL_DIRS`）
在融合后继续命中，不用逐个改代码。

## 融合时保持不变的

- **配置**：各子系统仍读写 `config/<原插件名>_config.json`（关系子系统沿用
  `DeepSeek_Harness_Amo_Image_config.json`，与原加载器一致）。
- **数据**：全部仍在 `plugin_data/<各自 PLUGIN_NAME>/`，一个字节没动
  （终端 kv 库仍是 `plugin_data/Astrbot_Amo_forever/amo_forever.db`）。
- **跨插件引用**：五个子系统以原插件名注册进 star_registry
  （`get_registered_star("DeepSeek_Harness_Amo_Terminal")` 等照常可用），
  但标记 `reserved=True`，面板里只显示「智慧幻方」一个入口。
- **事件处理器 / LLM 工具**：由 main.py 统一绑定到各自子系统实例
  （加载器只绑主模块，子模块的 @filter 处理器必须手动绑，terminate 时同步停用）。

## 本次顺手修的 bug

1. `amo_core/knowledge/__init__.py` 补导出 `AmoDataGateway`
   （memory_ops/human_state 一直报 cannot import name）。
2. `amo_core/misc.py` 里 `get_registered_star("DeepSeek_Harness_Amo_Image")`
   → `..._Relationship`（旧名从未注册过，永远解析失败）。
3. Market `main.py` 数据目录、`company.py`/`quant.py` 的 `self_name()`、
   Finance `_data_dir()` 兜底、五份 `config_guard.fallback_data_dir`：
   全部改成优先 `get_astrbot_data_path()`，不再依赖「上跳两级」的目录层级
   （融合后层级变深，旧算法会把数据写进 `plugins/plugin_data/`——已有一个
   2026-11-19 的遗留脏目录被挪去备份）。

## 回滚

```sh
docker exec DeepSeek-Amo true  # 容器无需动
mv /data/astrbot/plugins/DeepSeek_Harness_Amo /data/astrbot/plugins_backup_merged_20261211-225624/DeepSeek_Harness_Amo_new
mv /data/astrbot/plugins_backup_merged_20261211-225624/DeepSeek_Harness_Amo_{Terminal,Image,Market,Medical,Finance} /data/astrbot/plugins/
mv /data/astrbot/plugins_backup_merged_20261211-225624/stray_plugins_plugin_data /data/astrbot/plugins/plugin_data  # 可选
docker restart DeepSeek-Amo
```
完整打包备份：`/data/astrbot/_backups/plugins_pre_merge_20261211-225144.tar.gz`。

## 已知遗留（非融合引入）

- 「人格模板读不到，用上次的解析缓存」：融合前就有的老警告（llm_service
  找 `plugin_data/Astrbot_Amo_forever/persona_archive.json`，该文件在
  `DeepSeek_Harness_Amo_Terminal/` 目录下），人格功能走缓存正常。
- 星桥（api.starbridge.zone）与和风专用域名从本机 TLS 层超时：外部线路问题，
  影响 LLM 调用与生图后端，与插件无关。
- 数据平台 `amo-data-platform-api-1:8090` 容器已不存在：共享记忆召回降级为纯本地。