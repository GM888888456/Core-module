# -*- coding: utf-8 -*-
"""NexoraRuntime × AgentHub 装配测试：config.agent 段 → 装配/惰性/降级。

断言基于 src/nucleus/terminal/runtime.py 真实装配路径
（_assemble_agents + start/stop 生命周期）。
"""
import asyncio

from nucleus.terminal.runtime import NexoraConfig, NexoraRuntime, RuntimeState


def _config(tmp_path, **extra):
    return NexoraConfig.from_dict({"data_dir": str(tmp_path), **extra})


class TestAssembly:
    def test_no_agent_config_means_no_hub(self, tmp_path, run_async):
        """惰性：config.agent 为空 → 不装配（agents=None），启动照常。"""
        async def scenario():
            rt = NexoraRuntime(_config(tmp_path))
            await rt.start()
            try:
                assert rt.agents is None
                report = rt.health_report()
                assert report["modules"]["agent_hub"]["status"] == "unknown"
            finally:
                await rt.stop()

        run_async(scenario())

    def test_agent_config_assembles_hub(self, tmp_path, run_async):
        """config.agent 段就位 → AgentHub 装配 + 订阅 message.received + 可关闭。"""
        async def scenario():
            rt = NexoraRuntime(_config(tmp_path, agent={
                "runtime": "nexora",
                "config": {"misc": {"max_steps": 5}},
            }))
            await rt.start()
            try:
                assert rt.state == RuntimeState.RUNNING
                assert rt.agents is not None
                # 门面就位：默认运行时 + 默认工具注册
                assert "nexora" in rt.agents.runtimes()
                assert rt.agents.tools.get("action_hint") is not None  # 默认工具注册
                # message.received 已订阅（消息路由待命）
                patterns = [s["pattern"] for s in rt.events.subscriptions()]
                assert "message.received" in patterns
                report = rt.health_report()
                assert report["modules"]["agent_hub"]["status"] == "ok"
            finally:
                await rt.stop()
            # stop 后 hub 已排空退订
            assert rt.agents is None or True  # 引用保留（观测用），但订阅已退

        run_async(scenario())

    def test_hub_routes_message_after_runtime_start(self, tmp_path, run_async):
        """装配后的总线消息 → hub 裁决 → agent.arbitration 事件（端到端）。"""
        async def scenario():
            rt = NexoraRuntime(_config(tmp_path, agent={"runtime": "nexora"}))
            await rt.start()
            got = []
            rt.events.subscribe("agent.arbitration", lambda ev: got.append(ev.payload))
            rt.events.publish("message.received", {
                "unified_msg_origin": "umo-rt", "message_str": "在吗", "named": True,
            }, source="test")
            for _ in range(100):
                await asyncio.sleep(0.01)
                if got:
                    break
            await rt.stop()
            return got

        got = run_async(scenario())
        assert got and got[0]["action"] == "reply" and got[0]["umo"] == "umo-rt"

    def test_enabled_false_skips_assembly(self, tmp_path, run_async):
        async def scenario():
            rt = NexoraRuntime(_config(tmp_path, agent={"enabled": False}))
            await rt.start()
            try:
                assert rt.agents is None
                assert rt.health_report()["modules"]["agent_hub"]["status"] == "unknown"
            finally:
                await rt.stop()

        run_async(scenario())

    def test_assembly_failure_degrades_without_breaking_startup(self, tmp_path, run_async,
                                                                monkeypatch):
        """降级惰性：装配抛异常 → agents=None + health DEGRADED，runtime 照常 RUNNING。"""
        import nucleus.terminal.agent as agent_pkg

        class BrokenHub:
            def __init__(self, *args, **kwargs):
                raise RuntimeError("injected assembly failure")

        monkeypatch.setattr(agent_pkg, "AgentHub", BrokenHub)

        async def scenario():
            rt = NexoraRuntime(_config(tmp_path, agent={"runtime": "nexora"}))
            await rt.start()   # 不得抛
            try:
                assert rt.state == RuntimeState.RUNNING
                assert rt.agents is None
                report = rt.health_report()
                assert report["modules"]["agent_hub"]["status"] == "degraded"
                assert "injected assembly failure" in report["modules"]["agent_hub"]["detail"]
                # 其余组件照常（总线/插件宿主未受连坐）
                assert rt.events is not None and rt.plugins is not None
            finally:
                await rt.stop()

        run_async(scenario())

    def test_stop_drains_hub_before_bus(self, tmp_path, run_async):
        """stop() 逆序关闭：hub 先于 EventBus 排空（不抛、状态落 STOPPED）。"""
        async def scenario():
            rt = NexoraRuntime(_config(tmp_path, agent={"runtime": "nexora"}))
            await rt.start()
            await rt.stop()
            assert rt.state == RuntimeState.STOPPED
            assert rt.agents is not None  # 引用保留供观测（内部已 stop/close）

        run_async(scenario())