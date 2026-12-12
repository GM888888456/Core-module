# -*- coding: utf-8 -*-
"""作用域守卫：谁能在哪儿写、能看见什么。

三条规则（P2 定死，后面只能加不能松）：

1. **写**：终端（``terminal``）是知识库的 owner，可写任意作用域；其他模块只能写
   ``scope_type=module`` 且 ``scope_id=自己``，以及（如果显式给 grant）自己的私聊/群聊。
   「模块调了 add 就默认能写全局」是明确禁止的——那正是群聊私密信息外泄的路径。
2. **读**：``global`` 对所有人可见（全局知识的用处就在这），其余作用域必须
   ``scope_type + scope_id`` 精确命中调用方的可见集合；不做「类型级放开」。
3. **不存在 ≠ 越权**：读取时如果知识不可见，一律按 ``NotFound`` 处理，不告诉调用方
   「有这条但你没权限」，避免用存在性试探出别人的群聊内容。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from .enums import KnowledgeScope, coerce
from .errors import ScopeDenied

__all__ = ["TRUSTED_CALLERS", "ScopeGrant", "ScopeGuard"]

#: 可以把知识写到任意作用域的调用方。新增调用方之前先想清楚它会不会写群聊私密内容。
TRUSTED_CALLERS = ("terminal", "admin", "system")


@dataclass(frozen=True)
class ScopeGrant:
    """给某个非 owner 模块的显式授权（例如「可以在群 123 里记东西」）。"""

    scope_type: str
    scope_id: str = ""

    def __post_init__(self):
        object.__setattr__(self, "scope_type",
                           coerce(KnowledgeScope, self.scope_type, "grant.scope_type").value)
        object.__setattr__(self, "scope_id", str(self.scope_id or ""))


def _grants(grants) -> tuple:
    items = []
    for grant in grants or ():
        if isinstance(grant, ScopeGrant):
            items.append(grant)
        elif isinstance(grant, dict):
            items.append(ScopeGrant(grant.get("scope_type", ""), grant.get("scope_id", "")))
        elif isinstance(grant, (tuple, list)) and len(grant) >= 1:
            items.append(ScopeGrant(grant[0], grant[1] if len(grant) > 1 else ""))
        else:
            raise ValueError("看不懂的 scope grant：%r" % (grant,))
    return tuple(items)


class ScopeGuard:
    def __init__(self, trusted: Iterable[str] = TRUSTED_CALLERS):
        self.trusted_callers = tuple(str(item) for item in trusted)

    # ── 身份 ──────────────────────────────────────────────────────
    def is_trusted(self, caller: str) -> bool:
        return str(caller or "").strip().lower() in self.trusted_callers

    # ── 写 ────────────────────────────────────────────────────────
    def check_write(self, caller: str, scope_type: str, scope_id: str = "") -> None:
        scope = coerce(KnowledgeScope, scope_type, "scope_type")
        name = str(caller or "").strip().lower()
        if self.is_trusted(name):
            return
        if scope is KnowledgeScope.GLOBAL:
            raise ScopeDenied("模块 %s 不能写全局知识（global）" % (name or "?"))
        if scope is KnowledgeScope.MODULE and str(scope_id or "") == name:
            return
        raise ScopeDenied(
            "模块 %s 只能写 scope_type=module 且 scope_id=%s 的知识，收到 %s/%s"
            % (name or "?", name or "<自己>", scope.value, scope_id or "")
        )

    # ── 读 ────────────────────────────────────────────────────────
    def visible_sql(self, caller: str, grants=None) -> tuple:
        """返回 ``(where 片段, 参数)``；owner 返回空片段（不过滤）。

        片段形如 ``(scope_type='global' OR (scope_type=? AND scope_id=?))``，
        直接拼进 WHERE，值全部走占位符。
        """
        name = str(caller or "").strip().lower()
        if self.is_trusted(name):
            return "", []
        clauses = ["scope_type = ?", "(scope_type = ? AND scope_id = ?)"]
        params = [KnowledgeScope.GLOBAL.value, KnowledgeScope.MODULE.value, name]
        for grant in _grants(grants):
            clauses.append("(scope_type = ? AND scope_id = ?)")
            params.extend([grant.scope_type, grant.scope_id])
        return "(" + " OR ".join(clauses) + ")", params

    def visible(self, row, caller: str, grants=None) -> bool:
        """单行判定（用于 get / history 这类按 id 取回后再校验的路径）。

        ``row`` 可以是 dict，也可以是访问日志这种带 ``knowledge_*`` 前缀的连接结果。
        """
        if not row:
            return False
        name = str(caller or "").strip().lower()
        if self.is_trusted(name):
            return True
        getter = row.get if hasattr(row, "get") else (lambda key, default=None: row[key])
        scope_type = str(getter("scope_type", "") or "")
        scope_id = str(getter("scope_id", "") or "")
        if scope_type == KnowledgeScope.GLOBAL.value:
            return True
        if scope_type == KnowledgeScope.MODULE.value and scope_id == name:
            return True
        for grant in _grants(grants):
            if grant.scope_type == scope_type and grant.scope_id == scope_id:
                return True
        return False
