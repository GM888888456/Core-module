import asyncio

from nucleus.terminal.agent.agent_runtime import AgentInput
from nucleus.terminal.agent.agent_runner import ToolLoopAgentRunner
from nucleus.terminal.agent.agent_spec import AgentSpec
from nucleus.terminal.agent.agent_toolset import ToolSetAdapter
from nucleus.terminal.provider_hub import (
    ModelSpec,
    ProviderHub,
    ProviderResponse,
    ProviderSpec,
)
from nucleus.terminal.runtime import NexoraConfig, NexoraRuntime
from nucleus.terminal.session import SessionManager
from nucleus.terminal.storage import StorageEngine
from nucleus.terminal.tool_registry import ToolRegistry, ToolSpec


class FakeChatProvider:
    provider_id = "primary"

    def __init__(self):
        self.last_request = None
        self.requests = []
        self.delay = 0

    async def chat(self, request, *, api_key, timeout, trace_id):
        self.last_request = request
        self.requests.append(request)
        if self.delay:
            await asyncio.sleep(self.delay)
        return ProviderResponse(text="primary model reply", model=request.model)

    def close(self):
        pass


def test_agent_hub_uses_provider_hub_primary_model_without_aux_route(tmp_path):
    async def scenario():
        hub = ProviderHub()
        adapter = FakeChatProvider()
        hub.register_provider(
            ProviderSpec(provider_id="primary", auth_type="none"),
            adapter=adapter,
        )
        hub.register_model(ModelSpec(model_id="primary-model", provider_id="primary"))

        runtime = NexoraRuntime(
            NexoraConfig(data_dir=str(tmp_path), agent={"enabled": True})
        )
        runtime.providers = hub
        runtime._assemble_agents(None)

        assert runtime.agents is not None
        agent_runtime = runtime.agents.get_runtime("nexora")
        assert agent_runtime is not None

        runner = ToolLoopAgentRunner(
            spec=AgentSpec(name="default"),
            tools=ToolSetAdapter(ToolRegistry()),
            router=agent_runtime._router,
            provider_getter=agent_runtime._provider_getter,
        )
        await runner.reset({"message_str": "hello"})
        async for _ in runner.step_until_done():
            pass

        assert runner.get_final_response()["content"] == "primary model reply"
        assert adapter.last_request is not None
        assert adapter.last_request.model == "primary-model"

        # AgentHub 复用同一 UMO 会话；第二轮必须带上第一轮问答。
        first = await runtime.agents.run_turn(
            "onebot:group:123",
            AgentInput(event_view={"message_str": "first question"}),
        )
        await first.result()
        second = await runtime.agents.run_turn(
            "onebot:group:123",
            AgentInput(event_view={"message_str": "second question"}),
        )
        await second.result()
        second_messages = adapter.requests[-1].messages
        assert {"role": "user", "content": "first question"} in second_messages
        assert {"role": "assistant", "content": "primary model reply"} in second_messages
        assert {"role": "user", "content": "second question"} in second_messages

    asyncio.run(scenario())

def test_agent_hub_restores_conversation_after_runtime_recreation(tmp_path):
    async def scenario():
        storage = StorageEngine(tmp_path / "data")
        storage.initialize()

        first_adapter = FakeChatProvider()
        first_hub = ProviderHub()
        first_hub.register_provider(
            ProviderSpec(provider_id="primary", auth_type="none"),
            adapter=first_adapter,
        )
        first_hub.register_model(ModelSpec(model_id="primary-model", provider_id="primary"))

        first_runtime = NexoraRuntime(
            NexoraConfig(data_dir=str(tmp_path / "data"), agent={"enabled": True})
        )
        first_runtime.providers = first_hub
        first_runtime.storage = storage
        first_runtime.sessions = SessionManager(storage)
        first_runtime._assemble_agents(None)

        first_turn = await first_runtime.agents.run_turn(
            "onebot:group:restart-test",
            AgentInput(event_view={"message_str": "remember this after restart"}),
        )
        await first_turn.result()
        await first_runtime.agents.flush_persistence()

        second_adapter = FakeChatProvider()
        second_hub = ProviderHub()
        second_hub.register_provider(
            ProviderSpec(provider_id="primary", auth_type="none"),
            adapter=second_adapter,
        )
        second_hub.register_model(ModelSpec(model_id="primary-model", provider_id="primary"))

        second_runtime = NexoraRuntime(
            NexoraConfig(data_dir=str(tmp_path / "data"), agent={"enabled": True})
        )
        second_runtime.providers = second_hub
        second_runtime.storage = storage
        second_runtime.sessions = SessionManager(storage)
        second_runtime._assemble_agents(None)

        second_turn = await second_runtime.agents.run_turn(
            "onebot:group:restart-test",
            AgentInput(event_view={"message_str": "what did I ask you to remember?"}),
        )
        await second_turn.result()

        sent_messages = second_adapter.last_request.messages
        assert {"role": "user", "content": "remember this after restart"} in sent_messages
        assert {"role": "assistant", "content": "primary model reply"} in sent_messages
        assert {"role": "user", "content": "what did I ask you to remember?"} in sent_messages

        # ContextEngine 每次模型请求均持久化可解释 manifest。
        manifest_count = storage.query_one(
            "SELECT COUNT(*) AS count FROM context_manifests"
        )
        assert manifest_count["count"] >= 2
        latest_manifest = storage.query_one(
            "SELECT entries_json, token_budget_json FROM context_manifests "
            "ORDER BY created_at DESC LIMIT 1"
        )
        assert "what did I ask you to remember?" in latest_manifest["entries_json"]
        assert "allocation" in latest_manifest["token_budget_json"]

        await second_runtime.agents.flush_persistence()
        storage.close()

    asyncio.run(scenario())


