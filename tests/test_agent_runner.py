# -*- coding: utf-8 -*-
"""ToolLoopAgentRunner 测试：mock LLM 多步工具循环 → 最终回复、max_steps、
状态机、钩子、压缩、steer、错误分类、NexoraAgentRuntime 会话（经
ProviderRouter 路由路径）。

断言基于 src/nucleus/terminal/agent/agent_runner.py 真实 API。
"""
from types import SimpleNamespace

import pytest

from nucleus.terminal.agent.agent_runner import (
    ERROR_KIND_MAX_STEPS,
    NexoraAgentRuntime,
    NexoraAgentSession,
    RunnerError,
    RunnerState,
    ToolLoopAgentRunner,
)
from nucleus.terminal.agent.agent_runtime import AgentInput, TurnStatus
from nucleus.terminal.agent.agent_spec import AgentSpec, AgentRunHooks
from nucleus.terminal.agent.agent_toolset import ToolSetAdapter
from nucleus.terminal.model_router import ProviderRouter
from nucleus.terminal.tool_registry import ToolRegistry, ToolSpec


class FakeBus:
    """EventBus 替身：记录 publish（避免异步分发时序依赖）。"""

    def __init__(self):
        self.events = []

    def publish(self, event_type, payload=None, **kwargs):
        self.events.append((event_type, payload or {}))

    def types(self):
        return [t for t, _ in self.events]


def _registry():
    reg = ToolRegistry()

    async def weather(event_view=None, city=""):
        return "晴，25度（%s）" % city

    reg.register(ToolSpec(name="weather", description="查天气",
                          parameters={"city": "城市名"}, handler=weather))
    return reg


def _llm_script(*responses):
    """构造 llm_call：按调用次序回放响应，超出后重复最后一个。"""
    state = {"n": 0}

    async def llm_call(messages, schemas):
        idx = min(state["n"], len(responses) - 1)
        state["n"] += 1
        return responses[idx]

    return llm_call


def _runner(*responses, spec=None, bus=None, registry=None, **kwargs):
    reg = registry or _registry()
    spec = spec or AgentSpec(name="t", instructions="你是测试 agent")
    adapter = ToolSetAdapter(reg, names=tuple(spec.tools) if spec.tools else None)
    runner = ToolLoopAgentRunner(spec=spec, tools=adapter, llm_call=_llm_script(*responses),
                                 events=bus, **kwargs)
    return runner


