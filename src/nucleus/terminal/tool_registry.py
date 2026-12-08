# -*- coding: utf-8 -*-
"""Tool Registry / Tool Executor（方案 5.1 ⑦）。

Terminal 的 action_library（行为指引）、commands（指令处理）、零散工具函数
迁出为显式的 Tool 体系：

- ``ToolSpec``：工具描述（名称/参数/超时/标签/.handler）；
- ``ToolRegistry``：注册、查询、列举；支持从「命令字典」批量适配
  （commands.py 的 CommandMixin handler → ToolSpec）；
- ``ToolExecutor``：带超时与错误分类的执行器，返回结构化结果
  （错误分类沿用 provider_router 的 ERROR_KINDS 口径）；
- ``action_library_hint``：动作库指引作为普通工具注册（吃瓜/追问/怀疑/
  共情/起哄/吐槽/撒娇的场景指引，build_hint 逻辑逐段保留）。
"""
from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Mapping, Optional

# ---------------------------------------------------------------------------
# 错误分类（与 provider_router.ERROR_KINDS 同口径）
# ---------------------------------------------------------------------------
ERROR_KINDS = (
    "tool_not_found",
    "timeout",
    "invalid_args",
    "provider_unavailable",
    "capability_not_supported",
    "invalid_output",
    "unknown",
)

_ERROR_PATTERNS = (
    ("timeout", ("timeout", "timed out", "超时", "deadline")),
    ("invalid_args", ("invalid", "missing", "required", "参数")),
    ("provider_unavailable", ("unavailable", "connection", "refused", "502", "503")),
    ("capability_not_supported", ("not support", "unsupported", "不支持")),
    ("invalid_output", ("invalid", "empty", "schema", "无法解析")),
)


def classify_error(exc: BaseException) -> str:
    # 修复（2026-12-08，Agent001 钉桩）：原式 "%s: %s" % (...).lower() 对 tuple
    # 调 .lower() 必抛 AttributeError，错误分类路径全灭；括号归位后整串小写。
    text = ("%s: %s" % (type(exc).__name__, exc)).lower()
    for kind, patterns in _ERROR_PATTERNS:
        if any(p in text for p in patterns):
            return kind
    return "unknown"


# ---------------------------------------------------------------------------
# ToolSpec / Registry
# ---------------------------------------------------------------------------
ToolHandler = Callable[..., Any]


@dataclass
class ToolSpec:
    name: str
    description: str = ""
    parameters: Mapping[str, str] = field(default_factory=dict)  # 参数名 → 说明
    #: JSON Schema 形态的参数表（function-calling 硬需求，agent 集成层 20261208）。
    #: 缺省 None = 未提供（现有 parameters 映射保持不动，向后兼容；
    #: agent.agent_toolset.synthesize_schema 负责 None 时的最小 schema 合成）。
    parameters_schema: Optional[Mapping[str, Any]] = None
    handler: Optional[ToolHandler] = None
    timeout_s: float = 30.0
    tags: tuple = ()
    async_mode: bool = True   # handler 是 async 还是 sync

    def to_manifest(self) -> Dict[str, Any]:
        manifest = {
            "name": self.name,
            "description": self.description,
            "parameters": dict(self.parameters),
            "tags": list(self.tags),
            "timeout_s": self.timeout_s,
        }
        if self.parameters_schema is not None:
            # 仅在显式提供时落清单（保持旧清单形状不变，向后兼容）
            manifest["parameters_schema"] = dict(self.parameters_schema)
        return manifest


class ToolRegistry:
    """工具注册表。AstrBot commands、action_library、宿主自带工具都注册进来。"""

    def __init__(self) -> None:
        self._tools: Dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> ToolSpec:
        if not spec.name:
            raise ValueError("ToolSpec.name required")
        self._tools[spec.name] = spec
        return spec

    def unregister(self, name: str) -> None:
        self._tools.pop(str(name), None)

    def get(self, name: str) -> Optional[ToolSpec]:
        return self._tools.get(str(name))

    def list(self, tag: str = "") -> List[ToolSpec]:
        tools = list(self._tools.values())
        if tag:
            tools = [t for t in tools if tag in t.tags]
        return tools

    def manifest(self, tag: str = "") -> List[Dict[str, Any]]:
        return [t.to_manifest() for t in self.list(tag)]

    # -- 适配 Terminal 的 commands.py ---------------------------------------
    def register_commands(self, handlers: Mapping[str, ToolHandler]) -> int:
        """把命令字典 {"/name": async handler} 批量注册为工具。

        Terminal CommandMixin._handle_command 的分发表即此结构；
        handler 统一收 (event_view, **args)，返回文本或 dict。
        """
        count = 0
        for raw_name, handler in (handlers or {}).items():
            name = str(raw_name).lstrip("/")
            if not name or not callable(handler):
                continue
            is_async = asyncio.iscoroutinefunction(handler)
            self.register(ToolSpec(
                name=name,
                description="Terminal command /%s" % name,
                parameters={"event_view": "消息视图 dict"},
                handler=handler,
                tags=("command",),
                async_mode=is_async,
            ))
            count += 1
        return count


@dataclass
class ToolResult:
    ok: bool
    output: Any = None
    error_kind: str = ""
    error: str = ""
    elapsed_s: float = 0.0
    tool: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok, "tool": self.tool,
            "output": self.output if self.ok else None,
            "error_kind": self.error_kind, "error": self.error[:300],
            "elapsed_s": round(self.elapsed_s, 3),
        }


