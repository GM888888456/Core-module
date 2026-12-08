# -*- coding: utf-8 -*-
"""ContextServices —— Terminal 运行逻辑迁入 NEXORA 的显式注入边界（方案 5.1 ①）。

Terminal 的 ContextMixin 依赖三样宿主东西：
1. ``self.cfg_int/cfg_str``（AstrBot 配置读取）；
2. ``astrbot.api.logger``（AstrBot 日志）；
3. Star 生命周期（``self._turn_budgets``、``_draw_live``、db 等挂在插件实例上）。

本模块把它们收敛成显式服务对象：核心算法（context_core/persona_models/
behavior_policy/context_budget/memory_lifecycle）只接收这些接口，不再
import astrbot、不再依赖混入顺序。宿主（AstrBot 插件、NEXORA Runtime、
测试替身）各自实现协议后注入。
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, Mapping, Optional, Protocol


# ---------------------------------------------------------------------------
# 协议：宿主只需要提供这些能力
# ---------------------------------------------------------------------------
class ConfigSource(Protocol):
    """配置读取（替代 self.cfg_int / self.cfg_str）。"""

    def get_int(self, key: str, default: int = 0) -> int: ...

    def get_str(self, key: str, default: str = "") -> str: ...


class LoggerSource(Protocol):
    """日志（替代 astrbot.api.logger）。"""

    def debug(self, msg: str) -> None: ...

    def info(self, msg: str) -> None: ...

    def warning(self, msg: str) -> None: ...

    def error(self, msg: str) -> None: ...


class KVStore(Protocol):
    """键值存储（替代 self.db.kv_get/kv_set）。"""

    def kv_get(self, key: str, default: Any = None) -> Any: ...

    def kv_set(self, key: str, value: Any) -> None: ...


class EventSink(Protocol):
    """事件持久化出口：人格短时状态由 Runtime 缓存，落盘走事件（方案 5.1 ②）。"""

    def emit(self, event_type: str, payload: Mapping[str, Any]) -> None: ...


class RecallSource(Protocol):
    """记忆召回源（替代 _memory_hub / _data_memory_recall / _data_platform_recall）。

    实现方自行决定走能力层、数据平台还是本地兜底；nexora 核心只认这个接口。
    """

    async def should_recall(self, text: str, private: bool) -> bool: ...

    async def recall(
        self,
        uid: str,
        text: str,
        limit: int,
        scope: str = "private",
        group_id: str = "",
    ) -> list: ...


class PersonaFactSource(Protocol):
    """人格事实源：事实来自 data 平台（方案 5.1 ②），不是 Terminal 内存。"""

    def load_profile(self) -> Mapping[str, Any]: ...


Clock = Callable[[], float]


# ---------------------------------------------------------------------------
# 内置实现：无宿主环境下的安全默认
# ---------------------------------------------------------------------------
class NullConfig:
    """全部走默认值；测试与离线评测用。"""

    def get_int(self, key: str, default: int = 0) -> int:
        return int(default)

    def get_str(self, key: str, default: str = "") -> str:
        return str(default)


class MappingConfig:
    """dict 即配置：{"context_budget_tokens": 4000, ...}。"""

    def __init__(self, data: Optional[Mapping[str, Any]] = None):
        self._data = dict(data or {})

    def get_int(self, key: str, default: int = 0) -> int:
        try:
            return int(self._data.get(key, default))
        except (TypeError, ValueError):
            return int(default)

    def get_str(self, key: str, default: str = "") -> str:
        val = self._data.get(key, default)
        return default if val is None else str(val)


class StdLogger(LoggerSource):
    """标准库日志适配（AstrBot logger 的同构替身）。"""

    def __init__(self, name: str = "nexora"):
        self._log = logging.getLogger(name)

    def debug(self, msg: str) -> None:
        self._log.debug(msg)

    def info(self, msg: str) -> None:
        self._log.info(msg)

    def warning(self, msg: str) -> None:
        self._log.warning(msg)

    def error(self, msg: str) -> None:
        self._log.error(msg)


class SilentLogger(LoggerSource):
    def debug(self, msg: str) -> None:  # noqa: D102
        pass

    def info(self, msg: str) -> None:  # noqa: D102
        pass

    def warning(self, msg: str) -> None:  # noqa: D102
        pass

    def error(self, msg: str) -> None:  # noqa: D102
        pass


class MemoryKV:
    """进程内 KV；Runtime 重启即清空（生产注入真实 db）。"""

    def __init__(self, data: Optional[Dict[str, Any]] = None):
        self._data: Dict[str, Any] = dict(data or {})

    def kv_get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, default)

    def kv_set(self, key: str, value: Any) -> None:
        self._data[key] = value


class ListEventSink:
    """事件留在内存里，供离线评测/调试读取。"""

    def __init__(self) -> None:
        self.events: list = []

    def emit(self, event_type: str, payload: Mapping[str, Any]) -> None:
        self.events.append({"type": str(event_type), "payload": dict(payload or {})})


# ---------------------------------------------------------------------------
# 注入容器
# ---------------------------------------------------------------------------
@dataclass
class ContextServices:
    """一次运行环境的显式服务集合。核心模块只碰这里，不碰宿主实例。

    - config/logger：替代 cfg_int 与 AstrBot logger；
    - kv：替代 self.db.kv_*；
    - recall：替代记忆 hub（能力层/数据平台/兜底由实现方封装）；
    - persona_facts：人格事实来自 data 平台；
    - events：短时状态落盘出口；
    - clock：可注入假时钟做离线评测；
    - turn_state：替代挂在 Star 实例上的每轮状态（_turn_budgets/_draw_live 等），
      由 Runtime 持有并随生命周期清理。
    """

    config: ConfigSource = field(default_factory=NullConfig)
    logger: LoggerSource = field(default_factory=SilentLogger)
    kv: Optional[KVStore] = None
    recall: Optional[RecallSource] = None
    persona_facts: Optional[PersonaFactSource] = None
    events: Optional[EventSink] = None
    clock: Clock = time.time
    turn_state: Dict[str, Any] = field(default_factory=dict)

    # -- 便捷读取（保持 Terminal 语义） ----------------------------------
    def cfg_int(self, key: str, default: int = 0) -> int:
        try:
            return self.config.get_int(key, default)
        except Exception:
            return int(default)

    def cfg_str(self, key: str, default: str = "") -> str:
        try:
            return self.config.get_str(key, default)
        except Exception:
            return str(default)

    def log_debug(self, msg: str) -> None:
        try:
            self.logger.debug(msg)
        except Exception:
            pass

    def kv_get(self, key: str, default: Any = None) -> Any:
        if self.kv is None:
            return default
        try:
            return self.kv.kv_get(key, default)
        except Exception:
            return default

    def kv_set(self, key: str, value: Any) -> None:
        if self.kv is None:
            return
        try:
            self.kv.kv_set(key, value)
        except Exception:
            pass

    def emit(self, event_type: str, payload: Optional[Mapping[str, Any]] = None) -> None:
        """人格/行为事件落盘：Runtime 缓存 + 事件持久化的统一入口。"""
        if self.events is None:
            return
        try:
            self.events.emit(event_type, dict(payload or {}))
        except Exception:
            self.log_debug("[nexora] 事件落盘失败（忽略）: %s" % event_type)

    def now(self) -> float:
        try:
            return float(self.clock())
        except Exception:
            return time.time()


def build_services(
    *,
    config: Optional[ConfigSource] = None,
    logger: Optional[LoggerSource] = None,
    kv: Optional[KVStore] = None,
    recall: Optional[RecallSource] = None,
    persona_facts: Optional[PersonaFactSource] = None,
    events: Optional[EventSink] = None,
    clock: Optional[Clock] = None,
) -> ContextServices:
    """宿主接线入口：AstrBot 适配器 / NEXORA Runtime 各自构造后调用。"""
    return ContextServices(
        config=config or NullConfig(),
        logger=logger or SilentLogger(),
        kv=kv,
        recall=recall,
        persona_facts=persona_facts,
        events=events,
        clock=clock or time.time,
    )