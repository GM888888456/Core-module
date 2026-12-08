# -*- coding: utf-8 -*-
"""AstrBotShim llm_tool/agent 桩测试：装饰器形态、收集语义、
sys.modules.setdefault 不覆盖真实 AstrBot。

断言基于 src/nucleus/terminal/plugin_system.py AstrBotShim 真实 API。
"""
import sys
import types

import pytest

from nucleus.terminal.plugin_system import AstrBotShim


@pytest.fixture(autouse=True)
def _clean_shim_modules():
    """桩模块是进程级单例（sys.modules）：每个用例前后清空注入的桩命名空间，
    保证收集表（filter/llm_tool/agent registry）跨用例不累积。"""
    for name in AstrBotShim.NAMESPACES:
        sys.modules.pop(name, None)
    AstrBotShim.install()
    yield
    for name in AstrBotShim.NAMESPACES:
        sys.modules.pop(name, None)


class TestLlmToolStub:
    def test_collected_via_module_attribute(self):
        api_mod = sys.modules["astrbot.api"]
        llm_tool = api_mod.llm_tool

        @llm_tool
        async def get_weather(event, location: str):
            """获取天气信息。

            Args:
                location(string): 地点
            """

        collected = AstrBotShim.collected_llm_tools()
        assert len(collected) == 1
        entry = collected[0]
        assert entry["fn"] is get_weather      # 返回原函数（装饰不包装）
        assert entry["name"] == "get_weather"  # name 缺省 → 函数名
        assert "获取天气信息" in entry["description"]

    def test_named_decorator_form(self):
        api_mod = sys.modules["astrbot.api"]

        @api_mod.llm_tool(name="get_weather_v2")
        def tool_fn(event, location: str):
            pass

        collected = AstrBotShim.collected_llm_tools()
        assert collected[-1]["name"] == "get_weather_v2"
        assert collected[-1]["fn"] is tool_fn

    def test_kwargs_meta_recorded(self):
        api_mod = sys.modules["astrbot.api"]

        @api_mod.llm_tool("t", priority=5)
        def fn(event):
            pass

        assert AstrBotShim.collected_llm_tools()[-1]["meta"] == {"priority": 5}

    def test_bare_decorator_form(self):
        """@llm_tool 无参直接装饰（函数作为第一参）：收集且返回原函数。"""
        api_mod = sys.modules["astrbot.api"]

        @api_mod.llm_tool
        async def bare_tool(event):
            """裸装饰工具。"""

        collected = AstrBotShim.collected_llm_tools()
        assert collected[-1]["fn"] is bare_tool
        assert collected[-1]["name"] == "bare_tool"
        assert collected[-1]["description"] == "裸装饰工具。"

    def test_filter_llm_tool_collected_with_source_tag(self):
        """@filter.llm_tool（Amo huanfang-core 形态）：进同一收集表，source=filter。"""
        event_mod = sys.modules["astrbot.api.event"]

        @event_mod.filter.llm_tool(name="huanfang_recall_memory")
        async def recall(self, args: dict) -> str:
            """回忆记忆。"""

        collected = AstrBotShim.collected_llm_tools()
        assert collected[-1]["name"] == "huanfang_recall_memory"
        assert collected[-1]["source"] == "filter"
        # api 级形态 source=api（桥接适配按 source 区分形状）
        api_mod = sys.modules["astrbot.api"]

        @api_mod.llm_tool(name="api_tool")
        async def api_tool(event, q=""):
            pass

        assert AstrBotShim.collected_llm_tools()[-1]["source"] == "api"

    def test_on_llm_request_hook_decorator_exists(self):
        """@filter.on_llm_request()（生产插件钩子形态）可装饰。"""
        event_mod = sys.modules["astrbot.api.event"]

        @event_mod.filter.on_llm_request()
        async def hook(event, req):
            pass

        collected = AstrBotShim.collected_filters()
        assert any(e.get("event_type") == "on_llm_request" for e in collected)
        # 总线类型映射（PluginHost._astrbot_event_to_bus_type 同口径）
        from nucleus.terminal.plugin_system import PluginHost
        assert PluginHost._astrbot_event_to_bus_type("on_llm_request") == "llm.request"
        assert PluginHost._astrbot_event_to_bus_type("on_llm_response") == "llm.response"
        assert PluginHost._astrbot_event_to_bus_type("on_using_llm_tool") == "tool.use"
        assert PluginHost._astrbot_event_to_bus_type("on_llm_tool_respond") == "tool.result"


