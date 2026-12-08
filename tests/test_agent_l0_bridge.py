# -*- coding: utf-8 -*-
"""L0 进程内桥端到端测试（规格 §3.3 主路径，生产 huanfang-core 形态）：

metadata.yaml + @filter.llm_tool（Amo 形态：绑定方法 (self, args: dict)）+
@filter.on_llm_request() + astrbot.api 级 @llm_tool（AstrBot 文档形态：
(event, **kwargs)）→ PluginHost discover/install/enable → tools() →
AgentHub.sync_plugin_tools → ToolRegistry → ToolExecutor 真实执行。

纪律核对：插件源码一行不改（import astrbot.api.* 桩即可加载）。
"""
import sys

import pytest

from nucleus.terminal.agent.agent_hub import AgentHub
from nucleus.terminal.event_bus import EventBus
from nucleus.terminal.plugin_system import AstrBotShim, PluginHost
from nucleus.terminal.storage import StorageEngine
from nucleus.terminal.tool_registry import ToolExecutor, ToolRegistry

_PLUGIN_MAIN = '''
from astrbot.api.event import filter
from astrbot.api import llm_tool


class L0DemoPlugin:
    def __init__(self, context):
        self.context = context
        self.seen_llm_requests = 0

    @filter.llm_tool(name="l0_echo")
    async def l0_echo(self, args: dict) -> str:
        """回显工具。args: text(可选)"""
        return "echo:%s" % (args or {}).get("text", "")

    @filter.on_llm_request()
    async def on_req(self, event, req):
        self.seen_llm_requests += 1


@llm_tool(name="l0_api_weather")
async def l0_api_weather(event, city=""):
    """天气（api 级 (event, **kwargs) 形态）。"""
    return "sunny:%s" % city


def create(context):
    return L0DemoPlugin(context)
'''

_METADATA_YAML = """name: l0demo
version: 1.0.0
author: agent018
"""


@pytest.fixture()
def _clean_shim(tmp_path):
    """桩模块进程级单例：前后清空，保证收集表不跨用例累积。"""
    for name in AstrBotShim.NAMESPACES:
        sys.modules.pop(name, None)
    plugin_dir = tmp_path / "plugins" / "l0demo"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "metadata.yaml").write_text(_METADATA_YAML, encoding="utf-8")
    (plugin_dir / "main.py").write_text(_PLUGIN_MAIN, encoding="utf-8")
    yield plugin_dir
    for name in AstrBotShim.NAMESPACES:
        sys.modules.pop(name, None)


def _host(tmp_path):
    storage = StorageEngine(tmp_path / "data")
    storage.initialize()
    return PluginHost(storage), storage


class TestL0Bridge:
    def test_plugin_loads_without_source_change(self, tmp_path, _clean_shim):
        """插件源码一行不改：metadata.yaml 发现 + 桩装饰器 import + enable。"""
        host, storage = _host(tmp_path)
        try:
            manifests = host.discover(tmp_path / "plugins")
            assert [m.plugin_id for m in manifests] == ["l0demo"]
            assert manifests[0].origin == "astrbot"   # metadata.yaml → origin 判定
            host.install("l0demo")
            info = host.enable("l0demo")
            assert info.state == "enabled"
            # 两种生产形态的工具都进了 ctx.tools
            assert set(info.context.tools) == {"l0_echo", "l0_api_weather"}
            assert info.context.tools["l0_echo"]["plugin_id"] == "l0demo"
        finally:
            host.shutdown()
            storage.close()

    def test_on_llm_request_hook_wired_to_bus(self, tmp_path, _clean_shim):
        """@filter.on_llm_request() → llm.request 总线订阅（_wire_plugin 映射）。"""
        host, storage = _host(tmp_path)
        bus = EventBus()
        host.events = bus
        try:
            host.discover(tmp_path / "plugins")
            host.install("l0demo")
            host.enable("l0demo")
            patterns = [s["pattern"] for s in bus.subscriptions()]
            assert "llm.request" in patterns   # on_llm_request → llm.request 映射
        finally:
            host.shutdown()
            storage.close()

    def test_sync_plugin_tools_to_registry_and_execute(self, tmp_path, _clean_shim, run_async):
        """L0 主路径闭环：host.tools() → sync_plugin_tools → ToolRegistry → 执行。"""
        async def scenario():
            host, storage = _host(tmp_path)
            try:
                host.discover(tmp_path / "plugins")
                host.install("l0demo")
                host.enable("l0demo")
                reg = ToolRegistry()
                hub = AgentHub(tools=reg)
                count = hub.sync_plugin_tools(host.tools())
                assert count == 2
                echo = reg.get("l0_echo")
                assert echo is not None
                assert echo.tags == ("plugin", "l0demo")     # 来源标签
                assert echo.async_mode is True
                executor = ToolExecutor(reg)
                # filter.llm_tool 形态：(self, args: dict) → 适配为 kwargs dict
                r1 = await executor.execute("l0_echo", {}, text="你好")
                # api.llm_tool 形态：(event, **kwargs) → ToolExecutor 约定直通
                r2 = await executor.execute("l0_api_weather", {}, city="北京")
                return r1, r2, hub, host, storage
            except Exception:
                host.shutdown()
                storage.close()
                raise

        r1, r2, hub, host, storage = run_async(scenario())
        try:
            assert r1.ok and r1.output == "echo:你好"
            assert r2.ok and r2.output == "sunny:北京"
        finally:
            host.shutdown()
            storage.close()

    def test_agent_toolset_exports_plugin_tools(self, tmp_path, _clean_shim):
        """同步进 ToolRegistry 的插件工具可被 agent 三格式导出（function-calling）。"""
        from nucleus.terminal.agent.agent_toolset import ToolSetAdapter

        host, storage = _host(tmp_path)
        try:
            host.discover(tmp_path / "plugins")
            host.install("l0demo")
            host.enable("l0demo")
            reg = ToolRegistry()
            hub = AgentHub(tools=reg)
            hub.sync_plugin_tools(host.tools())
            adapter = ToolSetAdapter(reg, tags=("plugin",))
            names = adapter.names()
            assert names == ["l0_api_weather", "l0_echo"]
            schemas = adapter.openai_schema()
            assert all(s["type"] == "function" for s in schemas)
            # parameters 映射缺省 → 合成最小 schema（不崩、object 根）
            for s in schemas:
                assert s["function"]["parameters"]["type"] == "object"
        finally:
            host.shutdown()
            storage.close()

    def test_disable_plugin_drops_tools_on_next_sync(self, tmp_path, _clean_shim):
        """插件停用 → tools() 消失 → 差量同步注销（agent 不再可调）。"""
        host, storage = _host(tmp_path)
        try:
            host.discover(tmp_path / "plugins")
            host.install("l0demo")
            host.enable("l0demo")
            reg = ToolRegistry()
            hub = AgentHub(tools=reg)
            hub.sync_plugin_tools(host.tools())
            assert reg.get("l0_echo") is not None
            host.disable("l0demo")
            hub.sync_plugin_tools(host.tools())   # 停用后 tools() 为空
            assert reg.get("l0_echo") is None
            assert reg.get("l0_api_weather") is None
        finally:
            host.shutdown()
            storage.close()