class TestToolLoop:
    def test_multi_step_tool_calls_then_final_reply(self, run_async):
        """核心路径：多步工具调用 → 最终回复（mock LLM）。"""
        async def scenario():
            bus = FakeBus()
            runner = _runner(
                # 第 1 步：两个工具调用；第 2 步：最终回复
                {
                    "content": "",
                    "tool_calls": [
                        {"name": "weather", "arguments": {"city": "北京"}, "id": "c1"},
                        {"name": "weather", "arguments": "{\"city\": \"上海\"}", "id": "c2"},
                    ],
                },
                {"content": "北京晴，上海晴。", "usage": {"total_tokens": 99}},
                bus=bus,
            )
            await runner.reset({"message_str": "两地天气"})
            steps = [s async for s in runner.step_until_done()]
            return runner, steps, bus

        runner, steps, bus = run_async(scenario())
        assert runner.state == RunnerState.DONE
        assert runner.done()
        final = runner.get_final_response()
        assert final["content"] == "北京晴，上海晴。"
        assert final["usage"] == {"total_tokens": 99}
        assert [s["type"] for s in steps] == ["tool_steps", "final"]
        # 两个工具都执行了（c2 的 arguments 是 JSON 字符串 → 解析后调用）
        tool_results = [s for s in steps if s["type"] == "tool_steps"][0]["results"]
        assert [r["tool"] for r in tool_results] == ["weather", "weather"]
        assert all(r["ok"] for r in tool_results)
        # 总线事件与 plugin_system._astrbot_event_to_bus_type 命名对齐
        assert "llm.request" in bus.types() and "llm.response" in bus.types()
        assert bus.types().count("tool.use") == 2 and bus.types().count("tool.result") == 2

    def test_tool_result_fed_back_into_messages(self, run_async):
        """工具结果回灌对话：下一轮 LLM 请求可见 tool 消息。"""
        async def scenario():
            seen_messages = []

            async def llm_call(messages, schemas):
                seen_messages.append([m["role"] for m in messages])
                if len(seen_messages) == 1:
                    return {"content": "", "tool_calls": [
                        {"name": "weather", "arguments": {"city": "广州"}, "id": "c1"}]}
                return {"content": "done"}

            reg = _registry()
            runner = ToolLoopAgentRunner(spec=AgentSpec(name="t", instructions="你是测试"),
                                         tools=ToolSetAdapter(reg), llm_call=llm_call)
            await runner.reset({"message_str": "广州天气"})
            async for _ in runner.step_until_done():
                pass
            return seen_messages

        seen = run_async(scenario())
        assert seen[0] == ["system", "user"]
        assert seen[1] == ["system", "user", "assistant", "tool"]

    def test_tool_not_found_rejected_but_loop_continues(self, run_async):
        """工具不存在 → tool.rejected（不崩循环），LLM 继续收尾。"""
        async def scenario():
            bus = FakeBus()
            runner = _runner(
                {"content": "", "tool_calls": [{"name": "ghost", "arguments": {}, "id": "c1"}]},
                {"content": "抱歉查不到。"},
                bus=bus,
            )
            await runner.reset({"message_str": "x"})
            async for _ in runner.step_until_done():
                pass
            return runner, bus

        runner, bus = run_async(scenario())
        assert runner.state == RunnerState.DONE
        # tool.rejected 以 tool.result 总线事件（带 error_kind）落账
        assert any(t == "tool.result" and p.get("error_kind") == "tool_not_found"
                   for t, p in bus.events)
        assert runner.get_final_response()["content"] == "抱歉查不到。"

    def test_invalid_tool_arguments_rejected(self, run_async):
        async def scenario():
            runner = _runner(
                {"content": "", "tool_calls": [{"name": "weather", "arguments": "not-json", "id": "c1"}]},
                {"content": "fallback"},
            )
            await runner.reset({"message_str": "x"})
            async for _ in runner.step_until_done():
                pass
            return runner

        runner = run_async(scenario())
        assert runner.state == RunnerState.DONE
        tool_msgs = [m for m in runner._messages if m["role"] == "tool"]
        assert tool_msgs and "invalid_args" in tool_msgs[0]["content"]


class TestStateMachineAndLimits:
    def test_step_before_reset_raises(self, run_async):
        async def scenario():
            runner = _runner({"content": "hi"})
            with pytest.raises(RunnerError):
                async for _ in runner.step():
                    pass

        run_async(scenario())

    def test_max_steps_exceeded(self, run_async):
        """步数触顶 → ERROR + ERROR_KIND_MAX_STEPS（显式扩展口径）。"""
        async def scenario():
            bus = FakeBus()
            # LLM 永远要调工具 → 循环不收敛
            async def endless(messages, schemas):
                return {"content": "", "tool_calls": [
                    {"name": "weather", "arguments": {"city": "x"}, "id": "c"}]}

            spec = AgentSpec(name="t", max_steps=3)
            runner = ToolLoopAgentRunner(spec=spec, tools=ToolSetAdapter(_registry()),
                                         llm_call=endless, events=bus)
            await runner.reset({"message_str": "x"})
            with pytest.raises(RunnerError) as ei:
                async for _ in runner.step_until_done():
                    pass
            return runner, ei.value, bus

        runner, err, bus = run_async(scenario())
        assert runner.state == RunnerState.ERROR
        assert err.kind == ERROR_KIND_MAX_STEPS
        # 步数触顶以 agent.turn.error 总线事件落账（turn 事件名 max_steps.exceeded）
        assert "agent.turn.error" in bus.types()

    def test_llm_failure_transitions_to_error_with_classification(self, run_async):
        async def scenario():
            async def broken(messages, schemas):
                raise ConnectionError("connection refused to 503 upstream")

            runner = ToolLoopAgentRunner(spec=AgentSpec(name="t"),
                                         tools=ToolSetAdapter(_registry()), llm_call=broken)
            await runner.reset({"message_str": "x"})
            try:
                async for _ in runner.step_until_done():
                    pass
            except RunnerError as exc:
                return runner, exc
            raise AssertionError("should raise")

        runner, exc = run_async(scenario())
        assert runner.state == RunnerState.ERROR
        assert exc.kind == "provider_unavailable"   # classify_error 口径
        assert runner.last_error is exc

    def test_reset_reopens_from_done(self, run_async):
        async def scenario():
            runner = _runner({"content": "one"})
            await runner.reset({"message_str": "a"})
            async for _ in runner.step_until_done():
                pass
            assert runner.state == RunnerState.DONE
            await runner.reset({"message_str": "b"})   # DONE → IDLE → RUNNING 合法
            assert runner.state == RunnerState.RUNNING
            async for _ in runner.step_until_done():
                pass
            assert runner.get_final_response()["content"] == "one"

        run_async(scenario())


