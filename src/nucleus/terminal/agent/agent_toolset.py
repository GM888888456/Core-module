# -*- coding: utf-8 -*-
"""ToolSetAdapter：ToolRegistry 子集 → 各 provider function-calling schema。

对齐 AstrBot ToolSet（core/agent/tool.py）：

- ``openai_schema()``：按名排序（**保 prompt-cache 前缀**，AstrBot 同注释
  「Stable ordering preserves prompt-cache prefixes」）；
- ``anthropic_schema()``：input_schema 对象根校验（非 object 根抛 ValueError，
  AstrBot 同语义）；
- ``google_schema()``：Gemini 兼容——type 列表（["string","null"]）回落首个
  非 null 类型、非 string enum 值转 JSON 文本挪进 description、anyOf 递归。

NEXORA 化（风险 §5.1 的落地）：现有 ``ToolSpec.parameters`` 是「参数名 →
说明」映射、不是 JSON Schema——本模块合成最小 object schema 兜底；显式
``ToolSpec.parameters_schema``（tool_registry 新增字段）优先。

**快照语义**（风险 §5.4）：构造时解析工具集并冻结——turn 开始时构造，
避免工具热更新导致执行中 schema 漂移（AstrBot 用会话级过滤缓冲，
nucleus 首版用快照）。
"""
from __future__ import annotations

import copy
import json
from typing import Any, Dict, List, Mapping, Optional

from ..tool_registry import ToolRegistry, ToolSpec

#: OpenAI function name 长度上限（超长由调用方/MCP 命名清洗负责，此处仅校验提示）
OPENAI_NAME_LIMIT = 64

#: Gemini 支持的 type / format 白名单（对齐 AstrBot convert_schema）
_GOOGLE_TYPES = {"string", "number", "integer", "boolean", "array", "object", "null"}
_GOOGLE_FORMATS = {
    "string": {"enum", "date-time"},
    "integer": {"int32", "int64"},
    "number": {"float", "double"},
}
_GOOGLE_PASSTHROUGH = ("title", "description", "enum", "minimum", "maximum",
                       "maxItems", "minItems", "nullable", "required")


def synthesize_schema(spec: ToolSpec) -> Dict[str, Any]:
    """ToolSpec.parameters（参数名 → 说明）→ 最小 JSON Schema。

    parameters_schema 缺省时的兜底：全 string 属性、不猜 required
    （现有注册面没有 required 信息，不猜是 nucleus 纪律）。
    """
    if spec.parameters_schema is not None:
        return dict(spec.parameters_schema)
    props: Dict[str, Any] = {}
    for pname, pdesc in (spec.parameters or {}).items():
        props[str(pname)] = {"type": "string", "description": str(pdesc or "")}
    schema: Dict[str, Any] = {"type": "object", "properties": props}
    return schema


def _convert_google_schema(schema: Mapping[str, Any]) -> Dict[str, Any]:
    """JSON Schema → Gemini 兼容形态（对齐 AstrBot convert_schema 语义）。"""
    schema = dict(schema or {})
    if "anyOf" in schema:
        return {"anyOf": [_convert_google_schema(s) for s in schema["anyOf"]]}

    origin_type = schema.get("type")
    target_type = origin_type
    # Gemini 期望 type 为字符串枚举；JSON Schema 允许列表（如 ["string","null"]）
    # ——回落首个非 null 类型（AstrBot 兼容修复同款）。
    if isinstance(origin_type, list):
        target_type = next((t for t in origin_type if t != "null"), "string")

    result: Dict[str, Any] = {}
    if target_type in _GOOGLE_TYPES:
        result["type"] = target_type
        if "format" in schema and schema["format"] in _GOOGLE_FORMATS.get(result["type"], set()):
            result["format"] = schema["format"]
    else:
        result["type"] = "null"

    result.update({k: schema[k] for k in _GOOGLE_PASSTHROUGH if k in schema})

    # Gemini 只接受 string enum——非 string 值转 JSON 文本、经 description 传达
    if "enum" in result:
        enum = list(result.pop("enum"))
        values = [v for v in enum if v is not None]
        if None in enum:
            result["nullable"] = True
        if result.get("type") == "string":
            result["enum"] = [v if isinstance(v, str) else json.dumps(v) for v in values]
        else:
            allowed = ", ".join(json.dumps(v) for v in values)
            description = str(result.get("description", ""))
            result["description"] = ("%s\nAllowed values: %s" % (description, allowed)).strip()

    if "properties" in schema:
        properties: Dict[str, Any] = {}
        for key, value in (schema.get("properties") or {}).items():
            prop = _convert_google_schema(value)
            prop.pop("default", None)
            properties[key] = prop
        result["properties"] = properties
    if "items" in schema:
        result["items"] = _convert_google_schema(schema["items"])
    return result


