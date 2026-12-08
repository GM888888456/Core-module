# -*- coding: utf-8 -*-
"""NEXORA 领域模块包（方案 5.2–5.5）：四领域原生迁入。

落点说明：本包是领域逻辑的**唯一权威实现**（domain module autonomy）——
纯计算、无 AstrBot / FastAPI / 网络依赖，路由层（finance_routes / health_routes /
company_routes / relations_routes）与插件侧只通过本包的公开 API 协作。

子域划分（避免名称误映射，方案 ⑤）：

- ``banking``        Banking/Finance 领域（5.2）：Ledger.apply() 唯一资金变更入口、
                     整数分金额、append-only 流水、quote→authorize→execute→receipt 命令链。
- ``relationship``   Identity&Relationship 领域（5.3）：people/relationships/interactions/
                     events、统一 person_id、RelationshipChanged 领域事件。
- ``healthcare``     Healthcare 领域（5.4）：hospital/catalog/period/endocrine 纯计算、
                     治疗命令链、health:read scope、模拟/真实医疗 mode 隔离。
- ``market``         Market 子域（5.5）：PriceBook/目录/城市系数/缓存 → MarketService，
                     只答「有什么/报价/来源/时间」，**不扣款**；网络请求进 Worker。
- ``company``        Company（企业）子域（5.5）：GROUP/部门/人员/招聘/经营报表/企业文化。
                     ⚠️ market ≠ company：两个独立子域、独立 DOMAIN 常量、独立 scope，
                     任何「市场=公司」的映射都是错误。

统一 ID（ids.py）：person_id/entity_id 跨模块唯一，只由 Identity&Relationship 领域
（或平台身份注册处）铸造；其他模块一律 ``reference_*`` 只读引用，不得自造。

授权 API 协作：各模块给出 ``*_SCOPE`` 常量与 ``require_*`` 纯函数，与
``amo_data.permissions.require_domain_scope`` / ``auth.require_scope`` 的
scope 命名（``data:write:*`` / ``data:read:*`` / ``domain:`` 前缀）保持一致；
路由层把 Principal 传进来即可，领域层不感知 FastAPI。
"""

from amo_data.domains import banking, company, healthcare, ids, market, relationship

#: 领域注册表：域名 → 模块。跨域路由/授权按这里取 scope 前缀。
DOMAIN_REGISTRY = {
    banking.DOMAIN: banking,
    relationship.DOMAIN: relationship,
    healthcare.DOMAIN: healthcare,
    market.DOMAIN: market,
    company.DOMAIN: company,
}

#: 跨域协作 scope 契约（与 amo_data.permissions / auth 的命名对齐）。
SCOPE_CONTRACT = {
    "banking:write": "Banking 域写（Ledger.apply / 命令链 execute）",
    "banking:read": "Banking 域读（余额/流水重算）",
    "data:write:relationship": "Relationship 域写（people/edges/interactions）",
    "data:read:relationship": "Relationship 域读",
    healthcare.HEALTH_READ_SCOPE: "健康数据读取（health_records 等一律 PRIVATE）",
    healthcare.HEALTH_WRITE_SCOPE: "健康数据写入",
    "market:read": "Market 目录/报价只读（Quote API）",
    "company:read": "Company 域读",
    "company:write": "Company 域写（人员/招聘/部门，带 reality_mode/verification）",
}

__all__ = [
    "DOMAIN_REGISTRY",
    "SCOPE_CONTRACT",
    "banking",
    "company",
    "healthcare",
    "ids",
    "market",
    "relationship",
]