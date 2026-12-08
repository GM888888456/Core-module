# -*- coding: utf-8 -*-
"""tool_registry 测试：注册/列举/清单、命令字典批量适配、带超时与错误分类的
执行器、动作库指引。

断言基于 src/nucleus/terminal/tool_registry.py 真实 API。
"""
import pytest

from nucleus.terminal import tool_registry as tr


class TestRegistry:
    def test_register_get_list_manifest(self):
        registry = tr.ToolRegistry()
        spec = registry.register(tr.ToolSpec(
            name="weather", description="查天气",
            parameters={"city": "城市名"}, tags=("info",), timeout_s=5.0))
        assert registry.get("weather") is spec
        assert registry.get("nope") is None
        assert [t.name for t in registry.list()] == ["weather"]
        assert [t.name for t in registry.list(tag="info")] == ["weather"]
        assert registry.list(tag="nope") == []
        manifest = registry.manifest()
        assert manifest == [{
            "name": "weather", "description": "查天气",
            "parameters": {"city": "城市名"}, "tags": ["info"], "timeout_s": 5.0,
        }]

    def test_register_requires_name(self):
        registry = tr.ToolRegistry()
        with pytest.raises(ValueError):
            registry.register(tr.ToolSpec(name=""))

    def test_unregister(self):
        registry = tr.ToolRegistry()
        registry.register(tr.ToolSpec(name="x"))
        registry.unregister("x")
        registry.unregister("never-existed")   # 幂等，不报错
        assert registry.get("x") is None

    def test_register_commands_adapts_command_dict(self):
        registry = tr.ToolRegistry()

        async def handle_draw(event_view, **args):
            return "画图"

        def handle_status(event_view, **args):
            return "正常"

        count = registry.register_commands({
            "/draw": handle_draw,
            "/status": handle_status,
            "/null": None,                      # 非 callable 跳过
            "": handle_status,                  # 空名跳过
        })
        assert count == 2
        draw = registry.get("draw")             # 前导斜杠剥掉
        assert draw is not None and draw.async_mode is True
        status = registry.get("status")
        assert status.async_mode is False
        assert draw.tags == ("command",)


class TestExecutor:
    def test_async_handler_success(self, run_async):
        registry = tr.ToolRegistry()

        async def handler(event_view, **args):
            return "回复：%s" % args.get("q", "")

        registry.register(tr.ToolSpec(name="ask", handler=handler))
        executor = tr.ToolExecutor(registry)
        result = run_async(executor.execute("ask", {"message": "x"}, q="你好"))
        assert result.ok is True
        assert result.output == "回复：你好"
        assert result.tool == "ask"
        d = result.to_dict()
        assert d["ok"] is True and d["output"] == "回复：你好"

    def test_sync_handler_runs_in_thread(self, run_async):
        registry = tr.ToolRegistry()
        registry.register(tr.ToolSpec(
            name="sync_tool", async_mode=False,
            handler=lambda event_view, **args: "同步结果:%s" % args.get("a")))
        executor = tr.ToolExecutor(registry)
        result = run_async(executor.execute("sync_tool", {}, a=1))
        assert result.ok and result.output == "同步结果:1"

    def test_unknown_tool(self, run_async):
        executor = tr.ToolExecutor(tr.ToolRegistry())
        result = run_async(executor.execute("ghost"))
        assert result.ok is False
        assert result.error_kind == "tool_not_found"

    def test_timeout_classification(self, run_async):
        import asyncio as _asyncio
        registry = tr.ToolRegistry()

        async def slow(event_view, **args):
            await _asyncio.sleep(1.0)
            return "never"

        registry.register(tr.ToolSpec(name="slow", handler=slow, timeout_s=0.05))
        executor = tr.ToolExecutor(registry)
        result = run_async(executor.execute("slow"))
        assert result.ok is False
        assert result.error_kind == "timeout"
        assert "timeout after" in result.error

    def test_handler_error_classification(self, run_async):
        registry = tr.ToolRegistry()

        async def bad_args(event_view, **args):
            raise ValueError("invalid args: missing city")

        registry.register(tr.ToolSpec(name="bad", handler=bad_args))
        executor = tr.ToolExecutor(registry)
        result = run_async(executor.execute("bad"))
        assert result.ok is False
        assert result.error_kind == "invalid_args"
        assert "missing city" in result.error
        assert result.to_dict()["output"] is None   # 失败不吐 output

    def test_error_kinds_vocabulary(self):
        assert tr.classify_error(TimeoutError("timeout")) == "timeout"
        assert tr.classify_error(ValueError("unavailable host")) \
            == "provider_unavailable"
        assert tr.classify_error(ValueError("unsupported op")) \
            == "capability_not_supported"
        assert tr.classify_error(RuntimeError("huh")) == "unknown"


class TestActionLibraryHint:
    def test_general_rules_when_no_match(self):
        hint = tr.action_library_hint("今天天气不错")
        assert "【对话反应指南】" in hint
        assert "绝不评价对方说话方式" in hint

    def test_matched_scenario_included(self):
        import random
        hint = tr.action_library_hint("他居然吹牛说认识大人物",
                                     rng=random.Random(42))
        assert "【对话反应指南】" in hint
        assert "对方说得很离谱" in hint       # 半信半疑的 scenario
        assert "严禁" in hint

    def test_default_tool_registered(self):
        registry = tr.register_default_tools(tr.ToolRegistry())
        spec = registry.get("action_hint")
        assert spec is not None
        assert spec.async_mode is False
        assert "behavior" in spec.tags

        async def _run():
            executor = tr.ToolExecutor(registry)
            return await executor.execute(
                "action_hint", {"message_str": "他居然吹牛"})

        import asyncio
        result = asyncio.run(_run())
        assert result.ok is True
        assert "对话反应指南" in result.output