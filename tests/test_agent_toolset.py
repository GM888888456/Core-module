# -*- coding: utf-8 -*-
"""ToolSetAdapter 测试：三格式导出、按名排序、对象根校验、Gemini 兼容、
快照语义、parameters_schema 缺省合成。

断言基于 src/nucleus/terminal/agent/agent_toolset.py 真实 API。
"""
import pytest

from nucleus.terminal.agent.agent_toolset import (
    ToolSetAdapter,
    synthesize_schema,
)
from nucleus.terminal.tool_registry import ToolRegistry, ToolSpec


def _registry():
    reg = ToolRegistry()
    reg.register(ToolSpec(
        name="zebra", description="Z 工具",
        parameters={"q": "查询词"},
        handler=lambda ev, q="": q,
    ))
    reg.register(ToolSpec(
        name="alpha", description="A 工具",
        parameters_schema={
            "type": "object",
            "properties": {"city": {"type": "string", "description": "城市"},
                           "n": {"type": "integer", "enum": [1, 2, None]}},
            "required": ["city"],
        },
        handler=lambda ev, city="": city,
    ))
    reg.register(ToolSpec(name="mid", description="", handler=lambda ev: "m"))
    return reg


class TestOpenAISchema:
    def test_sorted_by_name_for_prompt_cache(self):
        """按名排序保 prompt-cache 前缀（AstrBot 同注释语义）。"""
        adapter = ToolSetAdapter(_registry())
        names = [t["function"]["name"] for t in adapter.openai_schema()]
        assert names == ["alpha", "mid", "zebra"]
        assert adapter.names() == names

    def test_shape_and_schema_precedence(self):
        adapter = ToolSetAdapter(_registry())
        schemas = {t["function"]["name"]: t for t in adapter.openai_schema()}
        # 显式 parameters_schema 优先
        assert schemas["alpha"]["function"]["parameters"]["required"] == ["city"]
        # 缺省 → 从 parameters 映射合成最小 object schema
        zebra_params = schemas["zebra"]["function"]["parameters"]
        assert zebra_params["type"] == "object"
        assert zebra_params["properties"]["q"] == {"type": "string", "description": "查询词"}
        assert schemas["zebra"]["function"]["description"] == "Z 工具"
        # 空描述不落 description 键
        assert "description" not in schemas["mid"]["function"]

    def test_names_filter_and_missing_silently_skipped(self):
        adapter = ToolSetAdapter(_registry(), names=("zebra", "ghost", "alpha"))
        assert adapter.names() == ["alpha", "zebra"]   # ghost 静默跳过（热更新竞态缓冲）


class TestAnthropicSchema:
    def test_input_schema_shape(self):
        adapter = ToolSetAdapter(_registry())
        tools = {t["name"]: t for t in adapter.anthropic_schema()}
        alpha = tools["alpha"]
        assert alpha["input_schema"]["type"] == "object"
        assert alpha["input_schema"]["required"] == ["city"]
        assert alpha["description"] == "A 工具"
        assert tools["mid"]["input_schema"]["properties"] == {}
        assert tools["mid"]["input_schema"]["required"] == []

    def test_non_object_root_raises(self):
        """非 object 根 → ValueError（AstrBot 同语义）。"""
        reg = ToolRegistry()
        reg.register(ToolSpec(
            name="bad", parameters_schema={"type": "array", "items": {"type": "string"}}))
        adapter = ToolSetAdapter(reg)
        with pytest.raises(ValueError):
            adapter.anthropic_schema()


class TestGoogleSchema:
    def test_function_declarations_shape(self):
        adapter = ToolSetAdapter(_registry())
        decls = {d["name"]: d for d in adapter.google_schema()["functionDeclarations"]}
        assert set(decls) == {"alpha", "mid", "zebra"}
        assert decls["zebra"]["parameters"]["type"] == "object"

    def test_type_list_falls_back_to_first_non_null(self):
        """Gemini 兼容：["string","null"] → "string"（AstrBot 兼容修复同款）。"""
        reg = ToolRegistry()
        reg.register(ToolSpec(name="t", parameters_schema={
            "type": "object",
            "properties": {"x": {"type": ["string", "null"]}},
        }))
        decl = ToolSetAdapter(reg).google_schema()["functionDeclarations"][0]
        assert decl["parameters"]["properties"]["x"]["type"] == "string"

    def test_non_string_enum_moves_to_description(self):
        """Gemini 只收 string enum：integer enum 转 JSON 文本进 description。"""
        adapter = ToolSetAdapter(_registry())
        decl = {d["name"]: d for d in adapter.google_schema()["functionDeclarations"]}["alpha"]
        n_prop = decl["parameters"]["properties"]["n"]
        assert "enum" not in n_prop                 # 非 string 类型：enum 摘除
        # AstrBot 同款：allowed 值剔 None（None 经 nullable 表达）
        assert "Allowed values: 1, 2" in n_prop["description"]
        assert n_prop.get("nullable") is True       # None 在 enum → nullable

    def test_any_of_recursive(self):
        reg = ToolRegistry()
        reg.register(ToolSpec(name="u", parameters_schema={
            "type": "object",
            "properties": {"v": {"anyOf": [{"type": "string"}, {"type": "integer"}]}},
        }))
        decl = ToolSetAdapter(reg).google_schema()["functionDeclarations"][0]
        any_of = decl["parameters"]["properties"]["v"]["anyOf"]
        assert [s["type"] for s in any_of] == ["string", "integer"]


class TestSnapshotAndTags:
    def test_construction_is_snapshot(self):
        """构造即快照（风险 §5.4）：之后 registry 增删不影响适配器。"""
        reg = _registry()
        adapter = ToolSetAdapter(reg)
        reg.register(ToolSpec(name="late", handler=lambda ev: "x"))
        reg.unregister("zebra")
        assert "late" not in adapter.names()
        assert "zebra" in adapter.names()
        # 活注册表仍可达（执行器用）
        assert adapter.registry.get("late") is not None

    def test_tag_filter(self):
        reg = ToolRegistry()
        reg.register(ToolSpec(name="m1", tags=("mcp", "srv"), handler=lambda ev: ""))
        reg.register(ToolSpec(name="m2", tags=("mcp", "srv"), handler=lambda ev: ""))
        reg.register(ToolSpec(name="cmd", tags=("command",), handler=lambda ev: ""))
        adapter = ToolSetAdapter(reg, tags=("mcp",))
        assert adapter.names() == ["m1", "m2"]

    def test_synthesize_schema_helper(self):
        spec = ToolSpec(name="s", parameters={"a": "甲", "b": "乙"})
        schema = synthesize_schema(spec)
        assert schema["type"] == "object"
        assert set(schema["properties"]) == {"a", "b"}
        assert "required" not in schema   # 不猜 required（现有注册面无此信息）