def test_agent_hub_persists_tool_protocol_for_restart_recovery(tmp_path):
    async def scenario():
        storage = StorageEngine(tmp_path / "data")
        storage.initialize()

        class FirstToolProvider(FakeChatProvider):
            def __init__(self):
                super().__init__()
                self.calls = 0

            async def chat(self, request, *, api_key, timeout, trace_id):
                self.requests.append(request)
                self.last_request = request
                self.calls += 1
                if self.calls == 1:
                    return ProviderResponse(
                        text="",
                        model=request.model,
                        tool_calls=[{
                            "id": "persist-call-1",
                            "type": "function",
                            "function": {
                                "name": "weather",
                                "arguments": {"city": "Tokyo"},
                            },
                        }],
                    )
                return ProviderResponse(text="Tokyo weather is sunny.", model=request.model)

        first_adapter = FirstToolProvider()
        first_hub = ProviderHub()
        first_hub.register_provider(
            ProviderSpec(provider_id="primary", auth_type="none"),
            adapter=first_adapter,
        )
        first_hub.register_model(ModelSpec(model_id="primary-model", provider_id="primary"))
        first_runtime = NexoraRuntime(
            NexoraConfig(data_dir=str(tmp_path / "data"), agent={"enabled": True})
        )
        first_runtime.providers = first_hub
        first_runtime.storage = storage
        first_runtime.sessions = SessionManager(storage)
        first_runtime._assemble_agents(None)

        async def weather(event_view=None, city=""):
            return "晴，25度（%s）" % city

        first_runtime.agents.tools.register(ToolSpec(
            name="weather", description="weather", parameters={"city": "city"},
            handler=weather,
        ))
        first_turn = await first_runtime.agents.run_turn(
            "onebot:group:tool-restart",
            AgentInput(event_view={"message_str": "查东京天气"}),
        )
        first_result = await first_turn.result()
        assert first_result.status.value == "completed"
        await first_runtime.agents.flush_persistence()

        second_adapter = FakeChatProvider()
        second_hub = ProviderHub()
        second_hub.register_provider(
            ProviderSpec(provider_id="primary", auth_type="none"),
            adapter=second_adapter,
        )
        second_hub.register_model(ModelSpec(model_id="primary-model", provider_id="primary"))
        second_runtime = NexoraRuntime(
            NexoraConfig(data_dir=str(tmp_path / "data"), agent={"enabled": True})
        )
        second_runtime.providers = second_hub
        second_runtime.storage = storage
        second_runtime.sessions = SessionManager(storage)
        second_runtime._assemble_agents(None)
        second_turn = await second_runtime.agents.run_turn(
            "onebot:group:tool-restart",
            AgentInput(event_view={"message_str": "刚才查天气时用了什么工具？"}),
        )
        await second_turn.result()

        messages = second_adapter.last_request.messages
        assistant = next(
            item for item in messages
            if item.get("role") == "assistant" and item.get("tool_calls")
        )
        assert assistant["tool_calls"][0]["id"] == "persist-call-1"
        assert assistant["tool_calls"][0]["function"]["name"] == "weather"
        tool = next(item for item in messages if item.get("role") == "tool")
        assert tool["tool_call_id"] == "persist-call-1"
        assert tool["name"] == "weather"
        assert "Tokyo" in tool["content"]

        await second_runtime.agents.flush_persistence()
        storage.close()

    asyncio.run(scenario())


