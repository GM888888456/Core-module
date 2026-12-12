# -*- coding: utf-8 -*-
"""账本引擎：纯计算，不碰网络、不碰 AstrBot。

这里只有一件事：**钱怎么变**。所有金额变动都经由 `Ledger.apply()`，返回新的账本
状态和一条流水，不做任何 IO，方便单独测。

设计原则：

1. **余额永远等于流水之和。** 每次变更都追加一条流水，不从余额倒推。
2. **扣款失败不抛异常。** 返回 `ok=False` 和差多少，让上层决定怎么说。
3. **金额用「分」存整数。** 浮点数记账迟早差一分，这一分会被用户看到。
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import datetime
from typing import Any

try:  # 金额的十进制底座（F002/F004）
    from . import money as _money
except ImportError:  # 直接按文件加载时
    import money as _money  # type: ignore

# ---------------------------------------------------------------------------
# 常量：价格与税率
# ---------------------------------------------------------------------------

#: 默认物价（元）。面板可改，改完立即生效；这里只是初值。
DEFAULT_PRICES: dict[str, float] = {
    "奶茶": 18.0, "咖啡": 28.0, "早餐": 12.0, "午餐": 32.0, "晚餐": 38.0,
    "外卖": 35.0, "地铁": 4.0, "打车": 28.0, "零食": 15.0, "水果": 22.0,
    "挂号": 50.0, "买药": 60.0, "门诊": 320.0, "输液": 480.0,
    "住院": 12000.0, "手术": 8000.0, "体检": 600.0,
    "泡面": 5.0, "食堂": 15.0, "酸菜鱼": 50.0, "火锅": 90.0,
    "电影": 55.0, "奶茶聚会": 60.0, "网购": 180.0, "化妆品": 320.0,
    "水电": 180.0, "燃气": 60.0, "物业": 300.0, "网费": 100.0, "话费": 50.0,
}

#: 城市档位：房租与基础生活成本。终端可以从天气插件的城市推，推不到用默认。
CITY_TIERS: dict[str, dict[str, Any]] = {
    "一线": {"rent": 4800, "food_day": 110, "transport": 400, "base": 42000},
    "新一线": {"rent": 3200, "food_day": 90, "transport": 300, "base": 25000},
    "二线": {"rent": 2200, "food_day": 75, "transport": 250, "base": 15000},
    "三线": {"rent": 1400, "food_day": 60, "transport": 180, "base": 9000},
}

#: 人格里没写月薪时，按城市档位取的平均月薪（税前，2025 年城镇单位就业人员口径取整）。
#: 这是「市面上的平均」，不是最低工资——她要过日子，不是生存挑战。
AVERAGE_SALARY: dict[str, float] = {
    "一线": 13000.0, "新一线": 10000.0, "二线": 7800.0, "三线": 6000.0,
}

#: 城市名 → 档位。认不出就按二线。
CITY_LEVEL: dict[str, str] = {
    "北京": "一线", "上海": "一线", "广州": "一线", "深圳": "一线",
    "杭州": "新一线", "成都": "新一线", "武汉": "新一线", "南京": "新一线",
    "西安": "新一线", "苏州": "新一线", "重庆": "新一线", "天津": "新一线",
    "长沙": "新一线", "郑州": "新一线", "东莞": "新一线", "青岛": "新一线",
}

#: 个税（月度累进，起征点 5000）。简化成月算，不做年度汇算。
TAX_BRACKETS: tuple[tuple[float, float], ...] = (
    (3000.0, 0.03), (12000.0, 0.10), (25000.0, 0.20),
    (35000.0, 0.25), (55000.0, 0.30), (80000.0, 0.35), (float("inf"), 0.45),
)

#: 五险一金个人缴纳比例（常见配置）。
SOCIAL_RATES = {
    "养老": 0.08,
    "医疗": 0.02,
    "失业": 0.005,
    "公积金": 0.12,
}


def city_level(city: str) -> str:
    """城市名 → 档位。认不出按二线（保守，宁可少算工资）。"""
    text = str(city or "")
    for name, level in CITY_LEVEL.items():
        if name in text:
            return level
    return "二线"


def average_salary(city: str) -> float:
    """这座城市「平均月薪」大概多少（税前）。认不出的城市按二线。"""
    return float(AVERAGE_SALARY.get(city_level(city), AVERAGE_SALARY["二线"]))


def city_profile(city: str) -> dict[str, Any]:
    return dict(CITY_TIERS[city_level(city)])


def income_tax(taxable: float) -> float:
    """按月度累进算个税。`taxable` 是已经扣完五险一金和起征点的部分。

    F002：全程十进制、按分四舍五入。以前浮点累加，卡在「半分」上的工资会
    因为二进制表示差 1 分——这不是政策差异，只是浮点噪声。
    """
    zero = _money.q2(0)
    base = _money.to_decimal(taxable)
    if base is None or base <= zero:
        return 0.0
    remaining = _money.quantize(base)
    tax = zero
    lower = zero
    for cap, rate in TAX_BRACKETS:
        cap_value = _money.to_decimal(cap)        # inf → None，落在最后一档
        rate_value = _money.to_decimal(rate)
        if rate_value is None:
            break
        span = remaining if cap_value is None else min(remaining, cap_value - lower)
        if span <= zero:
            break
        tax += span * rate_value
        remaining -= span
        if cap_value is not None:
            lower = cap_value
        if remaining <= zero:
            break
    return float(_money.quantize(tax))


def payroll(gross: float, bonuses: float = 0.0) -> dict[str, Any]:
    """月薪 → 各项扣除与到手（F002：全程十进制，按分收口）。"""
    zero = _money.q2(0)
    gross_value = _money.q2(gross) or zero
    bonus_value = _money.q2(bonuses) or zero
    if gross_value < zero:
        gross_value = zero
    if bonus_value < zero:
        bonus_value = zero
    social: dict[str, float] = {}
    total = zero
    for name, rate in SOCIAL_RATES.items():
        rate_value = _money.to_decimal(rate) or zero
        amount = _money.quantize(gross_value * rate_value)
        social[name] = float(amount)
        total += amount
    taxable = gross_value - total - (_money.q2(5000) or zero) + bonus_value
    if taxable < zero:
        taxable = zero
    tax = _money.q2(income_tax(float(taxable))) or zero
    net = _money.quantize(gross_value + bonus_value - total - tax)
    return {
        "gross": float(gross_value),
        "bonus": float(bonus_value),
        "social": social,
        "social_total": float(total),
        "taxable": float(_money.quantize(taxable)),
        "tax": float(tax),
        "net": float(net),
    }


# ---------------------------------------------------------------------------
# 账本
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class Account:
    """一个账户。只有一个主账户在用，留着扩展（储蓄、医保个人账户）。"""

    name: str = "主账户"
    balance: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return {"name": self.name, "balance": round(self.balance, 2)}


@dataclass(slots=True)
class Ledger:
    """账本状态 + 变更逻辑。所有方法都是纯计算，返回新的 self。"""

    balance: float = 0.0
    savings: float = 0.0
    #: 是否自有住房/车：决定扣不扣房租/车贷
    own_house: bool = False
    own_car: bool = False
    #: 月供（有贷款时才有意义）
    mortgage: float = 0.0
    car_loan: float = 0.0
    #: 房/车的自动规划结果：own / rent / loan + 描述 + 每月金额
    house_kind: str = ""
    house_desc: str = ""
    house_rent: float = 0.0
    car_kind: str = ""
    car_desc: str = ""
    car_rent: float = 0.0
    #: 第一次规划的随机种子：定下来就不再换房换车
    asset_seed: str = ""
    #: 医保个人账户余额
    medical_account: float = 0.0
    #: 累计借用户的钱（她记着的账）
    owed_to_user: float = 0.0
    #: 本月已花（用于月结）
    month_spent: float = 0.0
    month_income: float = 0.0

    # ---- 查询 ----

    def snapshot(self) -> dict[str, Any]:
        return {
            "balance": round(self.balance, 2),
            "savings": round(self.savings, 2),
            "medical_account": round(self.medical_account, 2),
            "owed_to_user": round(self.owed_to_user, 2),
            "own_house": bool(self.own_house),
            "own_car": bool(self.own_car),
            "mortgage": round(self.mortgage, 2),
            "car_loan": round(self.car_loan, 2),
            "house_kind": str(self.house_kind or ""),
            "house_desc": str(self.house_desc or ""),
            "house_rent": round(self.house_rent, 2),
            "car_kind": str(self.car_kind or ""),
            "car_desc": str(self.car_desc or ""),
            "car_rent": round(self.car_rent, 2),
            "month_spent": round(self.month_spent, 2),
            "month_income": round(self.month_income, 2),
            "total": round(self.balance + self.savings, 2),
        }

    def can_afford(self, amount: float) -> bool:
        return self.balance >= max(0.0, float(amount)) - 1e-9

    # ---- 变更 ----

    def apply(self, amount: float, kind: str = "expense", reason: str = "",
              from_savings: bool = False) -> dict[str, Any]:
        """记一笔。`amount` 为正数，方向由 kind 决定。

        kind: income / expense / transfer_in / transfer_out / tax / refund
        """
        raw = _money.to_decimal(amount)
        if raw is None:
            return {"ok": False, "reason": "金额不对"}
        value = float(_money.quantize(abs(raw)))
        if value <= 0:
            return {"ok": False, "reason": "金额必须大于 0"}

        if kind in ("income", "transfer_in", "refund", "gift_in"):
            if kind == "transfer_in":
                self.owed_to_user = _money.add(self.owed_to_user, value)
            self.balance = _money.add(self.balance, value)
            if kind == "income":
                self.month_income = _money.add(self.month_income, value)
            return {
                "ok": True, "kind": kind, "amount": value,
                "balance": round(self.balance, 2),
                "reason": reason,
            }

        # 支出：先看主账户，不够再看储蓄（储蓄要显式允许）
        if self.balance + 1e-9 < value:
            if from_savings and self.savings + self.balance + 1e-9 >= value:
                short = _money.sub(value, self.balance)
                self.balance = 0.0
                self.savings = _money.sub(self.savings, short)
                return {
                    "ok": True, "kind": kind, "amount": value, "from_savings": short,
                    "balance": 0.0, "savings": round(self.savings, 2), "reason": reason,
                }
            return {
                "ok": False,
                "reason": "余额不足",
                "need": value,
                "balance": round(self.balance, 2),
                "short": round(value - self.balance, 2),
            }

        self.balance = _money.sub(self.balance, value)
        if kind == "expense":
            self.month_spent = _money.add(self.month_spent, value)
        return {
            "ok": True, "kind": kind, "amount": value,
            "balance": round(self.balance, 2),
            "reason": reason,
        }

    def settle_month(self, gross: float, bonuses: float = 0.0) -> dict[str, Any]:
        """月结：发工资、扣税、重置月度统计。"""
        pay = payroll(gross, bonuses)
        self.balance = _money.add(self.balance, pay["net"])
        self.medical_account = _money.add(
            self.medical_account, pay["social"]["医疗"]
        )
        self.month_income = _money.add(self.month_income, pay["net"])
        self.month_spent = 0.0
        return pay

    def credit_interest(self, amount: float) -> dict[str, Any]:
        """储蓄利息入账：只进储蓄，不动余额，也不算当月收入。"""
        raw = _money.to_decimal(amount)
        value = 0.0 if raw is None else float(_money.quantize(max(raw, _money.q2(0))))
        if value <= 0:
            return {"ok": False, "reason": "利息太小"}
        self.savings = _money.add(self.savings, value)
        return {"ok": True, "amount": value, "savings": round(self.savings, 2)}

    def repay_user(self, amount: float) -> dict[str, Any]:
        """还用户的钱。还不起就还一部分。"""
        raw = _money.to_decimal(amount)
        if raw is None:
            return {"ok": False, "reason": "金额不对"}
        owed = _money.q2(self.owed_to_user) or _money.q2(0)
        cash = _money.q2(self.balance) or _money.q2(0)
        value = float(_money.quantize(min(abs(raw), owed, cash)))
        if value <= 0:
            return {"ok": False, "reason": "没有可还的金额", "owed": self.owed_to_user}
        self.balance = _money.sub(self.balance, value)
        self.owed_to_user = _money.sub(self.owed_to_user, value)
        return {
            "ok": True, "paid": value,
            "balance": round(self.balance, 2),
            "remaining": round(self.owed_to_user, 2),
        }


# ---------------------------------------------------------------------------
# 固定支出
# ---------------------------------------------------------------------------


#: 房/车的取名池：同一个 seed 永远得到同一套，不会今天住这明天住那
HOUSE_POOL = ("花果园", "云岩小区", "金阳新苑", "南明雅苑", "观山湖公馆", "小车河畔")
HOUSE_PHASES = ("一期", "二期", "三期")
HOUSE_LAYOUTS = ("一室一厅", "两室一厅", "三室一厅", "三室两厅")
CAR_POOL = (("大众", "速腾"), ("丰田", "卡罗拉"), ("本田", "思域"),
            ("比亚迪", "秦PLUS"), ("吉利", "星瑞"), ("日产", "轩逸"))
#: 车的落地价基准（元）
CAR_PRICE = 128000.0


def monthly_loan(principal: float, annual_rate: float = 0.041, months: int = 360) -> float:
    """等额本息月供。principal<=0 返回 0（F002：十进制算，按分收口）。"""
    zero = _money.q2(0)
    principal_value = _money.q2(principal)
    if principal_value is None or principal_value <= zero:
        return 0.0
    try:
        months = int(months)
    except (TypeError, ValueError):
        return 0.0
    if months <= 0:
        return 0.0
    rate = _money.to_decimal(annual_rate)
    if rate is None:
        return 0.0
    rate = rate / 12
    if rate <= zero:
        return float(_money.quantize(principal_value / months))
    return float(_money.quantize(
        principal_value * rate / (1 - (1 + rate) ** (-months))))


def plan_assets(ledger: Ledger, city: str = "", salary: float = 0.0,
                force: bool = False, persona_car: str = "",
                persona_house: str = "") -> dict[str, Any]:
    """按工资和城市基准自动安排房和车，算出房租/月供。

    规则（用户定的）：
    - ``own_house/own_car`` = 全款：不扣房贷/房租，描述后缀「自」；
    - 没勾：工资够 → 贷款买，后缀「贷」，月供按房价七成、30 年、4.1% 算；
      工资不够 → 租，后缀「租」，租金按当地基准。
    结果写回 ledger，并返回本次规划（方便面板显示）。
    """
    profile = city_profile(city)
    rent_base = float(profile.get("rent") or 2000.0)
    house_price = round(rent_base * 260.0, 2)      # 房价按「20 年租金」估
    try:
        salary = float(salary or 0.0)
    except (TypeError, ValueError):
        salary = 0.0

    if not ledger.asset_seed:
        # 种子里带一点不可预测性：第一次定下来就固定，之后不再换房换车
        ledger.asset_seed = "%s|%.0f|%d" % (str(city or ""), salary, int(rent_base * 37))
    seed = str(ledger.asset_seed)
    chooser = random.Random("amo-assets:" + seed)

    house = chooser.choice(HOUSE_POOL)
    phase = chooser.choice(HOUSE_PHASES)
    room = "%d%02d" % (chooser.randint(3, 18), chooser.randint(1, 28))
    layout = chooser.choice(HOUSE_LAYOUTS)
    # 人格里写了的房/车优先：她开奔驰就不能被随机成比亚迪
    persona_house = str(persona_house or "").strip()
    persona_car = str(persona_car or "").strip()

    if ledger.own_house or (ledger.house_kind == "own" and not force):
        ledger.house_kind = "own"
        ledger.mortgage = 0.0
        ledger.house_rent = 0.0
        suffix = "自"
    elif ledger.house_kind == "loan" and not force:
        suffix = "贷"
    elif ledger.house_kind == "rent" and not force:
        suffix = "租"
    elif salary >= 12000 and (not force or ledger.mortgage > 0 or ledger.house_kind == "loan"):
        # 工资够：贷款买（首付三成、30 年）
        ledger.house_kind = "loan"
        ledger.mortgage = monthly_loan(house_price * 0.7)
        ledger.house_rent = 0.0
        suffix = "贷"
    elif salary >= 12000:
        ledger.house_kind = "loan"
        ledger.mortgage = monthly_loan(house_price * 0.7)
        ledger.house_rent = 0.0
        suffix = "贷"
    else:
        ledger.house_kind = "rent"
        ledger.mortgage = 0.0
        ledger.house_rent = round(rent_base, 2)
        suffix = "租"
    if persona_house:
        # 2026-11-26（用户口径）：她的是整座庄园（自有），不该被拼成
        # 「云顶山庄·1503·三室两厅·自」这种租房描述。自有房只留名字 + 自。
        owned_house = (suffix == "自") or ("庄园" in persona_house) or ("山庄" in persona_house)
        # 人格只写了小区名的话，再补门牌/户型，别只剩一个「南明区·小窝·自」
        if owned_house or "室" in persona_house or persona_house.count("·") >= 2:
            ledger.house_desc = "%s·%s" % (persona_house, suffix)
        else:
            ledger.house_desc = "%s·%s·%s·%s" % (persona_house, room, layout, suffix)
    else:
        ledger.house_desc = "%s·%s·%s·%s·%s" % (house, phase, room, layout, suffix)

    brand, model = chooser.choice(CAR_POOL)
    if ledger.own_car:
        ledger.car_kind = "own"
        ledger.car_loan = 0.0
        ledger.car_rent = 0.0
        car_suffix = "自"
    elif salary >= 9000:
        ledger.car_kind = "loan"
        ledger.car_loan = monthly_loan(CAR_PRICE * 0.7, annual_rate=0.045, months=60)
        ledger.car_rent = 0.0
        car_suffix = "贷"
    else:
        ledger.car_kind = "rent"
        ledger.car_loan = 0.0
        ledger.car_rent = 2600.0
        car_suffix = "租"
    if persona_car:
        ledger.car_desc = "%s·%s" % (persona_car, car_suffix)
    else:
        ledger.car_desc = "%s·%s·%s" % (brand, model, car_suffix)

    return {
        "house_desc": ledger.house_desc, "house_kind": ledger.house_kind,
        "house_rent": ledger.house_rent, "mortgage": ledger.mortgage,
        "car_desc": ledger.car_desc, "car_kind": ledger.car_kind,
        "car_rent": ledger.car_rent, "car_loan": ledger.car_loan,
        "house_price": house_price,
    }


def monthly_fixed(ledger: Ledger, prices: dict[str, float], city: str = "") -> list[dict[str, Any]]:
    """这个月必须交的钱。有房有车的项自动消失或减少。"""
    profile = city_profile(city)
    items: list[dict[str, Any]] = []

    # 房贷和房租是两件事：背着房贷就得按月还；没房贷才看房租。
    # 房租金额用规划出来的（按城市基准），不再让用户在面板上手填。
    if ledger.mortgage > 0:
        items.append({"name": "房贷", "amount": ledger.mortgage, "tier": "core"})
    elif ledger.house_rent > 0:
        items.append({"name": "房租", "amount": ledger.house_rent, "tier": "core"})
    elif not ledger.own_house:
        items.append({"name": "房租", "amount": float(profile["rent"]), "tier": "core"})

    # 订阅会员：视频、音乐（按月，价格可在 prices 里改）
    items.append({"name": "视频会员", "amount": float(prices.get("视频会员", 25)), "tier": "core"})
    items.append({"name": "音乐会员", "amount": float(prices.get("音乐会员", 15)), "tier": "core"})

    # 物业水电燃气网费：不论自有还是租，都要交
    items.append({"name": "物业", "amount": float(prices.get("物业", 300)), "tier": "core"})
    items.append({"name": "水电", "amount": float(prices.get("水电", 180)), "tier": "event"})
    items.append({"name": "燃气", "amount": float(prices.get("燃气", 60)), "tier": "event"})
    items.append({"name": "网费", "amount": float(prices.get("网费", 100)), "tier": "core"})
    items.append({"name": "话费", "amount": float(prices.get("话费", 50)), "tier": "core"})

    if ledger.car_loan > 0:
        items.append({"name": "车贷", "amount": ledger.car_loan, "tier": "core"})
        items.append({"name": "油费", "amount": 620.0, "tier": "event"})
        items.append({"name": "停车", "amount": 300.0, "tier": "event"})
    elif ledger.car_rent > 0:
        items.append({"name": "租车", "amount": ledger.car_rent, "tier": "core"})
        items.append({"name": "油费", "amount": 420.0, "tier": "event"})
    elif ledger.own_car:
        # 全款车不扣车贷，但保险油钱停车照旧
        items.append({"name": "车险", "amount": 420.0, "tier": "core"})
        items.append({"name": "油费", "amount": 620.0, "tier": "event"})
        items.append({"name": "停车", "amount": 300.0, "tier": "event"})

    return items


def run_fixed_expense(ledger: Ledger, items: list[dict[str, Any]], state: dict[str, Any],
                      now, max_attempts: int = 3, retry_gap_hours: float = 6.0):
    """逐项缴固定支出（F001，2026-12-02）。

    以前的写法是「这个月交过就不再交」：只要有一项因余额不足没缴上，
    整个月都不会再试，账上永远少几笔。现在每项单独记状态：
    - 已缴（paid）的项绝不重复扣；
    - 失败留 pending，隔 retry_gap_hours 再试，最多 max_attempts 次；
    - 全部 paid 才把 state["completed"] 置 True（调用方据此写 last_fixed）。
    返回 (paid_now, failed_now, changed)；纯函数，方便不装 astrbot 直接测。
    """
    stamp = now.isoformat(timespec="seconds")
    items_state = state.setdefault("items", {})
    paid_now: list[str] = []
    failed_now: list[str] = []
    changed = False
    for item in items or []:
        name = str((item or {}).get("name") or "").strip()
        if not name:
            continue
        amount = round(float((item or {}).get("amount") or 0), 2)
        record = items_state.get(name)
        if not isinstance(record, dict):
            # 金额在第一次尝试时就定下来：之后价格表再变也不改这个月的账单
            record = {"status": "pending", "retry_count": 0, "last_try": "", "amount": amount}
            items_state[name] = record
            changed = True
        if record.get("status") == "paid":
            continue
        record.setdefault("amount", amount)
        if int(record.get("retry_count") or 0) >= max_attempts:
            continue                        # 本月自动重试次数用完，仍留 pending 给面板看
        last_try = str(record.get("last_try") or "")
        if last_try:
            try:
                gap = (now - datetime.fromisoformat(last_try)).total_seconds()
            except Exception:
                gap = retry_gap_hours * 3600
            if gap < retry_gap_hours * 3600:
                continue
        result = ledger.apply(float(record.get("amount") or 0), "expense", reason=name)
        record["retry_count"] = int(record.get("retry_count") or 0) + 1
        record["last_try"] = stamp
        changed = True
        if result.get("ok"):
            record["status"] = "paid"
            record["paid_at"] = stamp
            record["balance"] = result.get("balance")
            record.pop("short", None)
            paid_now.append(name)
        else:
            record["status"] = "pending"
            record["short"] = result.get("short")
            failed_now.append(name)
    completed = bool(items_state) and all(
        isinstance(row, dict) and row.get("status") == "paid"
        for row in items_state.values())
    if completed and not state.get("completed"):
        state["completed"] = True
        state["completed_at"] = stamp
        changed = True
    elif not completed:
        state["completed"] = False
    return paid_now, failed_now, changed


def anxiety_from(ledger: Ledger, fixed_total: float) -> float:
    """余额撑不住固定支出 → 焦虑。返回值 0~1，给心情系统加。"""
    if fixed_total <= 0:
        return 0.0
    ratio = ledger.balance / fixed_total
    if ratio >= 2.0:
        return 0.0
    if ratio <= 0.2:
        return 1.0
    return round((2.0 - ratio) / 1.8, 3)


# ---------------------------------------------------------------------------
# 吃饭：现成的饭 / 食材 / 菜谱 / 饮品
# ---------------------------------------------------------------------------
#
# 三条口径，别混：
#
# - **现成的饭**：一份多少钱、吃下去回多少饱食度，钱直接走账本；
# - **食材**：按「份」计价，先去菜场买回家（进食材柜），做饭时消耗；
# - **菜谱**：一份菜用哪几样食材、回多少饱食度、大概做多久。
#
# 价格都以**二线城市**为基准，别处按 `food_index()` 缩放；面板改的是物价表本身。

#: 现成的饭。`price_key` 指向物价表（面板可改价），`satiety` 是恢复点数。
READY_FOODS: dict[str, dict[str, Any]] = {
    "泡面": {"price_key": "泡面", "satiety": 15, "note": "热水一冲，五分钟"},
    "早餐": {"price_key": "早餐", "satiety": 30, "note": "楼下包子豆浆"},
    "食堂": {"price_key": "食堂", "satiety": 35, "note": "食堂打一份"},
    "午餐": {"price_key": "午餐", "satiety": 45, "note": "一份盖饭"},
    "晚餐": {"price_key": "晚餐", "satiety": 50, "note": "炒两个菜"},
    "外卖": {"price_key": "外卖", "satiety": 45, "note": "点个外卖"},
    "酸菜鱼": {"price_key": "酸菜鱼", "satiety": 40, "note": "一份，吃不完打包"},
    "火锅": {"price_key": "火锅", "satiety": 55, "note": "一顿顶一天"},
}

#: 饮品。水是家里烧的，不要钱；奶茶是真的花钱。
DRINKS: dict[str, dict[str, Any]] = {
    "水": {"price_key": "", "price": 0.0, "hydration": 25, "satiety": 0, "note": "自己烧的"},
    "矿泉水": {"price_key": "", "price": 2.0, "hydration": 30, "satiety": 0, "note": "楼下小卖部"},
    "奶茶": {"price_key": "奶茶", "hydration": 18, "satiety": 10, "note": "七分糖"},
    "咖啡": {"price_key": "咖啡", "hydration": 12, "satiety": 5, "note": "续命"},
}

#: 食材单价（元/斤，二线基准）。这是**兜底价**：装得到 groceries.py 就用它按
#: 城市/季节/天气算的当日价，这里只防那个模块缺失。
DEFAULT_INGREDIENTS: dict[str, float] = {
    "大米": 3.2, "面条": 4.5, "面粉": 3.0, "馒头": 1.2, "鸡蛋": 6.8,
    "猪肉": 16.0, "鸡肉": 12.0, "牛肉": 38.0, "豆腐": 3.1, "牛奶": 12.6,
    "青菜": 3.1, "土豆": 2.1, "番茄": 4.3, "菇类": 8.3,
    "葱姜蒜": 1.5, "油盐酱醋": 2.0,
}

#: 菜谱：一份用哪些食材（**斤两**，按 groceries 的单位）、回多少饱食度、做多久。
RECIPES: dict[str, dict[str, Any]] = {
    "番茄炒蛋盖饭": {
        "items": {"大米": 0.25, "番茄": 0.6, "鸡蛋": 0.3, "油盐酱醋": 0.15},
        "satiety": 45, "minutes": 25, "note": "番茄炒蛋拌饭，热乎的",
    },
    "蛋炒饭": {
        "items": {"大米": 0.3, "鸡蛋": 0.2, "油盐酱醋": 0.1},
        "satiety": 38, "minutes": 15, "note": "剩饭加个蛋",
    },
    "清汤面": {
        "items": {"面条": 0.3, "鸡蛋": 0.2, "青菜": 0.3, "油盐酱醋": 0.1},
        "satiety": 32, "minutes": 10, "note": "一碗清汤面，撒点葱",
    },
    "土豆炖肉": {
        "items": {"土豆": 0.6, "猪肉": 0.4, "油盐酱醋": 0.2},
        "satiety": 55, "minutes": 45, "note": "炖一锅，能吃两顿",
    },
    "青菜豆腐汤饭": {
        "items": {"大米": 0.25, "青菜": 0.4, "豆腐": 0.4, "油盐酱醋": 0.1},
        "satiety": 35, "minutes": 20, "note": "清淡，胃舒服",
    },
}

#: 二线城市的每日饭钱基准，用来算城市系数（见 CITY_TIERS）。
_FOOD_BASE = 75.0


def food_index(city: str) -> float:
    """城市吃饭贵多少：二线 = 1.0，一线约 1.47，三线 0.8。"""
    try:
        base = float(CITY_TIERS[city_level(city)]["food_day"])
    except Exception:
        base = _FOOD_BASE
    return round(base / _FOOD_BASE, 3)


def _groceries():
    """菜价权威模块（groceries.py）：城市档位 × 季节 × 天气 × 节假日 × 当日波动。

    拿不到就返回 None，宁可退回内置基准价，也不能把菜价算错。
    """
    try:
        from . import groceries as module
    except ImportError:
        try:
            import groceries as module  # type: ignore
        except Exception:
            return None
    return module


#: 市场（Astrbot_Amo_Marketplace）当天的菜价，按名字覆盖内置表
MARKET_PRICES: dict[str, float] = {}

#: 市场外卖当天价（菜名 → 价格）
MARKET_TAKEOUT: dict[str, float] = {}


def set_market_prices(prices: dict[str, float] | None) -> None:
    """把市场当日菜价灌进来；空字典表示清掉。"""
    global MARKET_PRICES
    MARKET_PRICES = {str(k): float(v) for k, v in (prices or {}).items() if v}


def set_market_takeout(prices: dict[str, float] | None) -> None:
    global MARKET_TAKEOUT
    MARKET_TAKEOUT = {str(k): float(v) for k, v in (prices or {}).items() if v}


def ingredient_price(item: str, city: str = "", weather: str = "",
                     holiday: str = "") -> float:
    """一份食材今天的价。优先问 groceries，问不到才用内置基准价。"""
    name = str(item or "")
    if name in MARKET_PRICES:
        return round(float(MARKET_PRICES[name]), 2)
    module = _groceries()
    if module is not None:
        try:
            price = module.price_of(name, city_level=city_level(city),
                                    weather=weather, holiday=holiday)
            if price and price > 0:
                return round(float(price), 2)
        except Exception:
            pass
    raw = float(DEFAULT_INGREDIENTS.get(name, 3.0))
    return round(raw * food_index(city), 2)


def ready_price(name: str, prices: dict[str, float], city: str = "") -> float:
    """一份现成的饭多少钱。价格表里没有就用内置默认；市场有同名外卖就用市场价。"""
    if str(name or "") in MARKET_TAKEOUT:
        return round(float(MARKET_TAKEOUT[str(name)]), 2)
    spec = READY_FOODS.get(str(name or ""))
    if not spec:
        return 0.0
    key = str(spec.get("price_key") or name)
    raw = float(prices.get(key) or DEFAULT_PRICES.get(key) or 0.0)
    return round(raw * food_index(city), 2)


def drink_price(name: str, prices: dict[str, float], city: str = "") -> float:
    spec = DRINKS.get(str(name or ""))
    if not spec:
        return 0.0
    key = str(spec.get("price_key") or "")
    if not key:
        return round(float(spec.get("price") or 0.0) * food_index(city), 2)
    raw = float(prices.get(key) or DEFAULT_PRICES.get(key) or 0.0)
    return round(raw * food_index(city), 2)


def recipe_cost(name: str, city: str = "", weather: str = "",
                holiday: str = "") -> float:
    """自己做一顿的食材成本。随季节/天气变，因为菜价会变。"""
    recipe = RECIPES.get(str(name or ""))
    if not recipe:
        return 0.0
    total = 0.0
    for item, need in (recipe.get("items") or {}).items():
        total += ingredient_price(item, city, weather, holiday) * float(need)
    return round(total, 2)


def grocery_cost(want: dict[str, float], city: str = "", weather: str = "",
                 holiday: str = "") -> tuple[float, list[dict[str, Any]]]:
    """买菜要花多少，顺便把明细算出来。"""
    total = 0.0
    items: list[dict[str, Any]] = []
    for item, qty in (want or {}).items():
        try:
            amount = float(qty)
        except (TypeError, ValueError):
            continue
        if amount <= 0:
            continue
        unit = ingredient_price(item, city, weather, holiday)
        line = round(unit * amount, 2)
        total += line
        items.append({"item": str(item), "qty": round(amount, 2),
                      "unit": unit, "amount": line})
    return round(total, 2), items


def food_options(city: str, prices: dict[str, float],
                 pantry: dict[str, float] | None = None,
                 weather: str = "", holiday: str = "") -> dict[str, Any]:
    """当前能吃什么：现成的饭 + 自己做的菜（带缺什么）。"""
    have = {str(k): float(v) for k, v in (pantry or {}).items()}
    ready = []
    for name, spec in READY_FOODS.items():
        ready.append({
            "name": name,
            "price": ready_price(name, prices, city),
            "satiety": int(spec.get("satiety") or 0),
            "note": str(spec.get("note") or ""),
        })
    ready.sort(key=lambda x: x["price"])

    cook = []
    for name, spec in RECIPES.items():
        missing = []
        for item, need in (spec.get("items") or {}).items():
            need = float(need)
            if have.get(item, 0.0) + 1e-9 < need:
                missing.append({"item": item, "need": round(need, 2),
                                "have": round(have.get(item, 0.0), 2)})
        cook.append({
            "name": name,
            "cost": recipe_cost(name, city, weather, holiday),
            "satiety": int(spec.get("satiety") or 0),
            "minutes": int(spec.get("minutes") or 20),
            "note": str(spec.get("note") or ""),
            "can_cook": not missing,
            "missing": missing,
        })
    cook.sort(key=lambda x: x["cost"])
    return {
        "city": str(city or ""),
        "level": city_level(city),
        "index": food_index(city),
        "ready": ready,
        "cook": cook,
        "ingredients": {
            k: ingredient_price(k, city, weather, holiday)
            for k in (_groceries().INGREDIENTS if _groceries() is not None else DEFAULT_INGREDIENTS)
        },
    }
