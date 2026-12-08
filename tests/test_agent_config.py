# -*- coding: utf-8 -*-
"""agent/config 测试：normalize_agent_config 默认合并、delegated 变体、
spec_from_config 映射（misc → max_steps/tool_call_timeout）。

断言基于 src/nucleus/terminal/agent/config.py 真实 API。
"""
from nucleus.terminal.agent.agent_spec import AgentSpec
from nucleus.terminal.agent.config import (
    DEFAULT_AGENT_CONFIG,
    normalize_agent_config,
    spec_from_config,
)


class TestNormalize:
    def test_empty_config_gets_full_defaults(self):
        out = normalize_agent_config(None)
        assert out["runtime"] == "nexora"
        cfg = out["config"]
        # 五段结构齐全（结构照抄生产 cmd_config.json agent 段）
        for section in ("model", "persona", "compression", "misc", "subagents"):
            assert section in cfg
        assert cfg["misc"]["max_steps"] == 128
        assert cfg["misc"]["tool_call_timeout"] == 120.0
        assert cfg["model"]["request_max_retries"] == 5
        assert cfg["compression"]["overflow_strategy"] == "truncate"  # nucleus 首版默认
        assert cfg["subagents"]["enabled"] is False

    def test_partial_override_deep_merged(self):
        out = normalize_agent_config({
            "runtime": "astrbot",
            "config": {"misc": {"max_steps": 7}, "model": {"provider_id": "p1"}},
        })
        assert out["runtime"] == "astrbot"
        assert out["config"]["misc"]["max_steps"] == 7
        assert out["config"]["misc"]["tool_call_timeout"] == 120.0  # 未覆盖段保留默认
        assert out["config"]["model"]["provider_id"] == "p1"
        assert out["config"]["model"]["request_max_retries"] == 5   # 深合并
        assert "compression" in out["config"]                        # 未触及段完整

    def test_delegated_variant_flagged(self):
        out = normalize_agent_config({}, delegated=True)
        assert out["delegated"] is True
        assert normalize_agent_config({}).get("delegated") is None

    def test_unknown_sections_and_keys_preserved(self):
        out = normalize_agent_config({
            "trace": {"enabled": True},
            "config": {"future_section": {"x": 1}},
        })
        assert out["trace"] == {"enabled": True}
        assert out["config"]["future_section"] == {"x": 1}

    def test_defaults_not_mutated_by_caller(self):
        """默认模板不被调用方改写（深合并隔离）。"""
        normalize_agent_config({"config": {"misc": {"max_steps": 1}}})
        assert DEFAULT_AGENT_CONFIG["config"]["misc"]["max_steps"] == 128


class TestSpecFromConfig:
    def test_misc_maps_to_spec_fields(self):
        spec = spec_from_config("demo", {
            "config": {
                "misc": {"max_steps": 9, "tool_call_timeout": 5.5},
                "persona": {"persona_id": "shenmo"},
                "model": {"provider_id": "p1"},
                "compression": {"overflow_strategy": "llm_compress", "keep_recent_ratio": 0.2},
                "subagents": {"enabled": True},
            },
        })
        assert isinstance(spec, AgentSpec)
        assert spec.name == "demo"
        assert spec.max_steps == 9
        assert spec.tool_call_timeout_s == 5.5
        assert spec.persona_id == "shenmo"
        # model 与默认深合并（provider_id 覆盖 + 默认键保留）
        assert spec.model["provider_id"] == "p1"
        assert spec.model["request_max_retries"] == 5
        assert spec.compression["overflow_strategy"] == "llm_compress"
        assert spec.subagents["enabled"] is True    # 与默认深合并（覆盖 + 默认键保留）
        assert spec.subagents["max_concurrent_agents"] == 3

    def test_bad_values_fall_back_to_defaults(self):
        spec = spec_from_config("x", {"config": {"misc": {"max_steps": "abc",
                                                           "tool_call_timeout": None}}})
        assert spec.max_steps == 128
        assert spec.tool_call_timeout_s == 120.0

    def test_empty_config_produces_valid_spec(self):
        spec = spec_from_config("plain", None)
        assert spec.name == "plain" and spec.instructions == ""
        assert spec.max_steps == 128