class ToolExecutor:
    """执行器：超时控制 + 错误分类 + 结构化结果。不抛异常给主链。"""

    def __init__(self, registry: ToolRegistry, *, default_timeout: float = 30.0):
        self.registry = registry
        self.default_timeout = float(default_timeout)

    async def execute(self, name: str, event_view: Optional[Mapping[str, Any]] = None,
                      **args: Any) -> ToolResult:
        spec = self.registry.get(name)
        if spec is None or spec.handler is None:
            return ToolResult(ok=False, tool=name, error_kind="tool_not_found",
                              error="no tool registered: %s" % name)
        started = time.time()
        timeout = float(spec.timeout_s or self.default_timeout)
        try:
            if spec.async_mode and asyncio.iscoroutinefunction(spec.handler):
                output = await asyncio.wait_for(
                    spec.handler(event_view or {}, **args), timeout=timeout)
            else:
                # 同步 handler 放进线程，避免阻塞事件循环
                output = await asyncio.wait_for(
                    asyncio.to_thread(spec.handler, event_view or {}, **args),
                    timeout=timeout)
            return ToolResult(ok=True, output=output, tool=name,
                              elapsed_s=time.time() - started)
        except asyncio.TimeoutError:
            return ToolResult(ok=False, tool=name, error_kind="timeout",
                              error="timeout after %.1fs" % timeout,
                              elapsed_s=time.time() - started)
        except Exception as exc:  # noqa: BLE001
            return ToolResult(ok=False, tool=name, error_kind=classify_error(exc),
                              error=str(exc), elapsed_s=time.time() - started)


# ---------------------------------------------------------------------------
# 动作库（action_library.build_hint 逐段迁移，作为普通工具）
# ---------------------------------------------------------------------------
ACTION_GUIDANCE: Dict[str, Dict[str, Any]] = {
    "吃瓜追问": {
        "scenario": "对方说了没头没尾的事、提到某个人或某件事但没说全",
        "guidance": "像真人朋友一样好奇地打听细节，不要总结点评",
        "keywords": ("帮过", "人家", "朋友", "认识", "有个人", "上次", "其实"),
    },
    "追问细节": {
        "scenario": "对方讲了个开头就停顿或吊胃口",
        "guidance": "顺着他的话头催他往下讲后续，保持对话连贯",
        "keywords": ("然后", "后来", "结果", "接着"),
    },
    "半信半疑": {
        "scenario": "对方说得很离谱、吹牛或者显得太假",
        "guidance": "表达自然的怀疑和不信，反问或吐槽他，不要当真",
        "keywords": ("居然", "竟然", "不可能", "真的", "骗你", "吹牛"),
    },
    "接软的": {
        "scenario": "对方感到委屈、疲惫、丧气、自嘲或难受",
        "guidance": "接一句温暖轻柔的话，多共情体谅，严禁讲大道理或当人生导师",
        "keywords": ("算了", "累", "烦", "没意思", "没人", "不配", "难受", "撑不住"),
    },
    "起哄": {
        "scenario": "对方分享好事、炫耀成果或庆祝开心事",
        "guidance": "跟着热闹起哄、夸他或者要他请客，带动气氛",
        "keywords": ("搞定", "买了", "拿到", "升职", "赢了", "过了", "发了", "成了"),
    },
    "跟着骂": {
        "scenario": "对方在吐槽或抱怨某人某事的不公",
        "guidance": "站在他这边同仇敌忾一起吐槽，不要客观分析",
        "keywords": ("气死", "凭什么", "受不了", "过分", "离谱"),
    },
    "撒娇": {
        "scenario": "对方瞒着你的事情被你发现了，或者对方主动夸你哄你",
        "guidance": "带点小性子撒娇娇嗔，表达亲近，不要生硬",
        "keywords": ("瞒着", "夸你", "好看", "喜欢你", "真乖"),
    },
}

_GENERAL_RULES = """【对话反应指南】
- 针对对方的话自然接茬：好奇时追问，离谱时怀疑，疲惫时接软的，开心时起哄，被惹恼时同仇敌忾。
- 绝不评价对方说话方式，绝不当裁判下评语，绝不讲大道理。
- 【严禁泄露】这是你内心的行为指导，绝不可在回复中输出任何动作分类名（如"半信半疑"、"吃瓜追问"等），绝不可输出括号说明，绝不可展示心理活动，直接说出你要说的自然口语！"""


def action_library_hint(text: str, rng: Optional[random.Random] = None) -> str:
    """生成自然口吻的行为引导段落（Terminal action_library.build_hint 原逻辑）。"""
    msg = str(text or "")
    matched = []
    for name, item in ACTION_GUIDANCE.items():
        if any(w in msg for w in item["keywords"]):
            matched.append((name, item))
    if not matched:
        return "\n" + _GENERAL_RULES
    r = rng or random
    selected = r.sample(matched, min(2, len(matched)))
    advice_lines = []
    for name, item in selected:
        advice_lines.append("- 面对【%s】：%s。" % (item["scenario"], item["guidance"]))
    hint = "\n".join([
        "【对话反应指南】",
        *advice_lines,
        "- 保持真人自然的简短接话风格，严禁讲大道理或下评语。",
        "- 【严厉警告】严禁在你的回复中包含上述任何分类名、标签或提示词说明，"
        "禁止输出心理活动，只输出你脱口而出的真实台词！",
    ])
    return "\n" + hint


def register_default_tools(registry: ToolRegistry) -> ToolRegistry:
    """默认工具集：动作库指引。宿主再注册自己的命令/工具。"""
    def _hint_tool(event_view: Mapping[str, Any], text: str = "") -> str:
        body = text or str((event_view or {}).get("message_str") or "")
        return action_library_hint(body)

    registry.register(ToolSpec(
        name="action_hint",
        description="对话反应指引（吃瓜/追问/怀疑/共情/起哄/吐槽/撒娇）",
        parameters={"text": "对方消息原文"},
        handler=_hint_tool,
        tags=("behavior", "prompt"),
        async_mode=False,
    ))
    return registry