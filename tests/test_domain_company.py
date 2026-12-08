# -*- coding: utf-8 -*-
"""company 领域测试：与 market 的独立性（DOMAIN/scope）、GROUP/部门/人员/
招聘/经营报表/企业文化，以及治理标记（reality_mode/verification）。

断言基于 src/nucleus/domains/company.py 真实 API。
"""
import pytest

from nucleus.domains import company, ids, market


@pytest.fixture
def domain():
    return company.CompanyDomain()


class TestConstants:
    def test_domain_and_scopes(self):
        assert company.DOMAIN == "company"
        assert company.READ_SCOPE == "company:read"
        assert company.WRITE_SCOPE == "company:write"
        assert company.DEFAULT_REALITY_MODE == "USER_ASSERTED"
        assert company.DEFAULT_VERIFICATION == "UNCONFIRMED"

    def test_market_company_independence(self):
        # 两个独立子域：不同 DOMAIN 常量、不同 scope，互不引用
        assert company.DOMAIN != market.DOMAIN
        company_domains = {company.DOMAIN}
        market_domains = {market.DOMAIN}
        assert company_domains.isdisjoint(market_domains)
        assert not (set(company.REALITY_MODES) & {"market"})

    def test_require_company_read_write(self):
        company.require_company_read({"company:read"})
        company.require_company_write({"company:write"})
        company.require_company_read({"admin:*"})
        with pytest.raises(PermissionError):
            company.require_company_read(set())
        with pytest.raises(PermissionError):
            company.require_company_write({"company:read"})


class TestGroupAndCulture:
    def test_group_profile(self):
        assert company.GROUP["name"] == "智慧幻方科技集团"
        assert company.GROUP["chair"] == "沈心沫"
        assert company.GROUP["since"] == 2019

    def test_culture(self, domain):
        culture = domain.culture()
        assert culture["brand"] == "智慧幻方，智慧无量"
        assert len(culture["values"]) == 5
        assert len(culture["pillars"]) == 6
        # 返回副本：改它不污染模块常量
        culture["brand"] = "tampered"
        assert company.CULTURE["brand"] == "智慧幻方，智慧无量"

    def test_president_cognition(self, domain):
        cog = domain.president_cognition()
        assert cog["name"] == company.GROUP["chair"]
        assert "总裁" in cog["title"]
        assert "求真" in cog["values"]
        named = domain.president_cognition("沈心沫")
        assert named["name"] == "沈心沫"


class TestDepartments:
    def test_default_departments_governed(self, domain):
        depts = domain.departments()
        assert len(depts) == len(company.DEPARTMENTS) == 6
        rd = domain.department("rd")
        assert rd["name"] == "研发部"
        assert rd["reality_mode"] == "USER_ASSERTED"      # 治理标记缺省保守
        assert rd["verification"] == "UNCONFIRMED"
        assert domain.department("nope") is None

    def test_update_department(self, domain):
        updated = domain.update_department("rd", headcount=900,
                                           reality_mode="FICTIONAL_CANON")
        assert updated["headcount"] == 900
        assert updated["reality_mode"] == "FICTIONAL_CANON"
        assert domain.department("rd")["headcount"] == 900
        with pytest.raises(company.CompanyError):
            domain.update_department("nope", headcount=1)
        with pytest.raises(company.CompanyError):
            domain.update_department("rd", reality_mode="NOT_A_MODE")


class TestStaff:
    def test_hire_references_unified_person_id(self, domain):
        pid = ids.new_id("P")
        member = domain.hire("rd", pid, "推理引擎工程师", level="P7", salary=3.5)
        assert member.staff_id.startswith("E-")     # Company 域不铸造 P-，只发 E-
        assert member.person_id == pid
        assert member.dept_id == "rd" and member.post == "推理引擎工程师"
        assert member.reality_mode == "USER_ASSERTED"
        assert member.verification == "UNCONFIRMED"
        assert domain.staff_of("rd")[0]["post"] == "推理引擎工程师"

    def test_hire_rejects_bad_input(self, domain):
        with pytest.raises(company.CompanyError):
            domain.hire("nope", ids.new_id("P"), "岗位")        # 未知部门
        with pytest.raises(ValueError):
            domain.hire("rd", "selfmade-person", "岗位")        # 非法 person_id
        with pytest.raises(ValueError):
            domain.hire("rd", ids.new_id("E"), "岗位")          # 实体 ID 不能当人
        with pytest.raises(company.CompanyError):
            domain.hire("rd", ids.new_id("P"), "岗位", reality_mode="BOGUS_MODE")

    def test_fire_marks_rejected(self, domain):
        member = domain.hire("rd", ids.new_id("P"), "工程师")
        fired = domain.fire(member.staff_id, reason="毕业")
        assert fired.verification == "REJECTED"
        assert fired.reality_mode == "USER_ASSERTED"
        with pytest.raises(company.CompanyError):
            domain.fire("E-ghost")

    def test_staff_of_filter(self, domain):
        p1, p2 = ids.new_id("P"), ids.new_id("P")
        domain.hire("rd", p1, "工程师")
        domain.hire("hr", p2, "招聘")
        assert len(domain.staff_of("rd")) == 1
        assert len(domain.staff_of()) == 2
        assert domain.staff_of("finance_dept") == []

    def test_recruitable_gap(self, domain):
        rd_headcount = next(d["headcount"] for d in company.DEPARTMENTS
                            if d["id"] == "rd")
        for i in range(2):
            domain.hire("rd", ids.new_id("P"), "工程师")
        posts = domain.recruitable("rd")
        assert len(posts) == 1
        assert posts[0]["need"] == rd_headcount - 2     # 编制 - 在编
        assert domain.recruitable("nope") == []
        # 编制招满 → 无在招岗位
        domain2 = company.CompanyDomain(departments=[
            {"id": "tiny", "name": "五人部", "headcount": 1, "budget": 10.0}])
        domain2.hire("tiny", ids.new_id("P"), "员工")
        assert domain2.recruitable("tiny") == []


class TestMonthlyReport:
    def test_report_pure_computation(self, domain):
        report = domain.monthly_report()
        # 全部由部门数据算出，不编数（默认 DEPARTMENTS 口径）
        assert report["revenue"] == 3270.0        # 1650 + 1240 + 380
        assert report["gross_profit"] == 1241.0   # 1650*.42 + 1240*.35 + 380*.30
        assert report["budget"] == 4800.0
        assert report["headcount"] == 1910        # 860+420+310+240+34+46
        assert report["unit"] == "万元/月"
        assert report["group"] == company.GROUP["name"]
        assert report["reality_mode"] == "FICTIONAL_CANON"
        assert report["verification"] == "CONFIRMED_BY_ADMIN"

    def test_report_follows_department_changes(self, domain):
        domain.update_department("compute", revenue=0.0, gross=0.0)
        report = domain.monthly_report()
        assert report["revenue"] == 1620.0        # 3270 - 1650
        assert report["gross_profit"] == pytest.approx(548.0)  # 1241 - 693