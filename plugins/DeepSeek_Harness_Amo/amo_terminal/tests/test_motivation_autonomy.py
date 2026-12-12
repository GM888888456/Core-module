# -*- coding: utf-8 -*-
"""动机驱动自主性（life_timeline × motivation_client）集成单测。

覆盖 v4.0「数字生命」增强点：
- 意愿→选项映射：match_option_for_intent / INTENT_KEYWORDS / INTENT_DIM_HINT
  能把动机引擎的 kind/label 命中到活动选项（REST/GO_OUT/STAY_HOME/TALK/COMFORT…）；
- 动机状态透传：_motivation_state 把兴趣/过去经历/昨日遗留带进引擎（有则透传，
  无则留空，不发明）；
- decide_by_motivation 端到端（假 client_fn）：动机排序→第一个能映射的合法选项，
  带 evidence/plan_change_reason；client 不可达/映射不上→None（fail-open 回退随机）；
- 连续性：carry_forward_unresolved 把昨天「计划未发生」带给今天。

只测纯函数；网络/时钟一律注入假实现，不打真实接口。
"""

from __future__ import annotations

import importlib.util
import os
import random
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def load_lt():
    spec = importlib.util.spec_from_file_location(
        "amo_life_timeline", os.path.join(ROOT, "life_timeline.py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


LT = load_lt()


def make_intent(kind, label, **extra):
    """构造一条与数据平台 /v1/motivation/intend 返回同构的意愿 dict。"""
    intent = {
        "intention_id": "i-" + kind,
        "kind": kind,
        "label": label,
        "score": 0.6,
        "stage": "FORMED",
        "drivers": [],
        "attrs": {},
        "evaluation": {},
    }
    intent.update(extra)
    return intent


class FakeDB:
    """内存 kv 桩，模拟插件 db.kv_get/kv_set（save_local/load_local 用）。"""

    def __init__(self):
        self.store = {}

    def kv_set(self, key, value):
        self.store[key] = value

    def kv_get(self, key, default=None):
        return self.store.get(key, default)


def mini_ctx(**over):
    """build_day_timeline 所需的最小合法 ctx（与 test_life_timeline.base_ctx 同构）。"""
    ctx = {
        "day": "2026-12-06", "seed": "42", "city": "贵阳", "home": "观山湖的家",
        "workplace": "智慧幻方科技集团", "car": "", "has_gift_car": False,
        "feel": {"joy": 40, "anger": 30, "sadness": 35, "fear": 30, "love": 45,
                 "surprise": 30, "energy": 62, "hunger": 40},
        "health": {"sick": False}, "period": {"pain": 0},
        "weather": {"tag": "cloudy", "text": "多云", "temp": 18},
        "good_weather": True, "meta": {"rest": False},
        "day_type": {"id": "workday"}, "event": {"kind": "none"},
        "yesterday": {"late_night": False},
    }
    ctx.update(over)
    return ctx


def fake_drive(origin, dest, city=""):
    if LT.same_place(origin, dest):
        return 0.0, 0.0
    return 22.0, 15.0


class IntentMappingTest(unittest.TestCase):
    """动机引擎的 kind/label → life_timeline 活动选项。"""

    def test_rest_maps_to_home_rest(self):
        opt = LT.match_option_for_intent(make_intent("REST", "想休息"))
        assert opt is not None and opt["id"] == "home_rest"

    def test_night_rest_maps_to_home_rest(self):
        opt = LT.match_option_for_intent(make_intent("REST", "夜深了，想休息"))
        assert opt is not None and opt["id"] == "home_rest"

    def test_go_out_maps_to_park_stroll(self):
        opt = LT.match_option_for_intent(make_intent("GO_OUT", "想出门走走"))
        assert opt is not None and opt["id"] == "park_stroll"

    def test_stay_home_maps_to_home_rest(self):
        opt = LT.match_option_for_intent(make_intent("STAY_HOME", "天气不好，想待在家里"))
        assert opt is not None and opt["id"] == "home_rest"

    def test_talk_maps_to_friend_meet(self):
        opt = LT.match_option_for_intent(make_intent("TALK", "想找人说说话"))
        assert opt is not None and opt["id"] == "friend_meet"

    def test_comfort_maps_to_a_comfort_option(self):
        opt = LT.match_option_for_intent(make_intent("COMFORT", "心情低落，想被安慰"))
        assert opt is not None
        # COMFORT 命中服务 comfort 维度的选项（公园散步平复心情 / 在家窝着 / 找朋友），
        # 具体哪个取决于选项 serves 与顺序；只要映射到合理的安慰类选项即可。
        assert opt["id"] in ("park_stroll", "home_rest", "friend_meet")

    def test_cool_down_maps_to_home_rest(self):
        opt = LT.match_option_for_intent(make_intent("COOL_DOWN", "有点火大，想一个人静静"))
        assert opt is not None and opt["id"] == "home_rest"

    def test_visit_new_shop_maps(self):
        opt = LT.match_option_for_intent(make_intent("VISIT_NEW_SHOP", "看到一家新店，想去看看"))
        assert opt is not None  # 命中 park_stroll/mall_walk 之一

    def test_unmappable_returns_none(self):
        assert LT.match_option_for_intent(make_intent("AVOID", "想避开")) is None

    def test_allowed_ids_filters_out(self):
        # REST 只能映射 home_rest；home_rest 不在 allowed → None（不放出被筛掉的）
        opt = LT.match_option_for_intent(make_intent("REST", "想休息"),
                                         allowed_ids=["park_stroll"])
        assert opt is None

    def test_dim_hint_covers_engine_kinds(self):
        for kind in ("stay_home", "cool_down", "idle", "go_out", "visit",
                     "visit_new_shop", "return_to", "talk", "want_company",
                     "eat", "drink"):
            assert kind in LT.INTENT_DIM_HINT, kind


class MotivationStateTest(unittest.TestCase):
    """_motivation_state 透传兴趣/过去经历/昨日遗留（有则带，无则空）。"""

    def test_passes_through_optional_context(self):
        ctx = {
            "interests": [{"item": "读书"}],
            "past_experiences": [{"id": "e1", "valence": 0.8}],
            "yesterday_unresolved": [{"label": "去公园散步", "kind": "overflow"}],
        }
        mstate = LT._motivation_state(ctx, 23 * 60, {"energy": 20}, 5000, ["home_rest"])
        assert mstate["hour"] == 23
        assert mstate["interests"] == [{"item": "读书"}]
        assert mstate["past"] == [{"id": "e1", "valence": 0.8}]
        assert mstate["yesterday_unresolved"] == [{"label": "去公园散步", "kind": "overflow"}]
        assert mstate["recent"] == ["home_rest"]

    def test_absent_optional_fields_are_none(self):
        mstate = LT._motivation_state({}, 10 * 60, {}, None, [])
        assert mstate["interests"] is None
        assert mstate["past"] is None
        assert mstate["yesterday_unresolved"] is None

    def test_empty_interests_list_is_none(self):
        mstate = LT._motivation_state({"interests": [], "past": []}, 12 * 60, {}, None, [])
        assert mstate["interests"] is None
        assert mstate["past"] is None


class DecideByMotivationTest(unittest.TestCase):
    """decide_by_motivation 端到端（假 client_fn，不打网络）。"""

    def test_picks_first_mappable_intention_with_evidence(self):
        def client_fn(state):
            return [
                make_intent("REST", "想休息", evidence={"state_key": "energy", "value": 20}),
                make_intent("GO_OUT", "想出门走走"),
            ]

        opt, evidence, reason = LT.decide_by_motivation(
            {}, 20 * 60, {"energy": 20}, None, [],
            ["home_rest", "park_stroll"], client_fn=client_fn)
        assert opt["id"] == "home_rest"
        assert "energy" in evidence  # evidence 可追溯到状态

    def test_carries_plan_change_reason(self):
        def client_fn(state):
            return [make_intent("EAT", "饿了想吃点东西",
                                plan_change_reason="资金不足：需要 50 元，只有 20 元")]

        # EAT 映射不到空闲选项（吃饭由饭点硬约束兜底）→ 回退 None
        assert LT.decide_by_motivation(
            {}, 20 * 60, {}, None, [], ["home_rest"], client_fn=client_fn) is None

    def test_fails_open_when_client_returns_none(self):
        assert LT.decide_by_motivation(
            {}, 20 * 60, {}, None, [], ["home_rest"], client_fn=lambda s: None) is None

    def test_fails_open_on_client_exception(self):
        def broken(state):
            raise OSError("route unreachable")

        assert LT.decide_by_motivation(
            {}, 20 * 60, {}, None, [], ["home_rest"], client_fn=broken) is None

    def test_skips_unmappable_and_takes_next(self):
        def client_fn(state):
            return [make_intent("AVOID", "想避开"), make_intent("REST", "想休息")]

        opt, _, _ = LT.decide_by_motivation(
            {}, 20 * 60, {}, None, [], ["home_rest"], client_fn=client_fn)
        assert opt["id"] == "home_rest"

    def test_respects_hard_constraint_allowed_ids(self):
        def client_fn(state):
            return [make_intent("REST", "想休息")]

        # home_rest 被硬约束筛掉 → 动机意愿放不出来 → None（硬约束先于动机）
        assert LT.decide_by_motivation(
            {}, 20 * 60, {}, None, [], ["park_stroll"], client_fn=client_fn) is None


class ContinuityTest(unittest.TestCase):
    """昨天→今天连续性：carry_forward_unresolved。"""

    def test_extracts_unresolved_from_payload(self):
        payload = {"unresolved_intentions": [
            {"label": "去公园散步", "reason": "这趟赶不回来/太晚，计划改在家待着", "kind": "overflow"},
            {"label": None, "reason": "动机意愿未映射到合法选项，回退随机加权", "kind": "motivation_fallback"},
        ]}
        carried = LT.carry_forward_unresolved(payload)
        assert len(carried) == 2
        assert carried[0]["kind"] == "overflow"
        assert carried[1]["reason"] == "动机意愿未映射到合法选项，回退随机加权"

    def test_respects_limit(self):
        payload = {"unresolved_intentions": [
            {"label": str(i), "reason": "r", "kind": "overflow"} for i in range(5)
        ]}
        assert len(LT.carry_forward_unresolved(payload, limit=2)) == 2

    def test_empty_and_bad_input(self):
        assert LT.carry_forward_unresolved({}) == []
        assert LT.carry_forward_unresolved(None) == []
        assert LT.carry_forward_unresolved({"unresolved_intentions": "bad"}) == []
        assert LT.carry_forward_unresolved({"unresolved_intentions": [None, 1]}) == []


class ChooseModeStateBiasTest(unittest.TestCase):
    """choose_mode 状态偏置（③被动随机→自主 decide）：极端处状态决定，中间 rng。"""

    def test_bad_weather_short_distance_walks_not_bikes(self):
        rng = random.Random(0)
        modes = {LT.choose_mode(2.0, False, rng, energy=80, weather="rain")
                 for _ in range(5)}
        assert modes == {"walk"}  # 天气差短途不骑车（即使精力好）

    def test_high_energy_good_weather_short_bikes(self):
        rng = random.Random(1)
        modes = {LT.choose_mode(2.0, False, rng, energy=80, weather="sunny")
                 for _ in range(5)}
        assert modes == {"bike"}  # 精力好+天气好→骑车兜风

    def test_low_energy_mid_distance_prefers_subway(self):
        rng = random.Random(2)
        modes = {LT.choose_mode(6.0, False, rng, energy=20, weather="")
                 for _ in range(5)}
        assert modes == {"subway"}  # 精力低中长途→地铁（少露天等待）

    def test_no_state_falls_back_to_rng(self):
        rng = random.Random(3)
        modes = {LT.choose_mode(6.0, False, rng) for _ in range(40)}
        assert modes <= {"subway", "bus"}  # 无状态输入退回 rng 概率

    def test_backward_compatible_signature(self):
        rng = random.Random(4)
        assert LT.choose_mode(0.5, False, rng) == "walk"  # <=1.2km → walk
        assert LT.choose_mode(20.0, True, rng) in ("drive", "taxi")  # 有车长途


class CarryoverPersistenceTest(unittest.TestCase):
    """未竟意愿承接的落库→读取→今天自承接链路（②生活节奏）。"""

    def test_save_local_persists_unresolved_intentions(self):
        # 修复点：save_local 以前丢弃 unresolved_intentions，承接数据落库即丢失
        db = FakeDB()
        LT.save_local(db, "2026-12-05", {
            "day": "2026-12-05", "timeline": [{"id": "n1"}],
            "unresolved_intentions": [
                {"label": "去公园散步", "reason": "赶不回来", "kind": "overflow"}
            ],
        })
        saved = db.kv_get("causal_timeline_2026-12-05", {})
        assert saved["unresolved_intentions"] == [
            {"label": "去公园散步", "reason": "赶不回来", "kind": "overflow"}
        ]

    def test_load_yesterday_unresolved_reads_prior_day(self):
        db = FakeDB()
        LT.save_local(db, "2026-12-05", {
            "day": "2026-12-05", "timeline": [{"id": "n1"}],
            "unresolved_intentions": [{"label": "去公园散步", "kind": "overflow"}],
        })
        carried = LT.load_yesterday_unresolved(db, "2026-12-06")
        assert len(carried) == 1
        assert carried[0]["label"] == "去公园散步"
        assert carried[0]["kind"] == "overflow"

    def test_load_yesterday_unresolved_no_prior_or_bad_input(self):
        db = FakeDB()
        assert LT.load_yesterday_unresolved(db, "2026-12-06") == []  # 无昨天
        assert LT.load_yesterday_unresolved(None, "2026-12-06") == []  # 无 db
        assert LT.load_yesterday_unresolved(db, "") == []  # 无 day
        # 当天及以后不算「昨天」
        LT.save_local(db, "2026-12-07", {"timeline": [{"id": "n"}],
                                         "unresolved_intentions": [{"label": "x"}]})
        assert LT.load_yesterday_unresolved(db, "2026-12-06") == []

    def test_build_day_timeline_self_loads_carryover_with_db(self):
        # build_day_timeline(db=...) 应主动调 load_yesterday_unresolved(今天)
        called = {}
        original = LT.load_yesterday_unresolved

        def spy(db_arg, day, limit=3):
            called["day"] = day
            called["db"] = db_arg
            return original(db_arg, day, limit)

        LT.load_yesterday_unresolved = spy
        try:
            db = FakeDB()
            LT.save_local(db, "2026-12-05", {
                "day": "2026-12-05", "timeline": [{"id": "n1"}],
                "unresolved_intentions": [{"label": "去公园散步", "kind": "overflow"}],
            })
            out = LT.build_day_timeline(mini_ctx(day="2026-12-06"),
                                        cash_cents=50000, drive_fn=fake_drive, db=db)
            assert called.get("day") == "2026-12-06"
            assert called.get("db") is db
            assert isinstance(out, dict)
            assert "unresolved_intentions" in out  # payload 带未竟清单字段
        finally:
            LT.load_yesterday_unresolved = original

    def test_build_day_timeline_without_db_skips_carryover(self):
        # 不传 db（如旧调用/测试）→ 不触碰 kv，照常工作（fail-open）
        out = LT.build_day_timeline(mini_ctx(day="2026-12-06"),
                                    cash_cents=50000, drive_fn=fake_drive)
        assert isinstance(out, dict)


if __name__ == "__main__":
    unittest.main()