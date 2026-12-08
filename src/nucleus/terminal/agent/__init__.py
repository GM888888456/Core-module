# -*- coding: utf-8 -*-
"""nucleus.terminal.agent —— AstrBot 式 agent 集成层（规格 20261208）。

三层模型（对齐 AstrBot core/agent，契约照其骨架、类型用 NEXORA 原生）：

- **声明层** ``agent_spec``：AgentSpec / AgentRunHooks / @register_agent 注册表；
- **契约层** ``agent_runtime``：AgentInput / AgentTurn（可回放事件日志）/
  AgentSession（串行执行链）/ AgentRuntime（宿主集成边界）；
- **执行层** ``agent_runner``：ToolLoopAgentRunner（LLM 工具循环）+
  NexoraAgentRuntime（首版 = 契约 + 工具循环）。

外围：``agent_toolset``（三格式 schema 导出）、``mcp_client``（MCP 接入 +
安全基线）、``agent_hub``（门面：裁决路由 + 事件发布 + 插件工具桥）、
``config``（agent 配置段归一）。

纪律：纯标准库、无网络硬依赖、不 import AstrBot（桩由 plugin_system.AstrBotShim
提供）；装配失败不炸 runtime（runtime.py 降级惰性）。
"""
from __future__ import annotations

from .agent_hub import AgentHub
from .agent_runner import (
    ERROR_KIND_MAX_STEPS,
    NexoraAgentRuntime,
    NexoraAgentSession,
    RunnerError,
    RunnerState,
    ToolLoopAgentRunner,
)
from .agent_runtime import (
    TURN_EVENT_TYPES,
    AgentInput,
    AgentRuntime,
    AgentSession,
    AgentTurn,
    AgentTurnEvent,
    SessionState,
    TurnResult,
    TurnStatus,
)
from .agent_spec import (
    AGENT_SPEC_VERSION,
    AgentRunHooks,
    AgentSpec,
    clear_registered_agents,
    get_registered_agent,
    register_agent,
    registered_agents,
    unregister_agent,
)
from .agent_toolset import ToolSetAdapter, synthesize_schema
from .config import DEFAULT_AGENT_CONFIG, normalize_agent_config, spec_from_config
from .mcp_client import (
    MCP_STDIO_ALLOWLIST,
    MCP_STDIO_DENYLIST,
    MCPServerConfig,
    MCPServerError,
    MCPClientManager,
    StdioMCPClient,
    mcp_tool_name,
    validate_stdio_command,
)

__all__ = [
    # 声明层
    "AGENT_SPEC_VERSION", "AgentSpec", "AgentRunHooks", "register_agent",
    "get_registered_agent", "registered_agents", "unregister_agent",
    "clear_registered_agents",
    # 契约层
    "TURN_EVENT_TYPES", "TurnStatus", "SessionState", "AgentInput",
    "AgentTurnEvent", "TurnResult", "AgentTurn", "AgentSession", "AgentRuntime",
    # 执行层
    "RunnerState", "RunnerError", "ToolLoopAgentRunner", "NexoraAgentRuntime",
    "NexoraAgentSession", "ERROR_KIND_MAX_STEPS",
    # 工具适配
    "ToolSetAdapter", "synthesize_schema",
    # MCP
    "MCP_STDIO_ALLOWLIST", "MCP_STDIO_DENYLIST", "MCPServerConfig",
    "MCPServerError", "MCPClientManager", "StdioMCPClient",
    "mcp_tool_name", "validate_stdio_command",
    # 门面与配置
    "AgentHub", "DEFAULT_AGENT_CONFIG", "normalize_agent_config", "spec_from_config",
]