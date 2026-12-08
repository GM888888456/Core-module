# -*- coding: utf-8 -*-
"""fusion 统一 ID 守卫：person_id/entity_id 跨模块唯一，ids 铸造、他模块只引用。

规则来源（domains/ids.py 模块 docstring + domains/__init__.py 统一 ID 段）：

1. person_id / entity_id 全平台唯一，**只由 ids 模块铸造**；
2. 其他模块（banking/healthcare/market/company）拿到 ID 后一律走
   ``ids.reference_person_id`` / ``ids.reference_entity_id`` 只读引用，
   **不得自造**（自己拼 "P-xxx" 会绕过唯一性登记）；
3. fusion 层做两件事（纯校验/登记，**不铸造、不修改领域模块**）：

   - ``assert_person_reference`` / ``assert_entity_reference``：跨模块入口断言，
     委托 ids.reference_*（只校验格式，不通过即抛 ``FusionIdentityError``）；
   - ``ReferenceGuard``：引用登记处。经 reference_* 校验过的 person/entity id
     在此登记；跨模块 payload 里出现**未登记**的 person/entity id 即判违反
     引用策略（疑似绕过 ids 自造），供路由层/测试做断言工具。

纪律：纯计算、无 IO、无网络、无 FastAPI 依赖（与 domains 同纪律）。
"""

from __future__ import annotations

import threading
from typing import Any

from ..domains import ids

# ---------------------------------------------------------------------------
# 字段名 → ID 前缀契约（跨模块 payload 的 ID 字段命名约定）
# ---------------------------------------------------------------------------

#: payload 字段名 → ids 前缀。扫描时按字段名精确匹配（不做模糊猜测），
#: 未收录的字段一律跳过——宁可漏检也不误报。
ID_FIELD_PREFIXES: dict[str, str] = {
    # 人 / 组织（统一 ID，只引用）
    "person_id": "P", "payer_person_id": "P", "subject_id": "P", "object_id": "P",
    "confirmed_by_person_id": "P",
    "entity_id": "E",
    # 关系域
    "relation_id": "R", "interaction_id": "I", "event_id": "EV",
    # banking 域
    "account_id": "A", "tx_id": "TX", "quote_id": "QU", "authorization_id": "AZ",
    "auth_id": "AZ", "receipt_id": "RC",
    # healthcare 域
    "treatment_id": "TR", "medical_quote_id": "MQ",
}

#: 字段类别：person/entity 之外的 ID 字段只做格式校验，不做登记强制。
_REFERENCE_KINDS = {"P": "person", "E": "entity"}


class FusionIdentityError(ValueError):
    """统一 ID 守卫拒绝的一次引用（格式不对/未登记/自造嫌疑）。"""


# ---------------------------------------------------------------------------
# 引用断言（委托 ids.reference_*，只校验、不铸造）
# ---------------------------------------------------------------------------

def assert_person_reference(person_id: Any) -> str:
    """跨模块引用 person_id 的 fusion 入口断言。

    走 ``ids.reference_person_id``（唯一合法引用入口）；非法即抛
    ``FusionIdentityError``。**不铸造新 ID**——铸造只在 ids/关系域发生。
    """
    try:
        return ids.reference_person_id(person_id)
    except ValueError as exc:
        raise FusionIdentityError(str(exc)) from exc


def assert_entity_reference(entity_id: Any) -> str:
    """跨模块引用 entity_id 的 fusion 入口断言（同上，走 reference_entity_id）。"""
    try:
        return ids.reference_entity_id(entity_id)
    except ValueError as exc:
        raise FusionIdentityError(str(exc)) from exc


# ---------------------------------------------------------------------------
# payload 扫描（纯函数）
# ---------------------------------------------------------------------------

def _walk(node: Any, out: list[dict[str, str]]) -> None:
    """递归收集 payload 中命中 ID_FIELD_PREFIXES 的字段（dict/list 嵌套都进）。"""
    if isinstance(node, dict):
        for key, value in node.items():
            prefix = ID_FIELD_PREFIXES.get(str(key))
            if prefix is not None and value not in (None, ""):
                out.append({"field": str(key), "value": str(value).strip(),
                            "prefix": prefix})
            _walk(value, out)
    elif isinstance(node, (list, tuple)):
        for item in node:
            _walk(item, out)


