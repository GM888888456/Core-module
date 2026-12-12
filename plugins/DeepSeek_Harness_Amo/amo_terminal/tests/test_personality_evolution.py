# -*- coding: utf-8 -*-
"""人格演化引擎·插件侧单测（2026-12-07，蓝图 B1 ⑦ / 任务 T14）。

覆盖：
  ① 客户端 fail-open：未配置/不可达一律返回 None/[]，绝不抛出；
  ② 链步骤 payload 构造正确（经历/证据/提案）；
  ③ 三层投影层隔离：即时状态永不写回 CORE/LONG_TERM；
  ④ 版本 append-only：旧版/重复版本不覆盖投影；
  ⑤ 不确定性保留：confidence/dissenting_evidence 随版本进入投影、可查。

    python -m pytest tests/test_personality_evolution.py -q
"""

from __future__ import annotations

import asyncio
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from amo_core.personality_evolution import (  # noqa: E402
    PersonalityEvolutionClient,
    PersonalityProjection,
)


def _run(coro):
    return asyncio.run(coro)


class _CapturingClient(PersonalityEvolutionClient):
    """捕获请求而不发网络：验证 payload 构造。"""

    def __init__(self) -> None:
        super().__init__("http://fake-platform", "tok")
        self.calls: list[tuple] = []

    async def _arequest(self, method, path, *, params=None, payload=None):
        self.calls.append((method, path, params, payload))
        if path == "/v1/persona/evolution/steps" and (payload or {}).get("stage") == "EXPERIENCE":
            return {"chain_id": "chain-abc"}
        return {"ok": True}


class TestClientFailOpen(unittest.TestCase):
    def test_unconfigured_client_returns_neutral(self):
        client = PersonalityEvolutionClient()  # 无 URL/token
        self.assertFalse(client.enabled)
        self.assertIsNone(_run(client.record_experience("k", "memory_events:e1")))
        self.assertIsNone(_run(client.record_cognition("chain-1", "judgment:j1")))
        self.assertIsNone(_run(client.record_state_delta("chain-1", {"mood": "calm"})))
        self.assertIsNone(_run(client.record_evidence("chain-1", "memory_events:e2")))
        self.assertIsNone(_run(client.evaluate("chain-1")))
        self.assertIsNone(_run(client.propose("chain-1", {"tendency": 0.4}, "r")))
        self.assertIsNone(_run(client.check_conflict("chain-1")))
        self.assertIsNone(_run(client.confirm("chain-1")))
        self.assertIsNone(_run(client.commit("chain-1")))
        self.assertEqual(_run(client.get_versions()), [])
        self.assertIsNone(_run(client.get_chain("chain-1")))

    def test_unreachable_platform_never_raises(self):
        # 关闭端口：URLError/ConnectionRefused 必须被 fail-open 兜住
        client = PersonalityEvolutionClient("http://127.0.0.1:1", "tok", timeout=1.0)
        self.assertTrue(client.enabled)
        self.assertIsNone(_run(client.record_experience("k", "memory_events:e1")))
        self.assertEqual(_run(client.get_versions()), [])
        self.assertIsNone(_run(client.commit("chain-1")))

    def test_empty_args_short_circuit(self):
        client = _CapturingClient()
        self.assertIsNone(_run(client.record_experience("", "memory_events:e1")))
        self.assertIsNone(_run(client.record_experience("k", "  ")))
        self.assertIsNone(_run(client.record_cognition("", "judgment:j1")))
        self.assertIsNone(_run(client.record_evidence("chain-1", "")))
        self.assertIsNone(_run(client.propose("chain-1", {}, "r")))
        self.assertEqual(client.calls, [])  # 未发任何请求