def test_context_engine_loads_persisted_summaries_and_retrieves_old_messages(tmp_path):
    async def scenario():
        from nucleus.terminal.agent.agent_spec import AgentSpec
        from nucleus.terminal.message import Message

        storage = StorageEngine(tmp_path / "data")
        storage.initialize()
        session_id = "sess-context-integration"
        SessionManager(storage).create_session(
            session_id=session_id, owner_id="user-1", title="context integration"
        )
        SessionManager(storage).append_message(Message(
            session_id=session_id,
            role="user",
            content="remember this after restart",
            source="platform_event",
            sender_id="user-1",
        ))
        now = __import__("time").time()
        storage.execute(
            "INSERT INTO summaries "
            "(summary_id, session_id, source_message_range_json, source_message_ids_json, "
            "summary_text, summary_version, model, provider, confidence, coverage_json, "
            "supersedes_summary_id, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("sum-context-1", session_id, "[]", '["message-1"]',
             "用户要求保留：remember this after restart", 1, "test-model",
             "primary", 0.95, "{}", "", now, now),
        )

        runtime = NexoraRuntime(
            NexoraConfig(data_dir=str(tmp_path / "data"), agent={"enabled": True})
        )
        runtime.storage = storage
        runtime.sessions = SessionManager(storage)
        runtime._assemble_agents(None)
        agent_runtime = runtime.agents.get_runtime("nexora")
        spec = AgentSpec(name="default")
        payload = await agent_runtime._context_builder(
            [{"role": "user", "content": "remember this"}],
            {"sender_id": "user-1"},
            session_id,
            spec,
        )

        flattened = "\\n".join(item["content"] for item in payload)
        assert "用户要求保留：remember this after restart" in flattened
        assert "remember this after restart" in flattened
        manifest = storage.query_one(
            "SELECT entries_json FROM context_manifests ORDER BY created_at DESC LIMIT 1"
        )
        assert "topic_history" in manifest["entries_json"]
        assert "sum-context-1" in manifest["entries_json"]
        storage.close()

    asyncio.run(scenario())


def test_runtime_context_builder_preserves_tool_call_pairing(tmp_path):
    async def scenario():
        runtime = NexoraRuntime(
            NexoraConfig(data_dir=str(tmp_path), agent={"enabled": True})
        )
        runtime._assemble_agents(None)
        agent_runtime = runtime.agents.get_runtime("nexora")
        spec = AgentSpec(name="default")
        payload = await agent_runtime._context_builder(
            [
                {"role": "system", "content": "follow system rules"},
                {"role": "user", "content": "查东京天气"},
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "id": "runtime-call-1",
                        "name": "weather",
                        "arguments": {"city": "Tokyo"},
                    }],
                },
                {
                    "role": "tool",
                    "tool_call_id": "runtime-call-1",
                    "name": "weather",
                    "content": "晴，25度（Tokyo）",
                },
                {"role": "user", "content": "刚才的结果呢？"},
            ],
            {"sender_id": "user-1", "platform": "onebot"},
            "session-context-tools",
            spec,
        )
        await runtime.stop()
        return payload

    payload = asyncio.run(scenario())
    assistant = next(
        message for message in payload
        if message.get("role") == "assistant" and message.get("tool_calls")
    )
    assert assistant["content"] == ""
    assert assistant["tool_calls"][0]["id"] == "runtime-call-1"
    assert assistant["tool_calls"][0]["function"]["name"] == "weather"
    assert assistant["tool_calls"][0]["function"]["arguments"] == '{"city": "Tokyo"}'
    tool = next(message for message in payload if message.get("role") == "tool")
    assert tool["tool_call_id"] == "runtime-call-1"
    assert tool["name"] == "weather"
    assert "Tokyo" in tool["content"]


def test_agent_hub_stop_cancels_overdue_turn_before_flushing_history(tmp_path):
    async def scenario():
        storage = StorageEngine(tmp_path / "data")
        storage.initialize()
        adapter = FakeChatProvider()
        adapter.delay = 10
        hub = ProviderHub()
        hub.register_provider(
            ProviderSpec(provider_id="primary", auth_type="none"),
            adapter=adapter,
        )
        hub.register_model(ModelSpec(model_id="primary-model", provider_id="primary"))

        runtime = NexoraRuntime(
            NexoraConfig(data_dir=str(tmp_path / "data"), agent={"enabled": True})
        )
        runtime.providers = hub
        runtime.storage = storage
        runtime.sessions = SessionManager(storage)
        runtime._assemble_agents(None)

        turn = await runtime.agents.run_turn(
            "onebot:group:shutdown-test",
            AgentInput(event_view={"message_str": "cancel me"}),
        )
        await asyncio.sleep(0.02)
        await asyncio.wait_for(runtime.agents.stop(drain_timeout=0), timeout=1)
        result = await turn.result()

        assert result.status.value == "cancelled"
        await runtime.agents.flush_persistence()
        storage.close()

    asyncio.run(scenario())
