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
from nucleus.terminal.tool_registry import ToolRegistry


class FakeChatProvider:
    provider_id = "primary"

    def __init__(self):
        self.last_request = None
        self.requests = []

    async def chat(self, request, *, api_key, timeout, trace_id):
        self.last_request = request
        self.requests.append(request)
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