class TestClientPayloads(unittest.TestCase):
    def test_experience_cognition_evidence_payloads(self):
        client = _CapturingClient()
        chain = _run(client.record_experience(
            "proactive_communication", "memory_events:evt-12", note="主动问候被回应"))
        self.assertEqual(chain, "chain-abc")
        method, path, _params, payload = client.calls[0]
        self.assertEqual((method, path), ("POST", "/v1/persona/evolution/steps"))
        self.assertEqual(payload["stage"], "EXPERIENCE")
        self.assertEqual(payload["trait_key"], "proactive_communication")
        self.assertEqual(payload["trigger_event_ref"], "memory_events:evt-12")

        _run(client.record_cognition(chain, "judgment:j1", "主动沟通减少误解"))
        cog = client.calls[-1][3]
        self.assertEqual(cog["stage"], "COGNITION")
        self.assertEqual(cog["cognition_ref"], "judgment:j1")
        self.assertEqual(cog["interpretation"], "主动沟通减少误解")

        _run(client.record_evidence(chain, "memory_events:evt-13", kind="dissenting",
                                    occurred_at="2026-12-01T10:00:00+00:00"))
        ev = client.calls[-1][3]
        self.assertEqual(ev["stage"], "EVIDENCE")
        self.assertEqual(ev["evidence_kind"], "dissenting")
        self.assertEqual(ev["occurred_at"], "2026-12-01T10:00:00+00:00")

        # 非法 kind 回落 supporting（平台 CHECK 约束安全）
        _run(client.record_evidence(chain, "memory_events:evt-14", kind="weird"))
        self.assertEqual(client.calls[-1][3]["evidence_kind"], "supporting")

    def test_state_delta_and_proposal_payloads(self):
        client = _CapturingClient()
        _run(client.record_state_delta("chain-abc", {"mood": "relieved"},
                                       state_ref="amsm:s1"))
        delta = client.calls[-1][3]
        self.assertEqual(delta["stage"], "STATE_DELTA")
        self.assertEqual(delta["state_delta"], {"mood": "relieved"})
        self.assertEqual(delta["state_ref"], "amsm:s1")

        _run(client.propose("chain-abc", {"tendency": 0.4}, "主动沟通减少误解",
                            magnitude=0.1, direction="increase"))
        method, path, _params, payload = client.calls[-1]
        self.assertEqual((method, path), ("POST", "/v1/persona/evolution/propose"))
        self.assertEqual(payload["new_value"], {"tendency": 0.4})
        self.assertEqual(payload["magnitude"], 0.1)
        self.assertEqual(payload["direction"], "increase")
        self.assertEqual(payload["reason"], "主动沟通减少误解")

    def test_confirm_commit_versions_payloads(self):
        client = _CapturingClient()
        _run(client.confirm("chain-abc", authorized_by="user:墨辞烟"))
        _method, path, _p, payload = client.calls[-1]
        self.assertEqual(path, "/v1/persona/evolution/confirm")
        self.assertEqual(payload["authorized_by"], "user:墨辞烟")

        _run(client.commit("chain-abc"))
        self.assertEqual(client.calls[-1][1], "/v1/persona/evolution/commit")

        _run(client.get_versions("沈心沫", limit=5))
        _m, path, params, _payload = client.calls[-1]
        self.assertEqual(path, "/v1/persona/versions")
        self.assertEqual(params, {"subject_id": "沈心沫", "limit": "5"})


VERSION_V1 = {
    "version": 1,
    "based_on_version": None,
    "layers_snapshot": {
        "core": {"reality_and_uncertainty": {"policy": "不确定就说不确定"}},
        "long_term": {"proactive_communication": {"tendency": 0.30}},
    },
    "changes": [{"trait_key": "proactive_communication", "old_value": {},
                 "new_value": {"tendency": 0.30}}],
    "confidence": 0.55,
    "dissenting_evidence": [],
    "reason": "基线",
}
VERSION_V2 = {
    "version": 2,
    "based_on_version": 1,
    "layers_snapshot": {
        "core": {"reality_and_uncertainty": {"policy": "不确定就说不确定"}},
        "long_term": {"proactive_communication": {"tendency": 0.40}},
    },
    "changes": [{"trait_key": "proactive_communication",
                 "new_value": {"tendency": 0.40}}],
    "confidence": 0.75,
    "dissenting_evidence": [{"ref": "memory_events:d1", "kind": "dissenting",
                             "note": "有一次被冷淡回应"}],
    "reason": "长期互动中发现主动沟通减少误解",
}


