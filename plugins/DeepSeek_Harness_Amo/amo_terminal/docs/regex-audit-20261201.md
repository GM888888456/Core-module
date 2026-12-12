# Amo Regex Audit — 2026-12-01

> 第一阶段：只审计，不改行为。范围 `amo_core/**/*.py` + `main.py` + `text_clean.py`。
> 统计口径：`re.search/match/fullmatch/findall/finditer/sub/subn/compile` 调用点（含动态 pattern）。
> 结论：**没有发现 `should_reply` 一类变量**；真正的高风险不是“又一条正则”，而是
> `is_at_or_wake_command` 被当成“在跟我说话”的全局信号，以及几处旧的输出/情绪语义规则。

## 1. 总量

| 文件 | 正则调用点 | 主要分类 |
|---|---:|---|
| `amo_core/voice_guard.py` | 67 | OUTPUT_STYLE（鱼八股/AI 腔） |
| `text_clean.py` | 63 | FORMAT + 旧 INTERNAL_TEMPLATE |
| `main.py` | 39 | FORMAT / 协议 / 输出过滤 |
| `amo_core/humanize.py` | 20 | FORMAT（书面词替换） |
| `amo_core/text.py` | 17 | FORMAT |
| `amo_core/llm_guard.py` | 17 | FORMAT + INTERNAL_TEMPLATE |
| `amo_core/media_image/engine.py` | 13 | FORMAT（URL/提示词） |
| `amo_core/context.py` | 11 | QUERY_HINT + FACT 校验 |
| `amo_core/media_voice/decision.py` | 11 | FORMAT + 语音场景词表 |
| `amo_core/learn.py` | 11 | FACT / 称呼校验 |
| `amo_core/text_split.py` | 10 | FORMAT |
| `amo_core/media.py` | 8 | MEDIA / FORMAT |
| `amo_core/facts.py` | 10 | FACT（指定入口） |
| `amo_core/output_sanitizer.py` | 7 | FORMAT + 极窄 META |
| `amo_core/media_type.py` | 7 | MEDIA + QUERY_HINT |
| `amo_core/hostility.py` | 7 | SAFETY / DECISION-adjacent |
| `amo_core/boundary.py` | 7 | SAFETY / DECISION-adjacent |
| `amo_core/ticker.py` | 6 | FORMAT / 日程 |
| `amo_core/misc.py` | 6 | FACT / ACTION trigger |
| `amo_core/action` 系列 | 5 | FORMAT |
| 其余单文件 | 2–4 | FORMAT / FACT |

## 2. 分类规则

- **A FORMAT**：标签、协议、HTTP、UID/QQ、路径、时间格式、Markdown、金额格式。保留。
- **B MEDIA**：`face/mface/marketface/sticker/image/gif`。只进 `amo_core/media_type.py`。
- **C FACT**：相对日期、工作状态、城市、生日、生病时间点。只进 `amo_core/facts.py`。
- **D QUERY_HINT**：时间/关系/身份/咨询/跨平台召回。可保留 Regex，但只能触发“多查一段上下文”，不能决定回复。
- **E DECISION**：是否在叫 Amo、是否回复、是否插嘴、是否主动、模型是否在思考、用户意图。禁止新增 Regex。

## 3. 高风险（阶段二优先）

