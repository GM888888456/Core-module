# -*- coding: utf-8 -*-
"""Agent 声明层（对齐 AstrBot core/agent/agent.py + register_agent 装饰器语义）。

AstrBot 事实结构（参照 /tmp/astrbot-recon/AstrBot/astrbot）：

- ``Agent`` dataclass（core/agent/agent.py，15 行）：name / instructions /
  tools / run_hooks / begin_dialogs；
- ``@register_agent``（core/star/register/star_handler.py:746）把被装饰函数
  包装成 HandoffTool 挂进全局 llm_tools，返回 ``RegisteringAgent``——其
  ``.llm_tool()`` 方法把工具追加到该 agent 的 tools（agent 间可经 handoff
  工具互相移交）。

NEXORA 化：声明是**纯数据**（可存储/版本对账/回放，与 ToolSpec 同风格），
``AgentSpec.with_tool()`` 对应 ``RegisteringAgent.llm_tool()`` 的不可变变体；
``@register_agent`` 注册表对应 AgentHub.register_spec 的模块级等价物
（插件热重载清理用 unregister_agent，仿 unregister_platform_adapters_by_module）。

纪律：本模块零依赖（纯 stdlib + 无 IO），不 import AstrBot。
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Dict, List, Optional

#: 声明版本号（审计/回放对账，仿 POLICY_VERSION/AGENT 规格版本惯例）
AGENT_SPEC_VERSION = "nexora-agent-spec-v1"


# ---------------------------------------------------------------------------
# 运行钩子
# ---------------------------------------------------------------------------


@dataclass
class AgentRunHooks:
    """运行钩子。对齐 AstrBot BaseAgentRunHooks +
    register_on_agent_begin/on_agent_done/on_llm_request/on_llm_response/
    on_using_llm_tool 全局钩子。

    约定（best-effort：钩子异常不崩工具循环，由调用方吞掉并记录）：

    - ``on_begin(spec, turn)``          → None
    - ``on_done(spec, turn_result)``    → None
    - ``on_llm_request(messages)``      → None
    - ``on_llm_response(response)``     → None
    - ``on_tool_call(spec, tool_name, args, result)`` → None
    """

    on_begin: Optional[Callable[..., Any]] = None
    on_done: Optional[Callable[..., Any]] = None
    on_llm_request: Optional[Callable[..., Any]] = None
    on_llm_response: Optional[Callable[..., Any]] = None
    on_tool_call: Optional[Callable[..., Any]] = None


# ---------------------------------------------------------------------------
# AgentSpec（声明）
# ---------------------------------------------------------------------------


@dataclass
class AgentSpec:
    """Agent 声明。对齐 AstrBot Agent(name/instructions/tools/run_hooks)
    + register_agent 装饰器语义；纯数据，供存储/版本对账/回放。

    字段与 AstrBot 生产 cmd_config.json ``agent.config`` 段的对应关系见
    reports/astrbot-agent-integration-spec-20261208.md §2.4 映射表。
    """

    name: str
    instructions: str = ""                 # 系统指令（persona system_prompt 同位）
    tools: tuple = ()                      # ToolRegistry 工具名（空 = 全部工具，见 AgentHub.toolset_for）
    model: Dict[str, Any] = field(default_factory=dict)
    #   {"provider_id": str, "fallback_provider_ids": [], "request_max_retries": 5}
    persona_id: str = ""                   # 关联 terminal/persona_models
    max_steps: int = 128                   # 工具循环上限（AstrBot misc.max_steps 同位）
    tool_call_timeout_s: float = 120.0     # AstrBot misc.tool_call_timeout 同位
    compression: Dict[str, Any] = field(default_factory=dict)
    #   {"overflow_strategy": "llm_compress"|"truncate", "keep_recent_ratio": 0.15,
    #    "max_messages": 0(>0 才触发压缩，首版无分词器，按消息条数触发)}
    subagents: Dict[str, Any] = field(default_factory=dict)
    #   {"enabled": bool, "max_concurrent_agents": 3, "task_timeout": 600}
    run_hooks: Optional[AgentRunHooks] = None
    version: str = AGENT_SPEC_VERSION

    def to_manifest(self) -> Dict[str, Any]:
        """清单导出（与 ToolSpec.to_manifest 同风格；钩子不可序列化，不落）。"""
        return {
            "name": self.name,
            "instructions": self.instructions,
            "tools": list(self.tools),
            "model": dict(self.model),
            "persona_id": self.persona_id,
            "max_steps": self.max_steps,
            "tool_call_timeout_s": self.tool_call_timeout_s,
            "compression": dict(self.compression),
            "subagents": dict(self.subagents),
            "version": self.version,
        }

    @classmethod
    def from_manifest(cls, d: Dict[str, Any]) -> "AgentSpec":
        """清单回读（run_hooks 不还原——可调用对象不可序列化，首版约定）。"""
        data = dict(d or {})
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        kwargs = {k: v for k, v in data.items() if k in known}
        if "tools" in kwargs and not isinstance(kwargs["tools"], tuple):
            kwargs["tools"] = tuple(kwargs["tools"] or ())
        return cls(**kwargs)

    def with_tool(self, tool_name: str) -> "AgentSpec":
        """追加一个工具名，返回新声明（AstrBot RegisteringAgent.llm_tool()
        的不可变变体——原声明不变，便于回放对账）。"""
        name = str(tool_name or "").strip()
        if not name or name in self.tools:
            return self
        return replace(self, tools=self.tools + (name,))


# ---------------------------------------------------------------------------
# 注册表（@register_agent 风格；模块级，仿 AstrBot 全局 llm_tools 注册面）
# ---------------------------------------------------------------------------

_REGISTRY: Dict[str, AgentSpec] = {}


def register_agent(
    name: str = "",
    instructions: str = "",
    tools: Optional[List[str]] = None,
    **kwargs: Any,
) -> Callable[[Any], AgentSpec]:
    """``@register_agent`` 风格注册装饰器（对齐 AstrBot register_agent）。

    用法::

        @register_agent(name="demo", instructions="...", tools=("search",))
        def demo_agent():  # 可选工厂（会话级对象构造），也允许直接装饰 AgentSpec
            ...

    - 被装饰对象是 ``AgentSpec`` → 原样注册；
    - 被装饰对象是可调用对象 → 构造同名 AgentSpec 注册（工厂存
      ``registered_agent_factory(name)``，首版不执行）；
    - 重复注册同名 → 覆盖（插件热重载语义）；返回被装饰对象本身/声明。
    """
    def decorator(target: Any) -> AgentSpec:
        spec_name = name or getattr(target, "__name__", "") or ""
        if not spec_name:
            raise ValueError("register_agent: name required (参数或函数名)")
        if isinstance(target, AgentSpec):
            spec = target if target.name else replace(target, name=spec_name)
        elif callable(target):
            known = set(AgentSpec.__dataclass_fields__)  # type: ignore[attr-defined]
            spec = AgentSpec(name=spec_name, instructions=instructions,
                             tools=tuple(tools or ()),
                             **{k: v for k, v in kwargs.items() if k in known})
        else:
            raise TypeError("register_agent: 只接受 AgentSpec 或 callable，得到 %r" % type(target).__name__)
        _REGISTRY[spec.name] = spec
        return spec

    return decorator


def get_registered_agent(name: str) -> Optional[AgentSpec]:
    """按名查询已注册声明；不存在返回 None。"""
    return _REGISTRY.get(str(name))


def registered_agents() -> List[AgentSpec]:
    """全部已注册声明（按名排序，快照语义）。"""
    return [_REGISTRY[k] for k in sorted(_REGISTRY)]


def unregister_agent(name: str) -> bool:
    """注销（插件热重载清理；仿 unregister_platform_adapters_by_module）。"""
    return _REGISTRY.pop(str(name), None) is not None


def clear_registered_agents() -> int:
    """清空注册表（测试隔离用），返回清除数量。"""
    n = len(_REGISTRY)
    _REGISTRY.clear()
    return n


__all__ = [
    "AGENT_SPEC_VERSION", "AgentSpec", "AgentRunHooks", "register_agent",
    "get_registered_agent", "registered_agents", "unregister_agent",
    "clear_registered_agents",
]