class TestAgentStub:
    def test_decorator_collects_agent_and_returns_registering_stub(self):
        api_mod = sys.modules["astrbot.api"]

        async def _demo_fn(event):
            pass

        demo_agent = api_mod.agent("demo", "你是演示 agent", tools=["search"])(_demo_fn)

        collected = AstrBotShim.collected_agents()
        assert len(collected) == 1
        entry = collected[0]
        assert entry["fn"] is _demo_fn           # 收集的是原函数
        assert entry["name"] == "demo"
        assert entry["instruction"] == "你是演示 agent"
        assert entry["tools"] == ["search"]
        # 装饰器返回 RegisteringAgent 桩（AstrBot 同形），非原函数
        assert hasattr(demo_agent, "llm_tool")

    def test_registering_agent_llm_tool_appends(self):
        """RegisteringAgent 桩：.llm_tool() 追加工具（AstrBot 同形）。"""
        api_mod = sys.modules["astrbot.api"]

        @api_mod.agent("demo2", "指令")
        async def demo2(event):
            pass

        demo2.llm_tool("extra_tool")
        entry = AstrBotShim.collected_agents()[-1]
        assert entry["tools"] == ["extra_tool"]

    def test_agent_name_falls_back_to_function_name(self):
        api_mod = sys.modules["astrbot.api"]

        @api_mod.agent()
        async def auto_agent(event):
            pass

        assert AstrBotShim.collected_agents()[-1]["name"] == "auto_agent"

    def test_agent_bare_decorator_form(self):
        """@agent 无参直接装饰：函数名兜底 + 返回 RegisteringAgent 桩。"""
        api_mod = sys.modules["astrbot.api"]

        async def _bare_fn(event):
            pass

        stub = api_mod.agent(_bare_fn)
        entry = AstrBotShim.collected_agents()[-1]
        assert entry["fn"] is _bare_fn
        assert entry["name"] == "_bare_fn"
        assert hasattr(stub, "llm_tool")


class TestNamespaceShape:
    def test_agents_namespace_type_stubs_exist(self):
        """astrbot.api.agents：agent 运行时类型族导入形状（api/agents.py 同位）。"""
        agents_mod = sys.modules["astrbot.api.agents"]
        for type_name in ("AgentRuntime", "AgentSession", "AgentTurn", "AgentInput"):
            assert hasattr(agents_mod, type_name), type_name

    def test_function_tool_toolset_shape_stubs(self):
        api_mod = sys.modules["astrbot.api"]
        ft = api_mod.FunctionTool(name="t", description="d", parameters={"a": "b"})
        assert ft.name == "t" and ft.parameters == {"a": "b"}
        ts = api_mod.ToolSet([ft])
        assert ts.tools == [ft]

    def test_setdefault_does_not_override_real_astrbot(self):
        """真实 AstrBot 在场（sys.modules 已有模块）→ 桩不覆盖。"""
        # 清掉桩注入，伪造「真实 astrbot.api」在场
        for name in AstrBotShim.NAMESPACES:
            sys.modules.pop(name, None)
        real_mod = types.ModuleType("astrbot.api")
        real_mod.llm_tool = "REAL-LLM-TOOL"   # 真实模块的标记
        sys.modules["astrbot.api"] = real_mod
        try:
            AstrBotShim.install()
            # sys.modules 里的仍是真实模块（setdefault 语义）
            assert sys.modules["astrbot.api"] is real_mod
            assert real_mod.llm_tool == "REAL-LLM-TOOL"
            # collected_* 读真实注册面：真实装饰器无 .registry → 空表（与
            # collected_filters 对真实模块的行为一致，不崩）
            assert AstrBotShim.collected_llm_tools() == []
            assert AstrBotShim.collected_agents() == []
        finally:
            sys.modules.pop("astrbot.api", None)

    def test_existing_filters_still_work(self):
        """回归：filter 装饰器收集不受本次扩展影响。"""
        event_mod = sys.modules["astrbot.api.event"]

        @event_mod.filter.message_received
        async def handler(event):
            pass

        collected = AstrBotShim.collected_filters()
        assert any(e.get("event_type") == "message_received" for e in collected)