| 位置 | 逻辑 | 问题 | 分类 | 建议 | 风险 |
|---|---|---|---|---|---|
| `amo_core/context.py:673-691` | `addressed = ...` 计算后**全文件没有任何使用** | 死代码；如果以后有人接上，会把 `is_at_or_wake_command` 当成“在点名” | E | 直接删掉整段 | 低（当前死代码） |
| `amo_core/social.py:306` + `main.py:1793` | `_is_talking_to_me()` 里 `is_at_or_wake_command` → True；而 `on_message` 对**每条群消息**都设 `is_at_or_wake_command = True` | “在跟她说话”在群里恒为 True；影响敌意定向、防御话术、氛围情绪 | E | 把“框架要求进 LLM”和“真的在叫她”拆成两个 event extra；`_is_talking_to_me` 只认真实 @/名字/私聊 | 高 |
| `main.py:1823-1825` | `_directed = _named or _is_talking_to_me(event)` | 群里任何一句带攻击词的话都会被当成冲她来 | E/SAFETY | 跟随上一条修复；`directed` 只认 `_named` 或 `heartflow_target=="bot"` | 高 |
| `main.py:1919` | `talked_to_me = private or _is_talking_to_me(event)` | 群聊所有消息都按“跟她说话”推情绪，`ambient` 分支几乎不生效 | E | 同上；氛围消息应走 `ambient` | 高 |
| `main.py:3567-3575` | `addressed_to_me = _is_talking_to_me(event)` 决定是否拦防御话术/AI 自曝 | 群里恒 True → 群聊拦不住“你才人机” | E | 同上；这条是输出安全，不是回复决策 | 中高 |
| `main.py:3728-3738` | `_face_pat`：只要本轮入站带 `[图片]/<image_caption>/[表情]`，就删掉回复里“这只猫/图里/画面里…”的句子 | 现在普通照片/截图也会被删；与“用户明确问图里写了什么要走 Vision”冲突 | OUTPUT_FILTER | 只在 `event.amo_media_type == "sticker"`（或 `reaction_only`）时启用；普通 IMAGE/MIXED 不启用 | 高 |
| `text_clean.py:127-295` | `_META_SELF_TALK_RE`、`_META_PAREN_*`、`_META_PLAN_*` 等旧思维外泄规则 | 与 `output_sanitizer` 职责重叠；语义词多，容易误伤 | INTERNAL_TEMPLATE | 冻结，不再扩；只保留 DSML/标签/SPEAK/括号动作等格式规则 | 中 |
| `amo_core/voice_guard.py:50-105` | 67 条“鱼八股/AI 腔/念设定”规则 | 输出风格清理，包含“接这条/群聊规则”等语义句；误删会让她变哑 | OUTPUT_STYLE | 冻结；加“正常人格表达必须通过”的回归用例 | 中 |
| `amo_core/learn.py:129` | 生病词表 → `he_unwell_ts` | 是瞬时时间戳，不是永久事实；但词表会漏/误 | FACT | 迁到 `facts.extract_health_signal()`，只写 TTL 时间戳 | 低中 |
| `amo_core/media_voice/decision.py` `SCENE_RULES/EMOTION_WORDS` | 用词表决定语音场景/情绪 | 只影响语音，不影响被动回复；但会和新情绪状态机重复 | VOICE_DECISION | 保持现状，后续只从情绪状态机取 `emotion` | 低 |
| `amo_core/context.py:656/663/922/1001` | `_cross_q/_time_q/咨询/关系` | 只用于“多查一段上下文”，没有改 `should_reply` | QUERY_HINT | 保留；在注释里写明“只召回，不决策” | 低 |
| `amo_core/llm_guard.py:12-19` | 动作库模板 `半信半疑（…）`/`【接话动作】` | 结构化内部模板泄漏，不是自然语言意图 | INTERNAL_TEMPLATE | 保留；不要并入 `output_sanitizer` | 低 |
| `amo_core/output_sanitizer.py` `_META_PREFIX_RE/_META_OBJECT_RE` | 极窄成段推理前缀 | 符合“宁可漏，不误伤” | FORMAT/META | 保留；不再加词表 | 低 |
| `main.py` `AI_ADMISSION_RE/DEFENSIVE_RE` | 输出里的“我是 AI/你才人机” | 输出安全，不是回复决策 | OUTPUT_FILTER | 保留 | 低 |
| `amo_core/hostility.py` / `boundary.py` | 攻击/越界称呼识别 | 安全用途，命中后给授权/打关系 | SAFETY | 保留，但不要扩成“用户意图” | 中 |

## 4. 已经归位、不要回填

- `amo_core/media_type.py`：`TEXT/IMAGE/STICKER/GIF/VOICE/MIXED`，优先 raw Segment / `sub_type` / `summary`；`context.py` 不再用 `[图片]|表情包` 猜媒体。
- `amo_core/facts.py`：`extract_relative_day / extract_work_status / extract_user_city`；`context.py::_world_state_update_from_message` 只消费结构化结果。
- `amo_core/output_sanitizer.py`：reasoning 字段隔离 + 显式标签 + 极窄前缀；不负责“该不该回”。
- `amo_core/llm_guard.py`：API 错误 + 内部动作模板；不负责用户意图。

