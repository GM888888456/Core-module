# -*- coding: utf-8 -*-
"""动机客户端（amo_core/motivation_client.py）单测：fail-open + 载荷拼装。

沿用插件测试惯例（unittest + importlib 按路径加载，无包导入）。覆盖：
- build_intend_payload 只映射不发明；
- MotivationClient.enabled / from_env 配置；
- rank_intentions：成功返回排序意愿；不可达/异常/结构异常 → None（fail-open，
  不阻断 life_timeline 本地逻辑）；
- fetch_ranked_intentions / rank_intentions_sync 便捷入口；
- _clamp_timeout 边界。
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def load():
    spec = importlib.util.spec_from_file_location(
        "amo_motivation_client",
        os.path.join(ROOT, "amo_core", "motivation_client.py"),
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


MC = load()

SAMPLE_RESPONSE = {
    "fingerprint": "abc123",
    "evaluated_at": "2026-12-06T05:33:00+00:00",
    "top": {"intention_id": "intent-1", "kind": "REST", "label": "想休息"},
    "intentions": [
        {
            "intention_id": "intent-1",
            "kind": "REST",
            "label": "想休息",
            "score": 0.9,
            "stage": "FORMED",
            "drivers": [
                {"source": "ENERGY", "label": "精力：不足", "weight": 0.5,
                 "evidence": {"state_key": "energy", "value": 20}}
            ],
            "attrs": {},
            "evaluation": {"decision": "EXECUTE", "plan_change_reason": None},
        }
    ],
}


class PayloadTest(unittest.TestCase):
    def test_build_payload_maps_all_fields(self):
        payload = MC.build_intend_payload(
            mood={"sadness": 70},
            energy=20,
            money=20,
            weather="rain",
            interests=[{"item": "读书"}],
            past=[{"id": "e1"}],
            needs={"hunger": 80},
            time_of_day="night",
            max_distance_km=10,
            time_budget_min=60,
            fallbacks=[{"kind": "EAT"}],
            now="2026-12-06T05:33:00+00:00",
        )
        assert payload["mood"] == {"sadness": 70}
        assert payload["energy"] == 20
        assert payload["money"] == 20
        assert payload["weather"] == "rain"
        assert payload["interests"] == [{"item": "读书"}]
        assert payload["past"] == [{"id": "e1"}]
        assert payload["needs"] == {"hunger": 80}
        assert payload["time_of_day"] == "night"
        assert payload["max_distance_km"] == 10
        assert payload["time_budget_min"] == 60
        assert payload["fallbacks"] == [{"kind": "EAT"}]
        assert payload["now"] == "2026-12-06T05:33:00+00:00"

    def test_build_payload_omits_absent_fields(self):
        payload = MC.build_intend_payload()
        assert payload == {}
        payload = MC.build_intend_payload(mood={"joy": 80}, money=0)
        assert payload == {"mood": {"joy": 80}, "money": 0}


class TimeoutTest(unittest.TestCase):
    def test_clamp_timeout_bounds(self):
        assert MC._clamp_timeout(0.1) == 1.0
        assert MC._clamp_timeout(999) == 30.0
        assert MC._clamp_timeout(None) == 6.0
        assert MC._clamp_timeout("bad") == 6.0
        assert MC._clamp_timeout(float("inf")) == 6.0


class ClientConfigTest(unittest.TestCase):
    def test_enabled_requires_base_url_and_token(self):
        assert MC.MotivationClient("http://x", "t").enabled is True
        assert MC.MotivationClient("", "t").enabled is False
        assert MC.MotivationClient("http://x", "").enabled is False

    def test_from_env_readsAMO_DATA_vars(self):
        saved = {k: os.environ.get(k) for k in
                 ("AMO_DATA_API_URL", "AMO_DATA_API_TOKEN", "AMO_DATA_TIMEOUT")}
        os.environ["AMO_DATA_API_URL"] = "http://platform:8000"
        os.environ["AMO_DATA_API_TOKEN"] = "tok"
        os.environ["AMO_DATA_TIMEOUT"] = "3"
        try:
            client = MC.MotivationClient.from_env()
            assert client.base_url == "http://platform:8000"
            assert client.token == "tok"
            assert client.timeout == 3.0
            assert client.enabled is True
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


class RankIntentionsTest(unittest.TestCase):
    def _client(self, transport):
        return MC.MotivationClient("http://platform:8000", "tok", transport=transport)

    def test_success_returns_ranked_intentions(self):
        captured = {}

        def transport(url, payload, timeout):
            captured["url"] = url
            captured["payload"] = payload
            captured["timeout"] = timeout
            return SAMPLE_RESPONSE

        client = self._client(transport)
        result = asyncio.run(client.rank_intentions({"mood": {"sadness": 70}}))
        assert result == SAMPLE_RESPONSE["intentions"]
        assert captured["url"] == "http://platform:8000/v1/motivation/intend"
        assert captured["payload"] == {"mood": {"sadness": 70}}

    def test_unreachable_transport_fails_open(self):
        def transport(url, payload, timeout):
            raise OSError("connection refused")

        client = self._client(transport)
        assert asyncio.run(client.rank_intentions({})) is None

    def test_bad_response_shape_fails_open(self):
        client = self._client(lambda url, payload, timeout: {"nope": True})
        assert asyncio.run(client.rank_intentions({})) is None

        client2 = self._client(lambda url, payload, timeout: {"intentions": "not-a-list"})
        assert asyncio.run(client2.rank_intentions({})) is None

    def test_disabled_client_fails_open_without_transport(self):
        client = MC.MotivationClient("", "")
        # enabled=False → 直接 None，不应触碰 transport
        assert asyncio.run(client.rank_intentions({})) is None


class FetchConvenienceTest(unittest.TestCase):
    def test_fetch_uses_provided_client_and_payload(self):
        calls = {}

        def transport(url, payload, timeout):
            calls["payload"] = payload
            return SAMPLE_RESPONSE

        client = MC.MotivationClient("http://p", "t", transport=transport)
        result = asyncio.run(
            MC.fetch_ranked_intentions({"energy": 20}, client=client)
        )
        assert result == SAMPLE_RESPONSE["intentions"]
        assert calls["payload"] == {"energy": 20}

    def test_fetch_builds_payload_from_fields(self):
        captured = {}

        def transport(url, payload, timeout):
            captured["payload"] = payload
            return SAMPLE_RESPONSE

        client = MC.MotivationClient("http://p", "t", transport=transport)
        asyncio.run(
            MC.fetch_ranked_intentions(client=client, mood={"joy": 80}, money=5)
        )
        assert captured["payload"] == {"mood": {"joy": 80}, "money": 5}

    def test_fetch_fails_open_on_error(self):
        def transport(url, payload, timeout):
            raise TimeoutError("slow platform")

        client = MC.MotivationClient("http://p", "t", transport=transport)
        assert asyncio.run(MC.fetch_ranked_intentions(client=client, money=1)) is None


class SyncConvenienceTest(unittest.TestCase):
    def test_rank_intentions_sync_success_and_fail_open(self):
        ok = MC.MotivationClient(
            "http://p", "t", transport=lambda url, payload, timeout: SAMPLE_RESPONSE
        )
        assert MC.rank_intentions_sync({"a": 1}, client=ok) == SAMPLE_RESPONSE["intentions"]

        def broken(url, payload, timeout):
            raise OSError("x")

        bad = MC.MotivationClient("http://p", "t", transport=broken)
        assert MC.rank_intentions_sync({"a": 1}, client=bad) is None

        disabled = MC.MotivationClient("", "")
        assert MC.rank_intentions_sync({"a": 1}, client=disabled) is None


class RankIntentionsModuleLevelTest(unittest.TestCase):
    """模块级同步 rank_intentions(state)：life_timeline 直接调的入口。"""

    def test_translates_life_state_to_payload(self):
        captured = {}

        def transport(url, payload, timeout):
            captured["payload"] = payload
            return SAMPLE_RESPONSE

        client = MC.MotivationClient("http://p", "t", transport=transport)
        state = {
            "mood": {"joy": 80, "sadness": 20},
            "energy": 25,
            "hunger": 40,
            "cash_cents": 8000,
            "hour": 23,
            "weather": "rain",
            "interests": [{"item": "读书"}],
        }
        result = MC.rank_intentions(state, client=client)
        assert isinstance(result, list) and result
        p = captured["payload"]
        assert p["money"] == 80.0           # cash_cents 8000 → 80 元
        assert p["time_of_day"] == "night"  # hour 23 → night
        assert p["energy"] == 25
        assert p["needs"] == {"hunger": 40}
        assert p["weather"] == "rain"
        assert p["interests"] == [{"item": "读书"}]
        assert p["mood"] == {"joy": 80, "sadness": 20}

    def test_flattens_evidence_and_plan_change_reason(self):
        # life_timeline decide_by_motivation 读顶层 evidence / plan_change_reason
        def transport(url, payload, timeout):
            return SAMPLE_RESPONSE

        client = MC.MotivationClient("http://p", "t", transport=transport)
        result = MC.rank_intentions({"energy": 20}, client=client)
        intent = result[0]
        assert "evidence" in intent  # 顶层别名（由 drivers 聚合）
        assert intent["evidence"]["sources"] == ["ENERGY"]
        assert intent["evidence"]["evidence"][0]["state_key"] == "energy"
        assert "plan_change_reason" in intent  # 顶层别名（由 evaluation 提出）
        assert intent["plan_change_reason"] is None
        # 原始结构保留
        assert intent["drivers"][0]["evidence"]["state_key"] == "energy"
        assert intent["evaluation"]["decision"] == "EXECUTE"

    def test_daytime_hour_has_no_time_of_day(self):
        captured = {}

        def transport(url, payload, timeout):
            captured["payload"] = payload
            return SAMPLE_RESPONSE

        client = MC.MotivationClient("http://p", "t", transport=transport)
        MC.rank_intentions({"hour": 14}, client=client)
        assert "time_of_day" not in captured["payload"]

    def test_disabled_fails_open(self):
        client = MC.MotivationClient("", "")
        assert MC.rank_intentions({"energy": 20}, client=client) is None

    def test_transport_error_fails_open(self):
        def broken(url, payload, timeout):
            raise OSError("unreachable")

        client = MC.MotivationClient("http://p", "t", transport=broken)
        assert MC.rank_intentions({"energy": 20}, client=client) is None

    def test_bad_shape_fails_open(self):
        client = MC.MotivationClient("http://p", "t",
                                     transport=lambda u, p, t: {"x": 1})
        assert MC.rank_intentions({"energy": 20}, client=client) is None


class ProactiveInitiativeTest(unittest.TestCase):
    """suggest_proactive_initiative：内部状态自主决定「主动发起什么」。"""

    def test_sick_triggers_comfort(self):
        out = MC.suggest_proactive_initiative({"health": {"sick": True}})
        assert out["kind"] == "comfort"
        assert "health.sick" in out["evidence"]

    def test_pain_triggers_comfort(self):
        out = MC.suggest_proactive_initiative({"period": {"pain": 8}})
        assert out["kind"] == "comfort"

    def test_sadness_triggers_comfort(self):
        out = MC.suggest_proactive_initiative({"feel_rel": {"sadness": 70}})
        assert out["kind"] == "comfort"

    def test_low_energy_triggers_rest_care(self):
        out = MC.suggest_proactive_initiative({"feel": {"energy": 20}})
        assert out["kind"] == "rest_care"

    def test_joy_triggers_share(self):
        out = MC.suggest_proactive_initiative({"feel": {"joy": 85, "energy": 70}})
        assert out["kind"] == "share"

    def test_social_intention_triggers_company(self):
        intentions = [{"kind": "TALK", "label": "想找人说说话"}]
        out = MC.suggest_proactive_initiative(
            {"feel": {"energy": 70, "joy": 40}}, intentions=intentions)
        assert out["kind"] == "company"
        assert any("TALK" in e for e in out["evidence"])

    def test_no_signal_returns_none(self):
        out = MC.suggest_proactive_initiative({"feel": {"joy": 50, "energy": 60}})
        assert out is None

    def test_feel_and_feel_rel_merge(self):
        # joy/energy 来自 feel，fatigue 来自 feel_rel（叠加优先）
        out = MC.suggest_proactive_initiative({
            "feel": {"joy": 40, "energy": 60},
            "feel_rel": {"fatigue": 80},
        })
        assert out["kind"] == "comfort"  # fatigue>=72

    def test_unresolved_triggers_arrange(self):
        out = MC.suggest_proactive_initiative({
            "feel": {"joy": 40, "energy": 70},
            "yesterday_unresolved": [{"label": "去公园散步", "reason": "赶不回来"}],
        })
        assert out["kind"] == "arrange"
        assert "去公园散步" in out["topic_hint"]
        assert "yesterday_unresolved" in out["evidence"][0]

    def test_past_experience_triggers_share_experience(self):
        out = MC.suggest_proactive_initiative({
            "feel": {"joy": 40, "energy": 70},
            "past_experiences": [{"place": "图书馆", "valence": 0.8}],
        })
        assert out["kind"] == "share_experience"
        assert "图书馆" in out["topic_hint"]

    def test_interests_trigger_topic(self):
        out = MC.suggest_proactive_initiative({
            "feel": {"joy": 40, "energy": 70},
            "interests": [{"item": "与墨辞烟一起读书"}],
        })
        assert out["kind"] == "topic"
        assert "读书" in out["topic_hint"]

    def test_night_triggers_goodnight_rhythm(self):
        out = MC.suggest_proactive_initiative(
            {"feel": {"joy": 40, "energy": 70}, "time": "23:30"})
        assert out["kind"] == "goodnight"

    def test_morning_triggers_morning_rhythm(self):
        out = MC.suggest_proactive_initiative(
            {"feel": {"joy": 40, "energy": 70}, "time": "07:00"})
        assert out["kind"] == "morning"

    def test_bad_weather_triggers_care_weather(self):
        out = MC.suggest_proactive_initiative(
            {"feel": {"joy": 40, "energy": 70}, "weather_text": "大雨"})
        assert out["kind"] == "care_weather"
        assert "雨" in out["evidence"][0]

    def test_emotional_need_outranks_rhythm_and_weather(self):
        # 生病（comfort）优先于作息/天气等温和发起
        out = MC.suggest_proactive_initiative({
            "health": {"sick": True},
            "time": "23:30",
            "weather_text": "大雨",
        })
        assert out["kind"] == "comfort"


class PayloadTranslationTest(unittest.TestCase):
    def test_payload_from_life_state_maps_and_omits(self):
        p = MC._payload_from_life_state({
            "mood": {"joy": 70}, "energy": 55, "cash_cents": 1250,
            "hour": 3, "interests": [{"item": "书"}],
            "past_experiences": [{"id": "e"}],
        })
        assert p["money"] == 12.5
        assert p["time_of_day"] == "night"  # hour 3 → night
        assert p["energy"] == 55
        assert p["interests"] == [{"item": "书"}]
        assert p["past"] == [{"id": "e"}]
        assert "needs" not in p  # 无 hunger/satiety
        # 空 state → 空载荷（不发明）
        assert MC._payload_from_life_state({}) == {}

    def test_payload_passes_yesterday_unresolved(self):
        p = MC._payload_from_life_state({
            "yesterday_unresolved": [{"label": "去公园", "kind": "overflow"}],
        })
        assert p["yesterday_unresolved"] == [{"label": "去公园", "kind": "overflow"}]
        # alias 也认
        assert MC._payload_from_life_state(
            {"unresolved": [{"label": "x"}]})["yesterday_unresolved"] == [{"label": "x"}]


class StateFromSnapTest(unittest.TestCase):
    """state_from_snap：human_state snap → 动机引擎 state（proactive 路径用）。"""

    def test_translates_snap_to_engine_state(self):
        snap = {
            "feel_rel": {"joy": 70, "sadness": 30, "love": 60},
            "feel": {"energy": 25, "hunger": 40, "desire_mind": 65},
            "weather": {"tag": "rain", "text": "雨"},
            "time": "23:30",
        }
        state = MC.state_from_snap(snap)
        assert state["mood"]["joy"] == 70           # 七情来自 feel_rel（50=平常）
        assert state["mood"]["desire_mind"] == 65   # 六欲来自 feel
        assert state["energy"] == 25
        assert state["hunger"] == 40
        assert state["weather"] == "rain"           # tag 优先于 text
        assert state["hour"] == 23

    def test_empty_snap(self):
        assert MC.state_from_snap({}) == {}
        assert MC.state_from_snap(None) == {}

    def test_company_fires_from_social_intention(self):
        # 端到端语义：snap 状态 + 社交意愿 → company（想陪）自主发起
        snap = {"feel": {"energy": 70}, "time": "14:00"}
        intentions = [{"kind": "TALK", "label": "想找人说说话"}]
        out = MC.suggest_proactive_initiative(snap, intentions=intentions)
        assert out["kind"] == "company"
        assert "想找人说说话" in out["topic_hint"]


if __name__ == "__main__":
    unittest.main()