class ToolSetAdapter:
    """把 ToolRegistry 子集转成各 provider 的 function-calling schema。

    - ``names`` 给定 → 只取这些工具（缺名静默跳过：工具热更新竞态缓冲）；
    - ``tags`` 给定（names 为空时）→ 按 tag 过滤（如 ("mcp",)）；
    - 两者皆空 → 全量。
    构造即快照：此后 registry 增删不影响本适配器（风险 §5.4 首版对策）。
    """

    def __init__(self, registry: ToolRegistry, names: Optional[tuple] = None,
                 tags: tuple = ()) -> None:
        self._registry = registry
        specs: List[ToolSpec] = []
        seen: set = set()
        if names:
            for n in names:
                spec = registry.get(str(n))
                if spec is not None and spec.name not in seen:
                    seen.add(spec.name)
                    specs.append(spec)
        elif tags:
            tagset = {str(t) for t in tags}
            for spec in registry.list():
                if tagset & set(spec.tags):
                    seen.add(spec.name)
                    specs.append(spec)
        else:
            specs = list(registry.list())
        self._specs: tuple = tuple(specs)  # 冻结快照

    # -- 观测 ------------------------------------------------------------------

    @property
    def registry(self) -> ToolRegistry:
        """底层活注册表（执行器用；schema 导出仍走快照）。"""
        return self._registry

    def names(self) -> List[str]:
        """工具名（按名排序，与 openai_schema 同序）。"""
        return sorted(s.name for s in self._specs)

    def get(self, name: str) -> Optional[ToolSpec]:
        for spec in self._specs:
            if spec.name == str(name):
                return spec
        return None

    def __len__(self) -> int:
        return len(self._specs)

    # -- 三格式导出（对齐 AstrBot ToolSet.openai/anthropic/google_schema） -------

    def openai_schema(self) -> List[Dict[str, Any]]:
        """OpenAI function calling 格式；按名排序保 prompt-cache 前缀。"""
        result: List[Dict[str, Any]] = []
        for spec in sorted(self._specs, key=lambda s: s.name):
            func_def: Dict[str, Any] = {"type": "function", "function": {"name": spec.name}}
            if spec.description:
                func_def["function"]["description"] = spec.description
            func_def["function"]["parameters"] = synthesize_schema(spec)
            result.append(func_def)
        return result

    def anthropic_schema(self) -> List[Dict[str, Any]]:
        """Anthropic tool_use 格式；对象根校验（非 object 根抛 ValueError，
        AstrBot 同语义）。"""
        result: List[Dict[str, Any]] = []
        for spec in self._specs:
            input_schema = {"type": "object"}
            params = synthesize_schema(spec)
            if params:
                if params.get("type", "object") != "object":
                    raise ValueError(
                        "Anthropic tool '%s' input schema must have an object root." % spec.name)
                input_schema.update(copy.deepcopy(params))
                input_schema.setdefault("properties", {})
                input_schema.setdefault("required", [])
            tool_def: Dict[str, Any] = {"name": spec.name, "input_schema": input_schema}
            if spec.description:
                tool_def["description"] = spec.description
            result.append(tool_def)
        return result

    def google_schema(self) -> Dict[str, Any]:
        """Google GenAI functionDeclarations 格式（Gemini 兼容转换见上）。"""
        declarations = []
        for spec in self._specs:
            decl: Dict[str, Any] = {"name": spec.name}
            if spec.description:
                decl["description"] = spec.description
            decl["parameters"] = _convert_google_schema(synthesize_schema(spec))
            declarations.append(decl)
        return {"functionDeclarations": declarations}


__all__ = ["ToolSetAdapter", "synthesize_schema", "OPENAI_NAME_LIMIT"]