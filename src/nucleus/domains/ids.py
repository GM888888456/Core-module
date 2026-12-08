# -*- coding: utf-8 -*-
"""统一 ID 方案（方案 5.2–5.5 公共底座）。

规则：

1. **跨模块唯一**：person_id / entity_id 全平台唯一，由本模块的 ``IdRegistry``
   （或平台身份注册处）铸造；前缀标明类别，杜绝「医疗又发一个 P-xxx」。
2. **只引用不铸造**：其他模块（Finance/Medical/Market/Company）拿到 person_id /
   entity_id 后一律走 ``reference_*`` 做格式校验与引用，**不得**自己拼一个
   ``"P-" + ...`` 塞进数据里——那会绕过唯一性登记。
3. **兼容存量**：legacy 导入（终端 UID 图、插件旧库）允许显式传入既有 ID，
   但必须过 ``validate_id`` 格式校验，并登记进 registry 防碰撞。

前缀约定（与 RelationshipStore / finance_routes 现网格式一致）::

    P-   人（person）           R-   关系边（relationship edge）
    E-   组织/实体（entity）    I-   互动（interaction）
    EV-  社交事件（social event）
    A-   银行账户（account）    TX-  账本流水（transaction）
    QU-  报价（quote）          AZ-  授权（authorization）
    RC-  回执（receipt）        TR-  治疗（treatment）
    MQ-  医疗报价（medical quote）
"""

from __future__ import annotations

import re
import threading
import uuid
from dataclasses import dataclass, field

#: 前缀 → 类别。铸造与校验共用这一份。
ID_PREFIXES = {
    "P": "person",
    "E": "entity",
    "R": "relationship",
    "I": "interaction",
    "EV": "social_event",
    "A": "account",
    "TX": "transaction",
    "QU": "quote",
    "AZ": "authorization",
    "RC": "receipt",
    "TR": "treatment",
    "MQ": "medical_quote",
}

_ID_RE = re.compile(r"^(P|E|R|I|EV|A|TX|QU|AZ|RC|TR|MQ)-[0-9a-zA-Z]{4,32}$")

#: 进程内唯一性登记（铸造过的 ID 不再二次发出）。持久层（DB 主键）是最终裁判，
#: 这里是领域层的快速防线：同进程内两个模块各自 mint 不会撞号。
_registry_lock = threading.RLock()
_minted: set[str] = set()


def new_id(prefix: str) -> str:
    """铸造一个带前缀的唯一 ID（uuid4 hex16，与现网 P-/R-/E-/I- 格式一致）。"""
    prefix = str(prefix or "").upper()
    if prefix not in ID_PREFIXES:
        raise ValueError("unknown id prefix: %r" % prefix)
    with _registry_lock:
        while True:
            value = "%s-%s" % (prefix, uuid.uuid4().hex[:16])
            if value not in _minted:
                _minted.add(value)
                return value


def validate_id(value, prefix: str | None = None) -> bool:
    """格式校验；``prefix`` 给定时还要求类别匹配。"""
    text = str(value or "").strip()
    if not _ID_RE.match(text):
        return False
    if prefix is not None:
        return text.startswith(str(prefix).upper() + "-")
    return True


def register_existing(value: str) -> bool:
    """登记外部传入的合法存量 ID（legacy 导入），防后续铸造碰撞。"""
    text = str(value or "").strip()
    if not validate_id(text):
        return False
    with _registry_lock:
        _minted.add(text)
    return True


def category_of(value: str) -> str | None:
    text = str(value or "").strip()
    head = text.split("-", 1)[0].upper()
    return ID_PREFIXES.get(head)


# ---- 其他模块的只读引用入口（只校验、不铸造） -------------------------------

def reference_person_id(person_id: str) -> str:
    """Finance/Medical/Market/Company 引用 person_id 的唯一合法入口。"""
    text = str(person_id or "").strip()
    if not validate_id(text, "P"):
        raise ValueError("invalid person_id reference: %r" % person_id)
    return text


def reference_entity_id(entity_id: str) -> str:
    text = str(entity_id or "").strip()
    if not validate_id(text, "E"):
        raise ValueError("invalid entity_id reference: %r" % entity_id)
    return text


@dataclass
class IdRegistry:
    """可选的显式登记处（路由层/测试注入用）；模块级 ``_minted`` 是默认防线。"""

    known: set[str] = field(default_factory=set)

    def mint(self, prefix: str) -> str:
        value = new_id(prefix)
        self.known.add(value)
        return value

    def absorb(self, value: str) -> bool:
        if validate_id(value):
            self.known.add(str(value).strip())
            register_existing(value)
            return True
        return False

    def __contains__(self, value: object) -> bool:
        return str(value) in self.known


__all__ = [
    "ID_PREFIXES", "new_id", "validate_id", "register_existing", "category_of",
    "reference_person_id", "reference_entity_id", "IdRegistry",
]