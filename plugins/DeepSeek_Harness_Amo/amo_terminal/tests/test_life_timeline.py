# -*- coding: utf-8 -*-
"""因果时间线生活模拟（life_timeline）的单元测试。

只测纯函数：去固定化决策、物理耗时、过程展开、因果链、时间线输出。
网络/时钟一律注入假实现（drive_fn / 显式 rng），不打真实接口。
"""

from __future__ import annotations

import importlib.util
import os
import random
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def load():
    spec = importlib.util.spec_from_file_location("amo_life_timeline",
                                                  os.path.join(ROOT, "life_timeline.py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


LT = load()


def fake_drive(origin, dest, city=""):
    """假 route_time：任意两地 22 分钟 / 15 公里；同一处 0。"""
    if LT.same_place(origin, dest):
        return 0.0, 0.0
    return 22.0, 15.0


def base_ctx(**over):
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


def rest_ctx(**over):
    ctx = base_ctx(meta={"rest": True}, day_type={"id": "restday"})
    ctx.update(over)
    return ctx


class DesireTest(unittest.TestCase):
    def test_good_weather_raises_outdoor(self):
        good = LT.build_desires(base_ctx(good_weather=True), 10 * 60)
        bad = LT.build_desires(base_ctx(good_weather=False), 10 * 60)
        self.assertGreater(good["outdoor"], bad["outdoor"])

    def test_low_mood_raises_outdoor_and_comfort(self):
        ctx = base_ctx()
        ctx["feel"] = dict(ctx["feel"], sadness=75, anger=60)
        d = LT.build_desires(ctx, 10 * 60)
        self.assertGreater(d["outdoor"], 0.4)
        self.assertGreater(d["comfort"], 0.4)

    def test_satiety_above_70_no_meal_pressure(self):
        ctx = base_ctx()
        ctx["feel"] = dict(ctx["feel"], hunger=90)
        d = LT.build_desires(ctx, 12 * 60 + 30)  # 午饭点但吃撑了
        self.assertLess(d["hunger"], 0.5)

    def test_meal_window_presses_hunger_when_low(self):
        ctx = base_ctx()
        ctx["feel"] = dict(ctx["feel"], hunger=30)
        d = LT.build_desires(ctx, 12 * 60 + 30)
        self.assertGreaterEqual(d["hunger"], 0.8)


class DecideTest(unittest.TestCase):
    def test_deterministic_same_seed(self):
        d = {"outdoor": 0.8, "social": 0.3, "comfort": 0.4,
             "order": 0.2, "rest_home": 0.1, "hunger": 0.3}
        ids_a = [LT.decide(LT.ACTIVITY_OPTIONS, d, [o["id"] for o in LT.ACTIVITY_OPTIONS],
                           random.Random(7))["id"] for _ in range(5)]
        ids_b = [LT.decide(LT.ACTIVITY_OPTIONS, d, [o["id"] for o in LT.ACTIVITY_OPTIONS],
                           random.Random(7))["id"] for _ in range(5)]
        self.assertEqual(ids_a, ids_b)

    def test_outdoor_desire_picks_outdoor_more(self):
        allowed = [o["id"] for o in LT.ACTIVITY_OPTIONS]
        outdoor_ids = {o["id"] for o in LT.ACTIVITY_OPTIONS if o.get("outdoor")}
        hi = random.Random(1)
        lo = random.Random(1)
        d_hi = {"outdoor": 0.95, "social": 0.1, "comfort": 0.1,
                "order": 0.1, "rest_home": 0.05, "hunger": 0.1}
        d_lo = {"outdoor": 0.05, "social": 0.1, "comfort": 0.1,
                "order": 0.1, "rest_home": 0.9, "hunger": 0.1}
        hi_hits = sum(1 for _ in range(200)
                      if LT.decide(LT.ACTIVITY_OPTIONS, d_hi, allowed, hi)["id"] in outdoor_ids)
        lo_hits = sum(1 for _ in range(200)
                      if LT.decide(LT.ACTIVITY_OPTIONS, d_lo, allowed, lo)["id"] in outdoor_ids)
        self.assertGreater(hi_hits, lo_hits)

    def test_recent_penalty(self):
        d = {"outdoor": 0.5, "social": 0.5, "comfort": 0.5,
             "order": 0.5, "rest_home": 0.5, "hunger": 0.5}
        opt = LT.OPTIONS_BY_ID["park_stroll"]
        fresh = LT.option_weight(opt, d)
        recent = LT.option_weight(opt, d, recent_ids=("park_stroll",))
        self.assertLess(recent, fresh)


class ConstraintTest(unittest.TestCase):
    def test_bad_weather_blocks_outdoor(self):
        d = LT.build_desires(base_ctx(good_weather=False), 15 * 60)
        allowed, _ = LT.hard_constraints(base_ctx(good_weather=False), 15 * 60, d)
        for opt in LT.ACTIVITY_OPTIONS:
            if opt.get("outdoor"):
                self.assertNotIn(opt["id"], allowed)

    def test_low_energy_blocks_heavy(self):
        ctx = base_ctx()
        ctx["feel"] = dict(ctx["feel"], energy=20)
        d = LT.build_desires(ctx, 15 * 60)
        allowed, _ = LT.hard_constraints(ctx, 15 * 60, d)
        self.assertNotIn("mall_walk", allowed)   # 需要 energy>=35
        self.assertNotIn("lakeside_ride", allowed)

    def test_no_money_blocks_paid(self):
        d = LT.build_desires(base_ctx(), 15 * 60)
        allowed, _ = LT.hard_constraints(base_ctx(), 15 * 60, d, cash_cents=100)
        self.assertNotIn("friend_meet", allowed)  # 需要 60 元
        self.assertIn("park_stroll", allowed)     # 免费

    def test_hungry_in_window_forces_meal(self):
        ctx = base_ctx()
        ctx["feel"] = dict(ctx["feel"], hunger=20)
        d = LT.build_desires(ctx, 12 * 60 + 20)
        _, forced = LT.hard_constraints(ctx, 12 * 60 + 20, d)
        self.assertTrue(forced)
        opt = LT.OPTIONS_BY_ID[forced]
        self.assertTrue(opt.get("meal") or opt["category"] == "meal")


class TravelTest(unittest.TestCase):
    def test_same_place_zero(self):
        mins, km, src = LT.travel_minutes("家", "家", "walk", "贵阳", drive_fn=fake_drive)
        self.assertEqual((mins, km), (0, 0.0))

    def test_mode_ordering(self):
        args = dict(city="贵阳", drive_fn=fake_drive)
        drive = LT.travel_minutes("A", "B", "drive", **args)[0]
        taxi = LT.travel_minutes("A", "B", "taxi", **args)[0]
        subway = LT.travel_minutes("A", "B", "subway", **args)[0]
        walk = LT.travel_minutes("A", "B", "walk", **args)[0]
        self.assertLessEqual(drive, taxi)
        self.assertLess(taxi, subway)
        self.assertLess(subway, walk)

    def test_fallback_when_drive_fn_fails(self):
        def broken(origin, dest, city=""):
            raise RuntimeError("no network")
        mins, km, src = LT.travel_minutes("贵阳甲", "贵阳乙", "walk", "贵阳",
                                          drive_fn=broken)
        self.assertGreaterEqual(mins, 3)  # 绝不瞬移/返回 0
        self.assertEqual(src, "fallback_estimate")

    def test_fallback_far_city(self):
        def broken(origin, dest, city=""):
            raise RuntimeError("no network")
        mins, _, _ = LT.travel_minutes("北京甲", "上海乙", "drive", "北京",
                                       drive_fn=broken)
        self.assertGreaterEqual(mins, 100)


class ProcessTest(unittest.TestCase):
    def test_outing_process_roles_and_order(self):
        opt = dict(LT.OPTIONS_BY_ID["park_stroll"])
        proc = LT.expand_process(opt, 10 * 60, "观山湖的家", base_ctx(),
                                 random.Random(3), drive_fn=fake_drive)
        roles = [seg["role"] for seg in proc["segments"]]
        self.assertEqual(roles[0], "准备")
        self.assertIn("去程", roles)
        self.assertIn("到达", roles)
        self.assertIn("做", roles)
        self.assertIn("回程", roles)
        self.assertEqual(roles[-1], "到家缓冲")
        # 时间单调不减
        mins = [seg["start_min"] for seg in proc["segments"]]
        self.assertEqual(mins, sorted(mins))
        for i in range(len(proc["segments"]) - 1):
            self.assertLessEqual(proc["segments"][i]["end_min"],
                                 proc["segments"][i + 1]["start_min"])

    def test_home_activity_no_travel(self):
        opt = dict(LT.OPTIONS_BY_ID["home_rest"])
        proc = LT.expand_process(opt, 15 * 60, "观山湖的家", base_ctx(),
                                 random.Random(3), drive_fn=fake_drive)
        self.assertEqual(proc["travel_min"], 0)
        for seg in proc["segments"]:
            self.assertNotIn("road", seg.get("zone", ""))

    def test_deadline_caps_duration(self):
        opt = dict(LT.OPTIONS_BY_ID["friend_meet"])  # dur 70-130
        proc = LT.expand_process(opt, 21 * 60, "家", base_ctx(),
                                 random.Random(3), drive_fn=fake_drive,
                                 deadline=22 * 60 + 30)
        body = [s for s in proc["segments"] if s["role"] == "做"][0]
        self.assertLessEqual(body["end_min"] - body["start_min"], 90)


class DayTimelineTest(unittest.TestCase):
    def _check_day(self, payload):
        self.assertIsNotNone(payload)
        items = payload["items"]
        self.assertTrue(items)
        prev = None
        for item in items:
            self.assertLess(item["start_min"], item["end_min"])
            if prev is not None:
                self.assertLessEqual(prev["end_min"], item["start_min"],
                                     "时间重叠：%s → %s" % (prev["activity"], item["activity"]))
            prev = item
        self.assertEqual(items[0]["start_min"], 0)
        self.assertEqual(items[-1]["end_min"], 24 * 60)
        for node in payload["timeline"]:
            self.assertLess(node["start_min"], node["end_min"])
            self.assertTrue(node.get("why"))
            self.assertTrue(node.get("what"))
            self.assertIn("gain", node)
        for i, node in enumerate(payload["timeline"]):
            if i == 0:
                self.assertIsNone(node["prev_id"])
            else:
                self.assertEqual(node["prev_id"], payload["timeline"][i - 1]["id"])

    def test_workday_full_day(self):
        self._check_day(LT.build_day_timeline(base_ctx(), cash_cents=50000,
                                              drive_fn=fake_drive))

    def test_restday_full_day(self):
        self._check_day(LT.build_day_timeline(rest_ctx(), cash_cents=50000,
                                              drive_fn=fake_drive))

    def test_deterministic_per_day(self):
        a = LT.build_day_timeline(base_ctx(), cash_cents=50000, drive_fn=fake_drive)
        b = LT.build_day_timeline(base_ctx(), cash_cents=50000, drive_fn=fake_drive)
        self.assertEqual([n["what"] for n in a["timeline"]],
                         [n["what"] for n in b["timeline"]])

    def test_different_state_different_choice(self):
        happy = base_ctx(seed="1")
        happy["feel"] = dict(happy["feel"], joy=80, energy=80)
        sad = base_ctx(seed="1")
        sad["feel"] = dict(sad["feel"], sadness=80, energy=25)
        p1 = LT.build_day_timeline(happy, cash_cents=50000, drive_fn=fake_drive)
        p2 = LT.build_day_timeline(sad, cash_cents=500, drive_fn=fake_drive)
        w1 = [n["what"] for n in p1["timeline"]]
        w2 = [n["what"] for n in p2["timeline"]]
        self.assertNotEqual(w1, w2)  # 状态不同 → 她自己的决定不同

    def test_meals_happen(self):
        for ctx in (base_ctx(), rest_ctx()):
            payload = LT.build_day_timeline(ctx, cash_cents=50000,
                                            drive_fn=fake_drive)
            meals = [n for n in payload["timeline"]
                     if n.get("gain", {}).get("hunger", 0) >= 18]
            self.assertGreaterEqual(len(meals), 2, "一天至少两餐（早饭+一顿）")

    def test_no_teleport_between_places(self):
        payload = LT.build_day_timeline(rest_ctx(), cash_cents=50000,
                                        drive_fn=fake_drive)
        items = payload["items"]
        for i in range(1, len(items)):
            prev, cur = items[i - 1], items[i]
            if LT.same_place(prev.get("place"), cur.get("place")):
                continue
            # 假环境里两地车程恒 22 分钟（>= 12 的占格阈值）：
            # 地点变了就必须有 road 段，不允许前一分钟 A、下一分钟 B
            self.assertTrue(
                prev.get("zone") == "road" or cur.get("zone") == "road",
                "瞬移：%s(%s) → %s(%s)" % (prev.get("place"), prev["end"],
                                           cur.get("place"), cur["start"]))

    def test_special_days_fall_back(self):
        sick = base_ctx()
        sick["health"] = {"sick": True}
        self.assertIsNone(LT.build_day_timeline(sick, cash_cents=50000,
                                                drive_fn=fake_drive))
        ot = base_ctx(event={"kind": "overtime"})
        self.assertIsNone(LT.build_day_timeline(ot, cash_cents=50000,
                                                drive_fn=fake_drive))
        # 2026-12-06（Agent 10）：景区/玩水/长假不再整日回退旧骨架，而是作为
        # 「世界锚点」进日程（锚之外仍由她自己决定）；生病/加班/出差仍回退 None。
        scenic = base_ctx(scenic={"name": "黄果树"})
        self.assertIsNotNone(LT.build_day_timeline(scenic, cash_cents=50000,
                                                   drive_fn=fake_drive))

    def test_gains_feed_state(self):
        state = {"joy": 30, "energy": 60, "hunger": 50}
        out = LT.apply_gains(state, {"joy": 10, "energy": -20})
        self.assertEqual(out["joy"], 40)
        self.assertEqual(out["energy"], 40)
        # 截断在 0-100
        out2 = LT.apply_gains({"joy": 95}, {"joy": 20})
        self.assertEqual(out2["joy"], 100)


class TimelineOutputTest(unittest.TestCase):
    def _payload(self):
        return LT.build_day_timeline(base_ctx(), cash_cents=50000,
                                     drive_fn=fake_drive)

    def test_platform_records_shape(self):
        payload = self._payload()
        records = LT.to_platform_records(payload, owner_entity_id="u1")
        self.assertTrue(records)
        allowed = {"DAILY_LIFE"}
        for rec in records:
            self.assertIn(rec["event_category"], allowed)
            self.assertTrue(rec["event_id"].startswith("amo-timeline-"))
            self.assertIn("T", rec["occurred_at"])
            self.assertTrue(rec["source_ref"].startswith("terminal:causal-timeline:"))
            meta = rec["metadata"]
            for key in ("why", "what", "gain", "cause", "prev_id", "source", "chain"):
                self.assertIn(key, meta)

    def test_timeline_text_and_current_node(self):
        payload = self._payload()
        text = LT.timeline_text(payload["timeline"])
        self.assertIn("为什么", text)
        self.assertIn("获得", text)
        node = LT.current_node(payload["timeline"], 12 * 60 + 10)
        if node:
            self.assertTrue(node["start_min"] <= 12 * 60 + 10 < node["end_min"])

    def test_save_load_local(self):
        class FakeDB:
            def __init__(self):
                self.kv = {}

            def kv_get(self, key, default=None):
                return self.kv.get(key, default)

            def kv_set(self, key, value):
                self.kv[key] = value

        db = FakeDB()
        payload = self._payload()
        LT.save_local(db, "2026-12-06", payload)
        loaded = LT.load_local(db, "2026-12-06")
        self.assertEqual(len(loaded.get("timeline") or []),
                         len(payload["timeline"]))
        self.assertIn("2026-12-06", db.kv.get("causal_timeline_days", []))
        # 只保留最近 7 天
        for i in range(10):
            LT.save_local(db, "2026-11-%02d" % (i + 1), payload)
        self.assertLessEqual(len(db.kv["causal_timeline_days"]), 7)


class FakeMotivation:
    """假动机引擎：rank_intentions(state) → 预置意愿列表或抛错。"""

    def __init__(self, intentions=None, exc=None):
        self.intentions = intentions if intentions is not None else []
        self.exc = exc
        self.calls = []

    def rank_intentions(self, state):
        self.calls.append(state)
        if self.exc:
            raise self.exc
        return self.intentions


class MotivationIntegrationTest(unittest.TestCase):
    def test_match_by_keyword(self):
        opt = LT.match_option_for_intent("想去公园散散步，透透气")
        self.assertIsNotNone(opt)
        self.assertEqual(opt["id"], "park_stroll")
        opt2 = LT.match_option_for_intent("想约朋友一起吃饭聊天")
        self.assertEqual(opt2["id"], "friend_meet")
        opt3 = LT.match_option_for_intent({"id": "home_rest", "name": "想歇着"})
        self.assertEqual(opt3["id"], "home_rest")

    def test_match_no_hit_returns_none(self):
        self.assertIsNone(LT.match_option_for_intent("想登月"))
        self.assertIsNone(LT.match_option_for_intent(""))

    def test_match_respects_allowed(self):
        # 合法池里没有公园：不该返回 park_stroll（匹配不上就 None，回退随机）
        opt = LT.match_option_for_intent("想去公园散步", ["home_rest", "cafe_sit"])
        self.assertTrue(opt is None or opt["id"] in ("home_rest", "cafe_sit"))

    def test_rank_safe_fail_open(self):
        # 未配置客户端（load 返回 None）→ None，调用方回退随机加权。
        # 生产容器配了 amo_data.env，load_motivation_client 会返回真实
        # 客户端；此处打桩隔离（Agent6 QA 修复：env 泄漏）。
        original_loader = LT.load_motivation_client
        LT.load_motivation_client = lambda: None
        try:
            self.assertIsNone(LT.rank_intentions_safe({}, client_fn=None))
        finally:
            LT.load_motivation_client = original_loader
        # 路由/client 抛错 → None，不阻断
        self.assertIsNone(LT.rank_intentions_safe(
            {}, client_fn=FakeMotivation(exc=RuntimeError("route down")).rank_intentions))
        # 返回不可用 → None
        self.assertIsNone(LT.rank_intentions_safe(
            {}, client_fn=FakeMotivation(intentions=[]).rank_intentions))
        self.assertIsNone(LT.rank_intentions_safe(
            {}, client_fn=FakeMotivation(intentions="junk").rank_intentions))
        got = LT.rank_intentions_safe(
            {}, client_fn=FakeMotivation(intentions=[{"id": "x"}]).rank_intentions)
        self.assertEqual(got, [{"id": "x"}])

    def test_decide_by_motivation_picks_ranked(self):
        fake = FakeMotivation(intentions=[
            {"id": "no_such_option", "evidence": {"a": 1}},
            {"id": "cafe_sit", "evidence": {"mood": "sadness=70"},
             "plan_change_reason": "钱够，去咖啡馆"},
        ])
        got = LT.decide_by_motivation(base_ctx(), 15 * 60, None, 50000, [],
                                      [], client_fn=fake.rank_intentions)
        self.assertIsNotNone(got)
        opt, evidence, reason = got
        self.assertEqual(opt["id"], "cafe_sit")  # 映射不上的意愿被跳过
        self.assertIn("sadness", evidence)
        self.assertEqual(reason, "钱够，去咖啡馆")
        # 传进去的 state 带状态字段
        self.assertIn("energy", fake.calls[0])

    def test_decide_by_motivation_unmapped_returns_none(self):
        fake = FakeMotivation(intentions=[{"id": "登月计划"}])
        self.assertIsNone(LT.decide_by_motivation(
            base_ctx(), 15 * 60, None, 50000, [], [],
            client_fn=fake.rank_intentions))

    def test_build_day_uses_motivation(self):
        fake = FakeMotivation(intentions=[
            {"id": "park_stroll", "evidence": {"weather": "good"},
             "plan_change_reason": "天气好，想去户外"},
        ])
        payload = LT.build_day_timeline(rest_ctx(), cash_cents=50000,
                                        drive_fn=fake_drive,
                                        motivation_client=fake.rank_intentions)
        self.assertIsNotNone(payload)
        self.assertTrue(fake.calls, "rank_intentions 应被调用")
        picked = [d["picked"] for d in payload["decisions"]]
        self.assertIn("park_stroll", picked)
        node = [n for n in payload["timeline"] if n["id"] ==
                payload["decisions"][0]["node"]][0]
        self.assertEqual(node["plan_change_reason"], "天气好，想去户外")
        self.assertIn("weather", node["evidence"])

    def test_build_day_fail_open_when_motivation_down(self):
        fake = FakeMotivation(exc=RuntimeError("client unreachable"))
        payload = LT.build_day_timeline(rest_ctx(), cash_cents=50000,
                                        drive_fn=fake_drive,
                                        motivation_client=fake.rank_intentions)
        # fail-open：动机引擎挂了，日程照常生成（回退随机加权）
        self.assertIsNotNone(payload)
        self.assertTrue(payload["items"])
        for node in payload["timeline"]:
            self.assertTrue(node.get("why") and node.get("what"))


if __name__ == "__main__":
    unittest.main()

class WorldAnchorTest(unittest.TestCase):
    """世界锚点（2026-12-06）：景区/玩水/长假/朋友聚餐进因果日，不再回退固定骨架。"""

    def _ctx(self, **over):
        ctx = base_ctx(meta={"rest": True}, day_type={"id": "restday"})
        ctx.update(over)
        return ctx

    def test_scenic_day_no_longer_bails(self):
        # 以前：scenic → return None → 整日落回固定骨架（用户实测 bug）
        ctx = self._ctx(scenic={"name": "梵净山旅游区", "why": "天气不错"})
        payload = LT.build_day_timeline(ctx, cash_cents=50000,
                                        drive_fn=fake_drive)
        self.assertIsNotNone(payload)

    def test_outing_day_scenic_anchor_with_travel(self):
        ctx = self._ctx(day_type={"id": "outing"},
                        scenic={"name": "梵净山旅游区", "why": "天气不错"})
        payload = LT.build_day_timeline(ctx, cash_cents=50000,
                                        drive_fn=fake_drive)
        anchors = [n for n in payload["timeline"]
                   if n.get("source") == "anchor:scenic"]
        self.assertEqual(len(anchors), 1)
        self.assertIn("梵净山", anchors[0]["place"])
        # 锚必须有真实通勤过程（路上段），不瞬移
        roads = [it for it in payload["items"] if it.get("zone") == "road"]
        self.assertGreaterEqual(len(roads), 2)  # 去程+回程

    def test_homebody_skips_scenic_anchor(self):
        ctx = self._ctx(day_type={"id": "homebody"},
                        scenic={"name": "梵净山旅游区", "why": "天气不错"})
        payload = LT.build_day_timeline(ctx, cash_cents=50000,
                                        drive_fn=fake_drive)
        anchors = [n for n in payload["timeline"]
                   if n.get("source") == "anchor:scenic"]
        self.assertEqual(anchors, [])  # 宅家意愿优先（与旧骨架同口径）

    def test_homebody_stays_mostly_home(self):
        home = "观山湖的家"
        for seed in ("a1", "a2", "a3"):
            ctx = self._ctx(day_type={"id": "homebody"}, seed=seed,
                            scenic={"name": "梵净山旅游区"})
            payload = LT.build_day_timeline(ctx, cash_cents=50000,
                                            drive_fn=fake_drive)
            day_items = [it for it in payload["items"]
                         if 8 * 60 <= it["start_min"] < 21 * 60]
            home_items = [it for it in day_items
                          if it.get("zone") in ("home", "road")
                          or home in str(it.get("place") or "")]
            # 白天大部分时间在家（出门是意愿，不是脚本；但也不该全出门）
            self.assertGreater(len(home_items), len(day_items) * 0.4)

    def test_friend_dinner_evening_anchor(self):
        ctx = self._ctx(event={"kind": "friend_dinner",
                               "note": "晚上一起吃饭"})
        payload = LT.build_day_timeline(ctx, cash_cents=50000,
                                        drive_fn=fake_drive)
        anchors = [n for n in payload["timeline"]
                   if n.get("source") == "anchor:friend_dinner"]
        self.assertEqual(len(anchors), 1)
        self.assertIn("私房菜", anchors[0]["place"])  # 锚的目的地，不被 place_for 覆盖
        self.assertGreaterEqual(anchors[0]["start_min"], 17 * 60)
        self.assertIn("吃饭", anchors[0]["why"])  # 锚的 why 带承诺原话

    def test_workday_friend_dinner_no_anchor(self):
        ctx = self._ctx(meta={"rest": False}, day_type={"id": "workday"},
                        event={"kind": "friend_dinner"})
        payload = LT.build_day_timeline(ctx, cash_cents=50000,
                                        drive_fn=fake_drive)
        anchors = [n for n in payload["timeline"]
                   if str(n.get("source") or "").startswith("anchor:friend")]
        self.assertEqual(anchors, [])  # 工作日不排聚餐锚（与旧骨架同口径）

    def test_anchor_cancelled_when_too_far(self):
        # 来回塞不下（超远距离）→ 锚取消并记 unresolved，不硬排到半夜
        def far_drive(origin, dest, city=""):
            if LT.same_place(origin, dest):
                return 0.0, 0.0
            return 600.0, 800.0  # 单程 10 小时
        ctx = self._ctx(day_type={"id": "outing"},
                        scenic={"name": "很远很远的景区"})
        payload = LT.build_day_timeline(ctx, cash_cents=50000,
                                        drive_fn=far_drive)
        anchors = [n for n in payload["timeline"]
                   if n.get("source") == "anchor:scenic"]
        self.assertEqual(anchors, [])
        for it in payload["items"]:
            self.assertLess(it["end_min"], 24 * 60 + 1)

    def test_schedule_version_bumped(self):
        # 版本提升 → 旧缓存（凌晨生成的固定脚本）重启后自动重算
        with open(os.path.join(ROOT, "amo_core/consts.py"),
                  encoding="utf-8") as fh:
            consts_src = fh.read()
        self.assertIn('SCHEDULE_VERSION = "backbone-v14"', consts_src)

    def test_engine_bail_removed(self):
        # build_causal_skeleton 不再因 scenic/swim/holiday 回退（源码级校验）
        with open(os.path.join(ROOT, "schedule_engine.py"),
                  encoding="utf-8") as fh:
            src = fh.read()
        self.assertNotIn(
            'if ctx.get("holiday_plan") or ctx.get("scenic") or ctx.get("swim"):\n            return None',
            src)
