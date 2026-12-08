# -*- coding: utf-8 -*-
"""Company（企业）子域（方案 5.5）：集团组织 / 人员 / 招聘 / 经营报表 / 企业文化。

⚠️ **Company ≠ Market**：本模块是企业组织子域（DOMAIN="company"）；
市场价格/目录/报价在 ``market.py``（DOMAIN="market"）。两个子域独立存在，
禁止名称误映射（方案 ⑤）：公司不报价，市场不开人。

从 Market 插件（company.py / company_live.py 的纯数据部分）原生迁入：
GROUP / 部门 / 人员名册 / 招聘 / 经营报表 / 企业文化，全部纯函数，
不落库、不发消息、不联网。

硬约束（方案 ④）：

1. 所有写入记录带治理标记：``reality_mode``（REAL_WORLD_SOURCE /
   FICTIONAL_CANON / FICTIONAL_PROPOSAL / USER_ASSERTED / TOOL_OBSERVED，
   与 finance_routes 同词汇表）与 ``verification``（默认 UNCONFIRMED）。
2. 人员一律引用**统一 person_id**（ids.reference_person_id）：Company 域
   不铸造 P-/E- ID，只登记「这个人属于哪个部门、什么岗位」。
3. 经营报表（营收/毛利/预算）由部门数据纯计算，不编数。
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any

from amo_data.domains import ids

DOMAIN = "company"
READ_SCOPE = "company:read"
WRITE_SCOPE = "company:write"

#: reality_mode 词汇表（与平台 finance/company 路由一致）。
REALITY_MODES = frozenset({
    "REAL_WORLD_SOURCE", "FICTIONAL_CANON", "FICTIONAL_PROPOSAL",
    "USER_ASSERTED", "TOOL_OBSERVED",
})
DEFAULT_REALITY_MODE = "USER_ASSERTED"
DEFAULT_VERIFICATION = "UNCONFIRMED"

GROUP: dict[str, Any] = {
    "name": "智慧幻方科技集团",
    "short": "智脑",
    "slogan": "智慧幻方，智慧无量",
    "since": 2019,
    "hq": "贵阳·观山湖（总部）",
    "branch": "京都·海淀（分部）",
    "business": "智能算力基础设施、大模型训练与推理服务、政企行业解决方案、自研推理芯片与整机",
    "chair": "沈心沫",
    "vice": ["林致远（常务副总裁·分管经营）", "周慕之（高级副总裁·分管技术）"],
    "board": ["董事长 沈心沫", "董事 沈卫兰（家族代表・不参与经营）",
              "独立董事 陆宗铭", "独立董事 何书棠"],
    "headcount": 3733,
}

CULTURE: dict[str, Any] = {
    "brand": "智慧幻方，智慧无量",
    "manifesto": "让世界充满 AI，让 AI 改变世界",
    "spirit": "以智慧探索未知，以创新突破边界，以科技创造未来",
    "mission": "让世界充满 AI",
    "vision": "让 AI 改变世界",
    "values": [
        {"name": "求真", "note": "算力和模型都可以迭代，事实不能"},
        {"name": "探索", "note": "未知是集团的日常业务"},
        {"name": "创造", "note": "不只用 AI，还要造 AI"},
        {"name": "协作", "note": "人与智能体、部门与生态，开放共建"},
        {"name": "责任", "note": "科技向善，每行代码都要对人负责"},
    ],
    "pillars": [
        {"name": "智慧无量", "note": "让智慧像算力一样流动，规模没有上限"},
        {"name": "创新无界", "note": "不给技术设边界，跨行业去边界"},
        {"name": "技术至上", "note": "尊重代码与数据，用第一性原理解决问题"},
        {"name": "开放协作", "note": "模型、数据、生态，越用越开放"},
        {"name": "追求卓越", "note": "每天好百分之一，复利成壁垒"},
        {"name": "科技向善", "note": "AI 的方向，服务于人的福祉"},
    ],
    "internal_spirit": "不崇拜工具，不迷信模型，不设限于技术",
    "ai_org": [
        {"name": "研发 AI 协作", "note": "AI 进入研发全流程：编码、测试、评测、上线"},
        {"name": "管理 AI 辅助决策", "note": "经营决策有 AI 的数据与推演支撑"},
        {"name": "员工 AI 工作伙伴", "note": "每个员工都有自己的 AI 工作伙伴"},
        {"name": "统一智慧体协作网络", "note": "全集团智能体在统一网络上协作，智慧流动"},
    ],
}

#: 部门骨架（迁自 company.py DEPARTMENTS 的口径：id/名称/职责/负责人/编制/
#: 月度营收/毛利/预算）。人员名册运行时由人员登记填充。
DEPARTMENTS: list[dict[str, Any]] = [
    {"id": "rd", "name": "研发部", "duty": "模型训练/推理引擎/芯片", "head": "周慕之",
     "headcount": 860, "budget": 2100.0, "revenue": 0.0, "gross": 0.0},
    {"id": "compute", "name": "算力运营部", "duty": "机房/集群/租赁", "head": "林致远",
     "headcount": 420, "budget": 980.0, "revenue": 1650.0, "gross": 0.42},
    {"id": "solution", "name": "政企解决方案部", "duty": "行业交付/售前", "head": "汤瑾",
     "headcount": 310, "budget": 760.0, "revenue": 1240.0, "gross": 0.35},
    {"id": "data", "name": "数据平台部", "duty": "数据平台/评测/标注", "head": "文竹",
     "headcount": 240, "budget": 520.0, "revenue": 380.0, "gross": 0.30},
    {"id": "hr", "name": "人力资源部", "duty": "编制/招聘/绩效", "head": "范允之",
     "headcount": 34, "budget": 180.0, "revenue": 0.0, "gross": 0.0},
    {"id": "finance_dept", "name": "财务融资部", "duty": "预算/核算/融资", "head": "顾清源",
     "headcount": 46, "budget": 260.0, "revenue": 0.0, "gross": 0.0},
]


class CompanyError(ValueError):
    """Company 子域拒绝的一次写入。"""


def _governed(record: dict[str, Any], *, reality_mode: str | None = None,
              verification: str | None = None) -> dict[str, Any]:
    """补治理标记：reality_mode / verification 缺省给保守值。"""
    mode = str(reality_mode or record.get("reality_mode") or DEFAULT_REALITY_MODE)
    if mode not in REALITY_MODES:
        raise CompanyError("未知 reality_mode: %r" % reality_mode)
    out = dict(record)
    out["reality_mode"] = mode
    out["verification"] = str(verification or record.get("verification")
                               or DEFAULT_VERIFICATION)
    out["updated_at"] = time.time()
    return out


@dataclass
class StaffMember:
    """部门人员登记。``person_id`` 只引用统一 ID，Company 域不铸造。"""

    staff_id: str
    dept_id: str
    person_id: str            # ids.reference_person_id 校验过的 P-/E- ID
    post: str
    level: str = ""
    salary: float = 0.0       # 万元/月
    perf: float = 0.0
    reality_mode: str = DEFAULT_REALITY_MODE
    verification: str = DEFAULT_VERIFICATION
    hired_at: float = field(default_factory=time.time)

    def as_dict(self) -> dict[str, Any]:
        return {
            "staff_id": self.staff_id, "dept_id": self.dept_id,
            "person_id": self.person_id, "post": self.post, "level": self.level,
            "salary": self.salary, "perf": self.perf,
            "reality_mode": self.reality_mode, "verification": self.verification,
            "hired_at": self.hired_at,
        }


class CompanyDomain:
    """企业子域服务：部门 / 人员 / 招聘 / 经营报表 / 企业文化。

    与 Market 子域零共享：这里没有价格、没有报价、没有目录；
    那里没有部门、没有人员、没有报表。
    """

    def __init__(self, departments: list[dict[str, Any]] | None = None) -> None:
        self._lock = threading.RLock()
        self._departments: dict[str, dict[str, Any]] = {
            str(d["id"]): _governed(dict(d)) for d in (departments or DEPARTMENTS)
        }
        self._staff: dict[str, StaffMember] = {}

    # ---- 部门 ----

    def departments(self) -> list[dict[str, Any]]:
        with self._lock:
            return [_governed(dict(d)) for d in self._departments.values()]

    def department(self, dept_id: str) -> dict[str, Any] | None:
        with self._lock:
            dept = self._departments.get(str(dept_id or ""))
        return _governed(dict(dept)) if dept else None

    def update_department(self, dept_id: str, *, reality_mode: str | None = None,
                          verification: str | None = None,
                          **fields: Any) -> dict[str, Any]:
        with self._lock:
            dept = self._departments.get(str(dept_id or ""))
            if dept is None:
                raise CompanyError("unknown department: %r" % dept_id)
            dept.update(fields)
            updated = _governed(dept, reality_mode=reality_mode,
                                verification=verification)
            self._departments[dept_id] = updated
        return updated

    # ---- 人员（只引用统一 person_id） ----

    def hire(self, dept_id: str, person_id: str, post: str, level: str = "",
             salary: float = 0.0, reality_mode: str | None = None,
             verification: str | None = None) -> StaffMember:
        dept = self.department(dept_id)
        if dept is None:
            raise CompanyError("unknown department: %r" % dept_id)
        pid = ids.reference_person_id(person_id)   # 统一 ID：只引用，不铸造
        member = StaffMember(
            staff_id=ids.new_id("E"), dept_id=str(dept_id), person_id=pid,
            post=str(post or ""), level=str(level or ""),
            salary=float(salary or 0.0),
            **{"reality_mode": str(reality_mode or DEFAULT_REALITY_MODE),
               "verification": str(verification or DEFAULT_VERIFICATION)},
        )
        if member.reality_mode not in REALITY_MODES:
            raise CompanyError("未知 reality_mode: %r" % reality_mode)
        with self._lock:
            self._staff[member.staff_id] = member
        return member

    def fire(self, staff_id: str, reason: str = "") -> StaffMember:
        with self._lock:
            member = self._staff.get(str(staff_id or ""))
            if member is None:
                raise CompanyError("unknown staff: %r" % staff_id)
            member.verification = "REJECTED"
            member.reality_mode = DEFAULT_REALITY_MODE
        return member

    def staff_of(self, dept_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            rows = list(self._staff.values())
        if dept_id:
            rows = [m for m in rows if m.dept_id == str(dept_id)]
        return [m.as_dict() for m in rows]

    def recruitable(self, dept_id: str) -> list[dict[str, Any]]:
        """在招岗位（编制 - 在编）。"""
        dept = self.department(dept_id)
        if dept is None:
            return []
        onboard = len(self.staff_of(dept_id))
        gap = max(0, int(dept.get("headcount") or 0) - onboard)
        return [{
            "dept_id": dept_id, "post": dept.get("duty", ""),
            "need": gap, "budget": dept.get("budget"),
        }] if gap else []

    # ---- 经营报表（纯计算，不编数） ----

    def monthly_report(self) -> dict[str, Any]:
        """月度经营报表：营收/毛利/预算消耗，全部由部门数据算出。"""
        with self._lock:
            depts = [dict(d) for d in self._departments.values()]
        revenue = sum(float(d.get("revenue") or 0.0) for d in depts)
        gross = sum(float(d.get("revenue") or 0.0) * float(d.get("gross") or 0.0)
                    for d in depts)
        budget = sum(float(d.get("budget") or 0.0) for d in depts)
        headcount = sum(int(d.get("headcount") or 0) for d in depts)
        return _governed({
            "group": GROUP["name"],
            "revenue": round(revenue, 2),
            "gross_profit": round(gross, 2),
            "gross_margin": round(gross / revenue, 4) if revenue else 0.0,
            "budget": round(budget, 2),
            "budget_usage": round(budget / revenue, 4) if revenue else None,
            "headcount": headcount,
            "unit": "万元/月",
        }, reality_mode="FICTIONAL_CANON", verification="CONFIRMED_BY_ADMIN")

    # ---- 企业文化 ----

    def culture(self) -> dict[str, Any]:
        return dict(CULTURE)

    def president_cognition(self, chair: str = "") -> dict[str, Any]:
        name = str(chair or GROUP.get("chair") or "她")
        return {
            "name": name,
            "title": "%s 总裁" % GROUP["name"],
            "slogan": CULTURE["brand"],
            "manifesto": CULTURE["manifesto"],
            "spirit": CULTURE["spirit"],
            "mission": CULTURE["mission"],
            "vision": CULTURE["vision"],
            "pillars": [p["name"] for p in CULTURE["pillars"]],
            "values": [v["name"] for v in CULTURE["values"]],
        }


def require_company_read(scopes: frozenset[str] | set[str]) -> None:
    if READ_SCOPE in scopes or "admin:*" in scopes:
        return
    raise PermissionError("insufficient_scope: 需要 %s" % READ_SCOPE)


def require_company_write(scopes: frozenset[str] | set[str]) -> None:
    if WRITE_SCOPE in scopes or "admin:*" in scopes:
        return
    raise PermissionError("insufficient_scope: 需要 %s" % WRITE_SCOPE)


__all__ = [
    "DOMAIN", "READ_SCOPE", "WRITE_SCOPE", "REALITY_MODES",
    "DEFAULT_REALITY_MODE", "DEFAULT_VERIFICATION",
    "GROUP", "CULTURE", "DEPARTMENTS", "CompanyError",
    "StaffMember", "CompanyDomain",
    "require_company_read", "require_company_write",
]