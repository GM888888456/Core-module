# -*- coding: utf-8 -*-
"""保护级别守卫：核心人格、身份、核心关系不能被普通学习覆盖。

规则（对应需求第九节）：

- ``immutable``：任何写入路径都拒绝，包括「修订入口」。核心人格/身份/核心关系属于这级，
  真正的修改只能走它们原有的受保护配置，AKC 里存的是只读副本。
- ``protected``：普通写入拒绝，只有显式 ``allow_protected=True`` 的入口（未来的面板/人工修订）
  能改。
- ``authority=external``：世界观词条这类「权威在别处」的引用，同样按 protected 处理——
  改 AKC 里的引用不该变成改权威数据。
- ``normal``：放行。

注意：这里只判「这条知识能不能被改」，不判「谁在改」——身份与作用域的事在 scope_guard。
"""

from __future__ import annotations

from .enums import KnowledgeAuthority, KnowledgeProtection
from .errors import ProtectionError

__all__ = ["ProtectionGuard"]


class ProtectionGuard:
    def check_mutation(self, row, *, operation: str = "update",
                       allow_protected: bool = False) -> None:
        if not row:
            return
        getter = row.get if hasattr(row, "get") else (lambda key, default=None: row[key])
        knowledge_id = str(getter("id", "") or "")
        protection = str(getter("protection", KnowledgeProtection.NORMAL.value) or "normal")
        authority = str(getter("authority", KnowledgeAuthority.INTERNAL.value) or "internal")

        if protection == KnowledgeProtection.IMMUTABLE.value:
            raise ProtectionError(
                "知识 %s 是 immutable（核心人格/身份/核心关系），普通学习与修订都不允许修改。"
                % knowledge_id
            )
        if protection == KnowledgeProtection.PROTECTED.value and not allow_protected:
            raise ProtectionError(
                "知识 %s 是 protected：只能通过指定修订入口（allow_protected=True）更新，"
                "当前操作 %s 被拒。" % (knowledge_id, operation)
            )
        if authority == KnowledgeAuthority.EXTERNAL.value and not allow_protected:
            raise ProtectionError(
                "知识 %s 的权威来源在外部（authority=external，如世界观词条），"
                "AKC 里这条只是引用，不能由学习流程改写。" % knowledge_id
            )

    def check_create(self, protection: str, authority: str, *, allow_protected: bool = False) -> None:
        """创建时也不许普通调用方凭空造 immutable / 外部权威的条目。"""
        if protection == KnowledgeProtection.IMMUTABLE.value and not allow_protected:
            raise ProtectionError("immutable 知识只能由受保护配置创建，普通写入不允许")
        if protection == KnowledgeProtection.PROTECTED.value and not allow_protected:
            raise ProtectionError("protected 知识只能由受保护配置创建，普通写入不允许")
        if authority == KnowledgeAuthority.EXTERNAL.value and not allow_protected:
            raise ProtectionError("authority=external 的知识只能由引用导入流程创建")