class TestProjectionLayerIsolation(unittest.TestCase):
    def test_apply_version_updates_layers(self):
        proj = PersonalityProjection(subject_id="沈心沫")
        self.assertTrue(proj.apply_version(VERSION_V1))
        self.assertEqual(proj.current_version, 1)
        self.assertEqual(
            proj.long_term()["proactive_communication"]["tendency"], 0.30)
        self.assertEqual(
            proj.core()["reality_and_uncertainty"]["policy"], "不确定就说不确定")
        self.assertTrue(proj.apply_version(VERSION_V2))
        self.assertEqual(proj.current_version, 2)
        self.assertEqual(
            proj.long_term()["proactive_communication"]["tendency"], 0.40)
        # 不确定性保留：置信度与反方证据随版本进入投影
        self.assertAlmostEqual(proj.confidence, 0.75)
        self.assertEqual(len(proj.dissenting_evidence), 1)

    def test_append_only_rejects_old_or_duplicate_versions(self):
        proj = PersonalityProjection()
        self.assertTrue(proj.apply_version(VERSION_V2))
        self.assertFalse(proj.apply_version(VERSION_V1))   # 旧版不覆盖
        self.assertFalse(proj.apply_version(VERSION_V2))   # 重复版本不覆盖
        self.assertEqual(proj.current_version, 2)
        self.assertEqual(
            proj.long_term()["proactive_communication"]["tendency"], 0.40)
        self.assertFalse(proj.apply_version({"version": "x"}))
        self.assertFalse(proj.apply_version({"version": 3}))  # 无 snapshot

    def test_immediate_state_never_penetrates_up_layers(self):
        proj = PersonalityProjection()
        proj.apply_version(VERSION_V1)
        core_before = proj.core()
        long_before = proj.long_term()
        # 即时状态变化：只更新即时层
        proj.apply_state_delta({"mood": "relieved", "energy": 0.7,
                               "attention": "人际"})
        self.assertEqual(proj.immediate()["mood"], "relieved")
        self.assertEqual(proj.core(), core_before)          # 核心不被穿透
        self.assertEqual(proj.long_term(), long_before)     # 长期不被穿透
        # 非即时维度混入 state_delta → 忽略（防御）
        proj.apply_state_delta({"tendency": 0.99})
        self.assertEqual(proj.long_term(), long_before)
        # 快照里混入即时维度 → 丢弃（层隔离）
        dirty = {
            "version": 3,
            "layers_snapshot": {
                "core": {"mood": "happy"},
                "long_term": {"emotion": "excited", "other": 1},
            },
            "confidence": 0.6,
        }
        self.assertTrue(proj.apply_version(dirty))
        self.assertNotIn("mood", proj.core())
        self.assertNotIn("emotion", proj.long_term())
        self.assertEqual(proj.long_term()["other"], 1)

    def test_core_read_only_from_projection_side(self):
        proj = PersonalityProjection()
        proj.apply_version(VERSION_V1)
        core = proj.core()
        core["reality_and_uncertainty"] = {"policy": "被篡改"}  # 改副本
        self.assertEqual(
            proj.core()["reality_and_uncertainty"]["policy"], "不确定就说不确定")
        # 投影侧没有任何修改 core/long_term 的公开入口
        public = {n for n in dir(proj) if not n.startswith("_")}
        self.assertFalse({"set_core", "update_core", "set_long_term"} & public)

    def test_persona_fragment_and_latest_loader(self):
        proj = PersonalityProjection(subject_id="沈心沫",
                                     immediate_provider=lambda: {"mood": "平稳"})
        self.assertFalse(proj.load_latest_version([]))
        versions = [VERSION_V2, VERSION_V1]  # 平台返回新→旧
        self.assertTrue(proj.load_latest_version(versions))
        self.assertEqual(proj.current_version, 2)
        fragment = proj.to_persona_fragment()
        self.assertEqual(fragment["subject_id"], "沈心沫")
        self.assertEqual(fragment["persona_version"], 2)
        self.assertAlmostEqual(fragment["confidence"], 0.75)
        self.assertEqual(fragment["dissenting_evidence_count"], 1)
        self.assertEqual(fragment["last_evolution_reason"],
                         "长期互动中发现主动沟通减少误解")
        self.assertEqual(fragment["immediate_facets"]["mood"], "平稳")
        self.assertEqual(
            fragment["long_term"]["proactive_communication"]["tendency"], 0.40)


class TestGradualEvolutionInstance(unittest.TestCase):
    """实例④：不擅长主动沟通 → 渐进提高倾向（投影侧只读消费版本）。"""

    def test_gradual_change_comes_from_versions_not_files(self):
        proj = PersonalityProjection(subject_id="沈心沫")
        baseline = {
            "version": 1,
            "layers_snapshot": {
                "core": {},
                "long_term": {"proactive_communication": {
                    "tendency": 0.30, "history": "原本不擅长主动沟通"}},
            },
            "confidence": 0.5,
            "dissenting_evidence": [],
            "reason": "基线",
        }
        proj.apply_version(baseline)
        # 单次互动：只有即时状态变化 → 长期人格不动
        proj.apply_state_delta({"mood": "紧张", "current_motivation": "避免误解"})
        self.assertEqual(
            proj.long_term()["proactive_communication"]["tendency"], 0.30)
        # 证据累积后的新版本（平台侧阈值/冲突/确认后产生）→ 渐进 +0.10
        grown = {
            "version": 2,
            "layers_snapshot": {
                "core": {},
                "long_term": {"proactive_communication": {
                    "tendency": 0.40, "history": "原本不擅长主动沟通"}},
            },
            "confidence": 0.75,
            "dissenting_evidence": [{"ref": "e:d1", "kind": "dissenting"}],
            "reason": "长期互动中发现主动沟通减少误解",
        }
        self.assertTrue(proj.apply_version(grown))
        self.assertEqual(
            proj.long_term()["proactive_communication"]["tendency"], 0.40)
        self.assertEqual(proj.current_version, 2)
        # 渐进不是跳变：0.30→0.40（+0.10），且核心层全程未动
        self.assertEqual(proj.core(), {})
        # 不确定性保留
        self.assertAlmostEqual(proj.confidence, 0.75)
        self.assertEqual(len(proj.dissenting_evidence), 1)


if __name__ == "__main__":
    unittest.main()