class TestHooksAndSteer:
    def test_hooks_invoked_in_order(self, run_async):
        async def scenario():
            calls = []
            hooks = AgentRunHooks(
                on_begin=lambda spec, turn: calls.append("begin"),
                on_llm_request=lambda msgs: calls.append("llm_request"),
                on_llm_response=lambda resp: calls.append("llm_response"),
                on_tool_call=lambda spec, name, args, result: calls.append("tool:%s" % name),
                on_done=lambda spec, final: calls.append("done"),
            )
            runner = _runner(
                {"content": "", "tool_calls": [{"name": "weather", "arguments": {"city": "x"}, "id": "c"}]},
                {"content": "ok"},
                spec=AgentSpec(name="t", run_hooks=hooks),
            )
            await runner.reset({"message_str": "x"})
            async for _ in runner.step_until_done():
                pass
            return calls

        calls = run_async(scenario())
        assert calls == ["begin", "llm_request", "llm_response", "tool:weather",
                         "llm_request", "llm_response", "done"]

    def test_hook_exception_does_not_break_loop(self, run_async):
        async def scenario():
            def bad_hook(*args):
                raise RuntimeError("hook blew up")

            runner = _runner({"content": "fine"},
                             spec=AgentSpec(name="t", run_hooks=AgentRunHooks(on_begin=bad_hook)))
            await runner.reset({"message_str": "x"})
            async for _ in runner.step_until_done():
                pass
            return runner

        runner = run_async(scenario())
        assert runner.state == RunnerState.DONE

    def test_steered_input_merged_between_steps(self, run_async):
        """steer 的输入在步间并入对话（AstrBot steering 中断同位）。"""
        async def scenario():
            seen = []

            async def llm_call(messages, schemas):
                seen.append([m.get("content") for m in messages])
                if len(seen) == 1:
                    return {"content": "", "tool_calls": [
                        {"name": "weather", "arguments": {"city": "x"}, "id": "c"}]}
                return {"content": "ok"}

            reg = _registry()
            runner = ToolLoopAgentRunner(spec=AgentSpec(name="t"),
                                         tools=ToolSetAdapter(reg), llm_call=llm_call)
            # 句柄绑一个假 session 状态以通过 steer 门槛
            session = SimpleNamespace(state=SimpleNamespace(value="running"),
                                      active_turn=None)
            turn_holder = {}

            class _FakeTurn:
                finished = False
                stop_requested = False
                _steers = []

                def emit(self, *a, **k):
                    pass

                def steer(self, inp):
                    self._steers.append(inp)
                    return {"accepted": True}

                def consume_steers(self):
                    out = list(self._steers)
                    self._steers.clear()
                    return out

            fake_turn = _FakeTurn()
            runner.turn = fake_turn
            await runner.reset({"message_str": "x"})
            # 模拟运行中 steer：第 1 步执行工具期间追加输入
            fake_turn.steer(AgentInput(event_view={"message_str": "顺便查上海"}))
            async for _ in runner.step_until_done():
                pass
            return seen

        seen = run_async(scenario())
        # 第 2 步请求里应包含 steer 追加的用户消息
        assert any("顺便查上海" in (row or []) for row in seen[1:])


class TestContextEngineBridge:
    def test_context_builder_replaces_messages_on_every_llm_request(self, run_async):
        async def scenario():
            calls = []
            async def build(messages):
                calls.append([dict(item) for item in messages])
                return [
                    {"role": "system", "content": "budgeted system context"},
                    {"role": "user", "content": "budgeted user context"},
                ]

            async def llm(messages, schemas):
                assert messages[0]["content"] == "budgeted system context"
                assert messages[1]["content"] == "budgeted user context"
                if len(calls) == 1:
                    return {"content": "", "tool_calls": [
                        {"name": "weather", "arguments": {"city": "Tokyo"}, "id": "ctx-1"}]}
                return {"content": "context engine used"}

            runner = ToolLoopAgentRunner(
                spec=AgentSpec(name="ctx", instructions="original instructions"),
                tools=ToolSetAdapter(_registry()),
                llm_call=llm,
                context_builder=build,
            )
            await runner.reset({"message_str": "check context"})
            async for _ in runner.step_until_done():
                pass
            return calls, runner.get_final_response()

        calls, final = run_async(scenario())
        assert len(calls) == 2
        assert final["content"] == "context engine used"


