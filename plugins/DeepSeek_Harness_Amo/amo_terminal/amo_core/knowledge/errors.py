# -*- coding: utf-8 -*-
"""AKC 的错误类型。

分三类，调用方按需区分：

- ``KnowledgeUnavailable``：知识库没起来（P1 的 FAILED/DEGRADED 之外）——调用方应**降级不报错**；
- ``ValidationError`` / ``NotFound``：调用方参数问题——属于 bug，该暴露；
- ``ScopeDenied`` / ``ProtectionError``：越权——必须拦，而且消息要能看懂谁被拦了。

刻意不继承 ``Exception`` 以外的东西：AKC 是旁路服务，抛出去也必须能被
``except Exception`` 兜住，不能把聊天主流程带崩。
"""

from __future__ import annotations

__all__ = [
    "KnowledgeError",
    "KnowledgeUnavailable",
    "NotFound",
    "ProtectionError",
    "ScopeDenied",
    "ValidationError",
]


class KnowledgeError(RuntimeError):
    """AKC 所有错误的基类。"""


class KnowledgeUnavailable(KnowledgeError):
    """知识库不可用（未初始化 / 初始化失败）。"""


class ValidationError(KnowledgeError, ValueError):
    """字段非法：枚举值、空内容、越界、不允许修改的字段。"""


class NotFound(KnowledgeError, LookupError):
    """知识不存在（或对当前调用方不可见时也走这里，避免泄漏存在性）。"""


class ScopeDenied(KnowledgeError, PermissionError):
    """作用域越权：写别人的群、写全局、读不该读的。"""


class ProtectionError(KnowledgeError, PermissionError):
    """保护级别拦写：IMMUTABLE 只读，PROTECTED / 外部权威需走指定入口。"""