def validate_payload_ids(payload: Any) -> list[dict[str, Any]]:
    """扫描跨模块 payload 的 ID 字段格式（纯函数，不抛异常）。

    返回违规记录 ``[{"field", "value", "expected_prefix", "category"}, ...]``；
    空列表 = 全部合规。嵌套 dict/list 递归扫描。
    """
    found: list[dict[str, str]] = []
    _walk(payload, found)
    violations: list[dict[str, Any]] = []
    for row in found:
        if not ids.validate_id(row["value"], row["prefix"]):
            violations.append({
                "field": row["field"], "value": row["value"],
                "expected_prefix": row["prefix"],
                "category": ids.ID_PREFIXES.get(row["prefix"], ""),
            })
    return violations


# ---------------------------------------------------------------------------
# 引用登记处（"只引用不铸造"的断言工具）
# ---------------------------------------------------------------------------

class ReferenceGuard:
    """fusion 级 person/entity 引用登记处。

    用法：路由层在铸造/引入 person 时 ``observe_person``；此后任何跨模块
    payload 经 ``check_payload`` 扫描，person/entity 字段里的 ID 必须已登记，
    否则判 ``unregistered_references``（疑似他模块自造 ID、绕过 ids 唯一性登记）。

    纯内存 + RLock；无 IO。登记只进不出（ID 终身唯一，不回收）。
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._persons: set[str] = set()
        self._entities: set[str] = set()

    # ---- 登记（必须经 reference_* 校验，等价于"合法引用才准入"） ----

    def observe_person(self, person_id: Any) -> str:
        pid = assert_person_reference(person_id)
        with self._lock:
            self._persons.add(pid)
        return pid

    def observe_entity(self, entity_id: Any) -> str:
        eid = assert_entity_reference(entity_id)
        with self._lock:
            self._entities.add(eid)
        return eid

    def is_known_person(self, person_id: Any) -> bool:
        with self._lock:
            return str(person_id or "").strip() in self._persons

    def is_known_entity(self, entity_id: Any) -> bool:
        with self._lock:
            return str(entity_id or "").strip() in self._entities

    @property
    def known_person_count(self) -> int:
        with self._lock:
            return len(self._persons)

    @property
    def known_entity_count(self) -> int:
        with self._lock:
            return len(self._entities)

    # ---- 策略检查（纯函数式报告，不抛异常） ----

    def check_payload(self, payload: Any) -> dict[str, Any]:
        """对跨模块 payload 做统一 ID 策略检查。

        返回 ``{"ok", "violations", "unregistered_references"}``：

        - ``violations``：格式违规（validate_payload_ids）；
        - ``unregistered_references``：person/entity 字段里出现**未经
          reference_* 登记**的 ID——违反「ids 铸造、他模块只引用」策略；
        - ``ok`` 为 True 当且仅当两者皆空。
        """
        found: list[dict[str, str]] = []
        _walk(payload, found)
        violations = validate_payload_ids(payload)
        unregistered: list[dict[str, str]] = []
        with self._lock:
            for row in found:
                kind = _REFERENCE_KINDS.get(row["prefix"])
                if kind is None:
                    continue
                if not ids.validate_id(row["value"], row["prefix"]):
                    continue  # 已计入 violations，不重复报
                known = (row["value"] in self._persons if kind == "person"
                         else row["value"] in self._entities)
                if not known:
                    unregistered.append({"field": row["field"],
                                         "value": row["value"], "kind": kind})
        return {
            "ok": not violations and not unregistered,
            "violations": violations,
            "unregistered_references": unregistered,
        }


__all__ = [
    "ID_FIELD_PREFIXES", "FusionIdentityError",
    "assert_person_reference", "assert_entity_reference",
    "validate_payload_ids", "ReferenceGuard",
]