class TestCompression:
    def test_truncate_strategy(self, run_async):
        async def scenario():
            spec = AgentSpec(name="t", compression={
                "overflow_strategy": "truncate", "keep_recent_ratio": 0.3, "max_messages": 4})
            messages = [{"role": "system", "content": "sys"}] + [
                {"role": "user", "content": "m%d" % i} for i in range(8)]
            runner = _runner({"content": "ok"}, spec=spec)
            out = await runner._apply_compression(messages)
            return out, len(messages)

        out, original_len = run_async(scenario())
        assert out[0]["role"] == "system"                    # 首条 system 保留
        assert any("上下文压缩" in m.get("content", "") for m in out)  # 压缩占位
        assert len(out) < original_len

    def test_below_threshold_no_compression(self, run_async):
        async def scenario():
            spec = AgentSpec(name="t", compression={"max_messages": 10})
            runner = _runner({"content": "ok"}, spec=spec)
            messages = [{"role": "user", "content": "m%d" % i} for i in range(5)]
            return await runner._apply_compression(messages)

        out = run_async(scenario())
        assert len(out) == 5

    def test_llm_compress_delegates_to_compressor(self, run_async):
        async def scenario():
            spec = AgentSpec(name="t", compression={
                "overflow_strategy": "llm_compress", "max_messages": 2})
            calls = []

            async def compressor(messages):
                calls.append(len(messages))
                return messages[:1] + [{"role": "system", "content": "[摘要]"}]

            runner = _runner({"content": "ok"}, spec=spec, compressor=compressor)
            messages = [{"role": "system", "content": "s"}] + [
                {"role": "user", "content": "m"} for _ in range(4)]
            out = await runner._apply_compression(messages)
            return out, calls

        out, calls = run_async(scenario())
        assert calls and out[-1]["content"] == "[摘要]"

    def test_llm_compress_without_compressor_falls_back_truncate(self, run_async):
        async def scenario():
            spec = AgentSpec(name="t", compression={
                "overflow_strategy": "llm_compress", "max_messages": 2})
            runner = _runner({"content": "ok"}, spec=spec)  # 未注入 compressor
            messages = [{"role": "system", "content": "s"}] + [
                {"role": "user", "content": "m"} for _ in range(6)]
            return await runner._apply_compression(messages)

        out = run_async(scenario())
        assert any("上下文压缩" in m.get("content", "") for m in out)  # 显式退化


class TestResponseNormalization:
    def test_openai_dict_form(self):
        norm = ToolLoopAgentRunner._normalize_response({
            "content": "hi",
            "tool_calls": [{"id": "1", "function": {"name": "f", "arguments": "{\"a\": 1}"}}],
            "usage": {"total_tokens": 3},
        })
        assert norm["content"] == "hi"
        assert norm["tool_calls"] == [{"name": "f", "arguments": {"a": 1}, "id": "1"}]
        assert norm["usage"] == {"total_tokens": 3}

    def test_object_attribute_form(self):
        resp = SimpleNamespace(completion_text="obj", tool_calls=[], usage=None)
        norm = ToolLoopAgentRunner._normalize_response(resp)
        assert norm["content"] == "obj"
        assert norm["tool_calls"] == []

    def test_unparsable_arguments_kept_as_string(self):
        norm = ToolLoopAgentRunner._normalize_response(
            {"tool_calls": [{"name": "f", "arguments": "{bad json"}]})
        assert norm["tool_calls"][0]["arguments"] == "{bad json"