## 5. 阶段二建议的最小补丁顺序

1. 删 `context.py:673-691` 死代码 `addressed`。
2. 拆 `is_at_or_wake_command`：新增 `event.amo_agent_decides` 表示“框架要求进模型”，`_is_talking_to_me` 不再读它；真实 @/名字/私聊才 True。
3. 用 `event.amo_media_type` 给 `_face_pat` 加前置条件：仅 `sticker` 时启用；`IMAGE/MIXED` 放行。
4. 冻结 `text_clean.py` 的 META 规则与 `voice_guard.py` 的 67 条；只加测试，不再加规则。
5. 把 `learn.py` 生病词表迁到 `facts.py`，写 TTL 时间戳。
6. 补第 19 节的 12 条回归测试（正常“半信半疑/吃瓜/我就看一眼”必须通过）。

## 6. 不做什么

- 不新增 Address Router / Universal Intent Regex。
- 不用 Regex 决定 `should_reply / is_addressed / can_reply`。
- 不改主动私聊、群聊主动插话、主动任务、cooldown、睡眠/忙碌状态。
- 不动 WebUI、`llm_guard.py` 的错误拦截、主模型配置。
- 不为“减少正则”造 `RegexManager/UniversalClassifier` 这种大模块。

## 7. 实施状态（2026-12-01）

- 阶段二已完成：删 `context.py` 死的 `addressed`；拆 `amo_real_wake` / `amo_agent_decides`；`_face_pat` 只在 sticker/gif 时启用；`learn.py` 生病词表迁 `facts.extract_health_signal`。
- 阶段三已完成：`relative_day / work_status / user_city` 只由 `facts.py` 负责；`context.py` 只消费结构化结果。
- 阶段四已完成：`media_type.py` 统一判断 TEXT/IMAGE/STICKER/GIF/VOICE/MIXED；纯表情只跳过被动回复，不再 `stop_event` 掉整条事件链。
- 阶段五已完成：`output_sanitizer` 只做 reasoning 字段 + 显式标签 + 极窄前缀；`llm_guard` 保留动作模板/API 错误，并新增结构化括号旁白检测。
- 阶段六：`tests/test_regex_audit_regressions.py` 覆盖正常人格、Action Library、括号旁白、健康信号；全量 `pytest -q tests` 182 passed。
- 提交：`c126b87`、`ed6c7b9` 已推送 main。
- 仍未动：`voice_guard.py` 67 条风格规则、`text_clean.py` 旧 META 规则、`human_state.py` 情绪词表；下一轮只加误伤用例，不扩规则。

## 8. 旧规则误伤收窄（2026-12-01）

- `text_clean._META_SELF_TALK_RE`：不再因为「我要回家 / 我得回去了 / 我要回去上班」里的
  `回` 就判内心独白；只有 `回/接/答 + 一句/消息/这条/这句/话头` 才算。
- `text_clean._META_SELF_TALK_RE` 的「这轮/这次」分支要求后面接
  `判断/决定/回/接/说/不/看看/怎么/该不该/要不要`，不再吞「这次我要去杭州」。
- `text_clean._META_PLAN_ONLY_RE` 只认 `回/答 + 一句/话`，不再吞
  「他问我路怎么走，我只能说不知道」。
- `text_clean._META_PAREN_NARRATION_RE` 去掉「他/她说」这一支；括号里是引语
  （`（他说“晚安”）`）不再按动作括号/旁白吞掉；真正的「不插话/我该/这轮」仍然拦。
- `voice_guard` 删除/收窄：`我记住了`、`我不拦你`、`不添乱就行`、`接这条就行`
  不再被整条换掉；`这轮只回这一条` 仍按内部设定拦截。
- 回归语料从 7 条扩到 19 条，加 3 条内部语句必须拦截；`pytest -q tests` **183 passed**。
