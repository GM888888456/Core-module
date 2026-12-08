# -*- coding: utf-8 -*-
"""agent_spec 测试：AgentSpec 声明、manifest 往返、@register_agent 注册表。

断言基于 src/nucleus/terminal/agent/agent_spec.py 真实 API。
"""
import pytest

from nucleus.terminal.agent.agent_spec import (
    AGENT_SPEC_VERSION,
    AgentRunHooks,
    AgentSpec,
    clear_registered_agents,
    get_registered_agent,
    register_agent,
    registered_agents,
    unregister_agent,
)


@pytest.fixture(autouse=True)
def _isolate_registry():
    """注册表是模块级的：每个用例前后清空，避免相互污染。"""
    clear_registered_agents()
    yield
    clear_registered_agents()


class TestAgentSpec:
    def test_defaults_match_astrbot_parity(self):
        spec = AgentSpec(name="demo")
        assert spec.version == AGENT_SPEC_VERSION
        assert spec.max_steps == 128            # AstrBot misc.max_steps 同位
        assert spec.tool_call_timeout_s == 120.0  # AstrBot misc.tool_call_timeout 同位
        assert spec.tools == () and spec.instructions == ""
        assert spec.compression == {} and spec.subagents == {}
        assert spec.run_hooks is None

    def test_manifest_roundtrip(self):
        spec = AgentSpec(
            name="demo", instructions="你是演示", tools=("search", "calc"),
            model={"provider_id": "p1", "fallback_provider_ids": ["p2"]},
            persona_id="shen", max_steps=7, tool_call_timeout_s=5.0,
            compression={"overflow_strategy": "truncate", "keep_recent_ratio": 0.2},
            subagents={"enabled": True, "max_concurrent_agents": 2},
        )
        restored = AgentSpec.from_manifest(spec.to_manifest())
        assert restored.name == "demo"
        assert restored.tools == ("search", "calc")
        assert restored.model == spec.model
        assert restored.max_steps == 7
        assert restored.tool_call_timeout_s == 5.0
        assert restored.compression == spec.compression
        assert restored.subagents == spec.subagents
        assert restored.run_hooks is None  # 钩子不可序列化：往返约定丢弃

    def test_with_tool_immutable_append(self):
        """with_tool = AstrBot RegisteringAgent.llm_tool() 的不可变变体。"""
        spec = AgentSpec(name="demo", tools=("a",))
        spec2 = spec.with_tool("b")
        assert spec2.tools == ("a", "b")
        assert spec.tools == ("a",)          # 原声明不变（回放对账）
        assert spec.with_tool("b").tools == ("a", "b")  # 幂等
        assert spec.with_tool("").tools == ("a",)        # 空名忽略

    def test_hooks_dataclass(self):
        hooks = AgentRunHooks(on_begin=lambda *a: None, on_done=lambda *a: None)
        assert hooks.on_begin is not None and hooks.on_tool_call is None


class TestRegisterAgent:
    def test_decorator_on_callable_builds_spec(self):
        @register_agent(name="demo", instructions="指令", tools=("search",), max_steps=3)
        def demo_factory():
            return "session-object"

        spec = get_registered_agent("demo")
        assert spec is not None
        assert spec.instructions == "指令"
        assert spec.tools == ("search",)
        assert spec.max_steps == 3

    def test_decorator_name_falls_back_to_function_name(self):
        @register_agent()
        def auto_named():
            pass

        assert get_registered_agent("auto_named") is not None

    def test_decorator_on_spec_registers_as_is(self):
        spec = AgentSpec(name="direct", instructions="x")

        registered = register_agent(name="direct")(spec)
        assert registered is spec
        assert get_registered_agent("direct") is spec

    def test_reregister_overwrites(self):
        register_agent(name="dup")(AgentSpec(name="dup", instructions="v1"))
        register_agent(name="dup")(AgentSpec(name="dup", instructions="v2"))
        assert get_registered_agent("dup").instructions == "v2"
        assert len(registered_agents()) == 1

    def test_unregister_and_listing_sorted(self):
        register_agent(name="b")(AgentSpec(name="b"))
        register_agent(name="a")(AgentSpec(name="a"))
        assert [s.name for s in registered_agents()] == ["a", "b"]
        assert unregister_agent("b") is True
        assert unregister_agent("never") is False
        assert get_registered_agent("b") is None

    def test_unknown_kwargs_ignored_on_callable_form(self):
        """kwargs 只收 AgentSpec 已知字段（装饰器元数据宽容）。"""
        register_agent(name="k", instructions="i", unknown_meta="x")(
            lambda: None)
        assert get_registered_agent("k").instructions == "i"

    def test_rejects_non_spec_non_callable(self):
        with pytest.raises(TypeError):
            register_agent(name="bad")(42)