class TestNexoraAgentRuntime:
    """运行时集成：ProviderRouter 路由路径 + 会话复用 + execute_turn。"""

    def test_session_reuse_per_umo(self, run_async):
        async def scenario():
            rt = NexoraAgentRuntime(tools=_registry())
            s1 = await rt.open_session("umo-a")
            s2 = await rt.open_session("umo-a")
            s3 = await rt.open_session("umo-b")
            assert s1 is s2 and s1 is not s3
            assert isinstance(s1, NexoraAgentSession)
            await rt.close()
            assert rt.sessions() == []

        run_async(scenario())

    def test_execute_turn_via_router_and_provider(self, run_async):
        """mock ProviderRouter + provider：路由选中 → agent_chat → 工具循环 → 终态。"""
        async def scenario():
            state = {"n": 0}

            class FakeProvider:
                async def agent_chat(self, messages, tools=None):
                    state["n"] += 1
                    if state["n"] == 1:
                        return {"content": "", "tool_calls": [
                            {"name": "weather", "arguments": {"city": "深圳"}, "id": "c1"}]}
                    return {"content": "深圳晴。"}

            config = SimpleNamespace(get_str=lambda key, default="": {
                "aux_provider_chat": "p-main"}.get(key, default))
            router = ProviderRouter(config)
            rt = NexoraAgentRuntime(
                router=router, tools=_registry(),
                provider_getter=lambda pid: FakeProvider() if pid == "p-main" else None)
            hub_spec = AgentSpec(name="default", instructions="你是助手")
            rt._spec_lookup = lambda name: hub_spec if name == "default" else None
            session = await rt.open_session("umo-z", options={"agent": "default"})
            turn = await session.run_turn(AgentInput(event_view={"message_str": "深圳天气"}))
            result = await turn.result()
            await rt.close()
            return result, state["n"]

        result, llm_calls = run_async(scenario())
        assert result.status == TurnStatus.COMPLETED
        assert result.content[0]["text"] == "深圳晴。"
        assert llm_calls == 2   # 第 1 步要工具、第 2 步收尾

    def test_tool_protocol_history_survives_following_turn(self, run_async):
        async def scenario():
            seen = []
            call_count = {"value": 0}

            class FakeProvider:
                async def agent_chat(self, messages, tools=None):
                    call_count["value"] += 1
                    if call_count["value"] == 1:
                        return {"content": "", "tool_calls": [{
                            "name": "weather",
                            "arguments": {"city": "Tokyo"},
                            "id": "history-call-1",
                        }]}
                    if call_count["value"] == 2:
                        return {"content": "东京晴。"}
                    seen.extend(dict(message) for message in messages)
                    return {"content": "已保留上轮工具记录。"}

            config = SimpleNamespace(get_str=lambda key, default="": {
                "aux_provider_chat": "p-main"}.get(key, default))
            router = ProviderRouter(config)
            rt = NexoraAgentRuntime(
                router=router, tools=_registry(),
                provider_getter=lambda pid: FakeProvider() if pid == "p-main" else None)
            session = await rt.open_session("umo-history", options={"agent": "default"})
            first = await session.run_turn(AgentInput(event_view={"message_str": "查东京天气"}))
            first_result = await first.result()
            assert first_result.status == TurnStatus.COMPLETED
            second = await session.run_turn(AgentInput(event_view={"message_str": "刚才调用了什么工具？"}))
            second_result = await second.result()
            await rt.close()
            return second_result, seen

        result, seen = run_async(scenario())
        assert result.status == TurnStatus.COMPLETED
        assistant = next(m for m in seen if m.get("role") == "assistant" and m.get("tool_calls"))
        assert assistant["tool_calls"][0]["id"] == "history-call-1"
        tool = next(m for m in seen if m.get("role") == "tool")
        assert tool["tool_call_id"] == "history-call-1"
        assert tool["name"] == "weather"
        assert "Tokyo" in tool["content"]

    def test_execute_turn_without_model_channel_fails_gracefully(self, run_async):
        """无 llm_call/router/ provider → turn FAILED（provider_unavailable），不炸。"""
        async def scenario():
            rt = NexoraAgentRuntime(tools=_registry())
            session = await rt.open_session("umo-x")
            turn = await session.run_turn(AgentInput(event_view={"message_str": "hi"}))
            result = await turn.result()
            await rt.close()
            return result

        result = run_async(scenario())
        assert result.status == TurnStatus.FAILED
        assert result.error_kind == "provider_unavailable"

    def test_normalize_and_referenced_config_ids(self):
        rt = NexoraAgentRuntime(tools=_registry())
        normalized = rt.normalize_config({"runtime": "astrbot",
                                          "config": {"misc": {"max_steps": 9}}})
        assert normalized["runtime"] == "astrbot"
        assert normalized["config"]["misc"]["max_steps"] == 9
        ids = rt.referenced_config_ids({"config": {"model": {
            "provider_id": "p1", "fallback_provider_ids": ["p2", ""]}}})
        assert ids == ["p1", "p2"]