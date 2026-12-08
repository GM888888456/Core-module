# -*- coding: utf-8 -*-
"""agent 配置段归一（对齐 AstrBot core/config/agent.py + 生产 cmd_config.json）。

生产实例结构（/data/astrbot/cmd_config.json ``agent`` 段，已脱敏）::

    {"runtime": "astrbot", "config": {
      "model": {"provider_id": "...", "fallback_provider_ids": [], "request_max_retries": 5},
      "persona": {"persona_id": "...", "safety_mode": false, ...},
      "compression": {"max_turns": -1, "trim_turns": 1, "overflow_strategy": "llm_compress",
                      "keep_recent_ratio": 0.15, "fallback_max_tokens": 128000},
      "misc": {"max_steps": 128, "tool_schema_mode": "full", "tool_call_timeout": 120},
      "subagents": {"enabled": true, "config_ids": [], "max_concurrent_agents": 3,
                    "task_timeout": 600}}}

NEXORA 化差异（显式记录）：

- ``overflow_strategy`` 默认值取 ``truncate``（AstrBot 生产为 llm_compress——
  nucleus 首版无 LLM 压缩器注入时 llm_compress 会显式退化为 truncate，
  见 agent_runner._apply_compression，不猜）；
- ``runtime`` 默认 ``nexora``（AstrBot 为 astrbot）；
- ``misc`` 段在 NEXORA 侧映射到 AgentSpec.max_steps / tool_call_timeout_s。
"""
from __future__ import annotations

import copy
from typing import Any, Dict, List, Mapping, Optional

from .agent_spec import AgentSpec

#: 默认 agent 配置段（结构照抄生产 cmd_config.json，默认值按 nucleus 首版调整）
DEFAULT_AGENT_CONFIG: Dict[str, Any] = {
    "runtime": "nexora",
    "config": {
        "model": {
            "provider_id": "",
            "fallback_provider_ids": [],
            "request_max_retries": 5,
        },
        "persona": {
            "persona_id": "",
            "safety_mode": False,
            "safety_mode_strategy": "system_prompt",
            "tools": None,
            "skills": None,
        },
        "compression": {
            "max_turns": -1,
            "trim_turns": 1,
            "overflow_strategy": "truncate",   # nucleus 首版默认（见模块 docstring）
            "keep_recent_ratio": 0.15,
            "fallback_max_tokens": 128000,
        },
        "misc": {
            "max_steps": 128,
            "tool_schema_mode": "full",
            "tool_call_timeout": 120.0,
        },
        "subagents": {
            "enabled": False,                   # nucleus 首版不做 subagents（里程碑后置）
            "config_ids": [],
            "max_concurrent_agents": 3,
            "task_timeout": 600,
        },
    },
}

#: 已知配置段（normalize 时逐段深合并；未知段原样保留）
KNOWN_SECTIONS = ("model", "persona", "compression", "misc", "subagents")


def _deep_merge(base: Dict[str, Any], override: Mapping[str, Any]) -> Dict[str, Any]:
    """递归合并：override 覆盖 base 同名键，dict 递归、其余类型直接替换。"""
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, Mapping) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def normalize_agent_config(config: Optional[Mapping[str, Any]], *,
                           delegated: bool = False) -> Dict[str, Any]:
    """agent 配置归一：runtime 选择 + 默认值深合并 + delegated 变体。

    对齐 AstrBot ``AgentRuntime.normalize_config(config, delegated)``：
    - ``runtime``：第三方运行时名（astrbot/dify/coze/...），默认 nexora；
    - ``config``：五段结构逐段与 DEFAULT_AGENT_CONFIG 深合并；
    - ``delegated=True``：委派会话变体（AstrBot delegated session 语义占位，
      首版只打标不执行差异行为）；
    - 未知顶层键原样保留（前向兼容）。
    """
    raw: Dict[str, Any] = dict(config or {})
    runtime = str(raw.get("runtime") or DEFAULT_AGENT_CONFIG["runtime"])
    merged_cfg = copy.deepcopy(DEFAULT_AGENT_CONFIG["config"])
    raw_cfg = dict(raw.get("config") or {})
    for section in KNOWN_SECTIONS:
        if section in raw_cfg:
            merged_cfg[section] = _deep_merge(merged_cfg.get(section, {}), raw_cfg[section])
    # 未知段保留（如未来 persona 扩展段）
    for section, value in raw_cfg.items():
        if section not in KNOWN_SECTIONS:
            merged_cfg[section] = copy.deepcopy(value)
    out: Dict[str, Any] = {"runtime": runtime, "config": merged_cfg}
    if delegated:
        out["delegated"] = True
    for key, value in raw.items():
        if key not in ("runtime", "config"):
            out[key] = copy.deepcopy(value)
    return out


def spec_from_config(name: str, config: Optional[Mapping[str, Any]],
                     *, instructions: str = "") -> AgentSpec:
    """agent 配置段 → AgentSpec（misc/compression/subagents/model 映射）。

    persona_id 从 config.persona.persona_id 取；instructions 缺省为空
    （persona system_prompt 组装属后续里程碑，首版显式留空不猜）。
    """
    normalized = normalize_agent_config(config)
    cfg = normalized.get("config") or {}
    misc = dict(cfg.get("misc") or {})
    persona = dict(cfg.get("persona") or {})
    try:
        max_steps = int(misc.get("max_steps", 128))
    except (TypeError, ValueError):
        max_steps = 128
    try:
        tool_timeout = float(misc.get("tool_call_timeout", 120.0))
    except (TypeError, ValueError):
        tool_timeout = 120.0
    compression = dict(cfg.get("compression") or {})
    # 首版压缩只认 nucleus 可执行的键（max_messages 触发阈值 nucleus 侧新增）
    compression_cfg: Dict[str, Any] = {
        "overflow_strategy": str(compression.get("overflow_strategy") or "truncate"),
        "keep_recent_ratio": compression.get("keep_recent_ratio", 0.15),
    }
    if "max_messages" in compression:
        try:
            compression_cfg["max_messages"] = int(compression["max_messages"])
        except (TypeError, ValueError):
            pass
    return AgentSpec(
        name=str(name),
        instructions=instructions,
        tools=(),
        model=dict(cfg.get("model") or {}),
        persona_id=str(persona.get("persona_id") or ""),
        max_steps=max_steps,
        tool_call_timeout_s=tool_timeout,
        compression=compression_cfg,
        subagents=dict(cfg.get("subagents") or {}),
    )


__all__ = ["DEFAULT_AGENT_CONFIG", "KNOWN_SECTIONS", "normalize_agent_config",
           "spec_from_config"]