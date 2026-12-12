# -*- coding: utf-8 -*-
"""五档认知路由的测试（蓝图 B1 ④）。

验收口径（蓝图原文）：
- 每档一个路由决策测试；
- 降级链测试（轻量失败→中等→主模型，reason 可解释）；
- 「模型不可用时人格状态不丢」测试（状态在插件/平台，不在模型）；
- 轻量调度器管时间/事件/状态，只在要理解/推理/规划/反思时调模型（省成本）。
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
    spec = importlib.util.spec_from_file_location("amo_provider_router_mt",
                                                  os.path.join(ROOT, "amo_core/provider_router.py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


PR = load()


class ConfPlugin:
    """按 dict 发配置的假插件（aux_provider_* 与 model_tier_* 都认）。"""

    def __init__(self, conf=None):
        self.conf = dict(conf or {})

    def cfg_str(self, key, default=""):
        return self.conf.get(key, default)


def all_available(*ids):
    async def getter(pid):
        return "provider:" + pid if pid in ids else None
    return getter


class TierMappingTest(unittest.TestCase):
    """任务→档位映射：蓝图 ④ 的表。"""

    def test_light_tasks(self):
        for task in ("classify", "emotion", "extract", "judge"):
            tier, reason = PR.ProviderRouter.tier_for_task(task)
            self.assertEqual(tier, "light", task)
            self.assertIn("轻量", reason)

    def test_mid_tasks(self):
        for task in ("understand", "relation", "summarize"):
            tier, _ = PR.ProviderRouter.tier_for_task(task)
            self.assertEqual(tier, "mid", task)

    def test_strong_tasks(self):
        for task in ("decide", "plan", "reflect", "conflict"):
            tier, _ = PR.ProviderRouter.tier_for_task(task)
            self.assertEqual(tier, "strong", task)

    def test_gen_tasks(self):
        for task in ("gen", "chat", "express", "polish"):
            tier, _ = PR.ProviderRouter.tier_for_task(task)
            self.assertEqual(tier, "gen", task)

    def test_embed_tasks(self):
        for task in ("embed", "retrieve", "similar", "memory_retrieval"):
            tier, _ = PR.ProviderRouter.tier_for_task(task)
            self.assertEqual(tier, "embed", task)

    def test_no_model_tasks_skip_model(self):
        # 轻量调度器自己的活：不调模型（不每秒循环调模型，省成本）
        for task in ("tick", "heartbeat", "schedule", "state_write", "event_record"):
            self.assertFalse(PR.ProviderRouter.needs_model(task), task)
            tier, reason = PR.ProviderRouter.tier_for_task(task)
            self.assertIsNone(tier)
            self.assertIn("不需要调模型", reason)

    def test_cognitive_tasks_need_model(self):
        for task in ("classify", "summarize", "decide", "chat", "retrieve"):
            self.assertTrue(PR.ProviderRouter.needs_model(task), task)

    def test_unknown_task_does_not_guess(self):
        tier, reason = PR.ProviderRouter.tier_for_task("量子波动速读")
        self.assertIsNone(tier)
        self.assertIn("未映射", reason)
        self.assertIn("不猜", reason)


class TierPickTest(unittest.TestCase):
    """每档一个路由决策测试（新配置 model_tier_<tier> 优先）。"""

    def test_light_picks_tier_config(self):
        router = PR.ProviderRouter()
        plugin = ConfPlugin({"model_tier_light": "cheap-a", "aux_provider_extract": "old-x"})
        provider, tier, reason = asyncio.run(
            router.pick_tier(plugin, "classify", all_available("cheap-a", "old-x")))
        self.assertEqual((provider, tier), ("provider:cheap-a", "light"))
        self.assertIn("light 档", reason)
        self.assertIn("cheap-a", reason)

    def test_mid_picks_tier_config(self):
        router = PR.ProviderRouter()
        plugin = ConfPlugin({"model_tier_mid": "mid-b"})
        provider, tier, reason = asyncio.run(
            router.pick_tier(plugin, "summarize", all_available("mid-b")))
        self.assertEqual((provider, tier), ("provider:mid-b", "mid"))
        self.assertIn("mid-b", reason)

    def test_strong_picks_tier_config(self):
        router = PR.ProviderRouter()
        plugin = ConfPlugin({"model_tier_strong": "brain-c"})
        provider, tier, _ = asyncio.run(
            router.pick_tier(plugin, "decide", all_available("brain-c")))
        self.assertEqual((provider, tier), ("provider:brain-c", "strong"))

    def test_gen_goes_main_by_default(self):
        # 生成档默认就是主模型（persona/chat 既有），不另配模型
        router = PR.ProviderRouter()
        provider, tier, reason = asyncio.run(
            router.pick_tier(ConfPlugin({}), "chat", all_available()))
        self.assertIsNone(provider)
        self.assertEqual(tier, "gen")
        self.assertIn("主模型", reason)

    def test_embed_routes_to_platform(self):
        # 嵌入走平台 local_semantic/memory_embeddings，不经 LLM 辅助路由
        router = PR.ProviderRouter()
        provider, tier, reason = asyncio.run(
            router.pick_tier(ConfPlugin({}), "retrieve", all_available()))
        self.assertIsNone(provider)
        self.assertEqual(tier, "embed")
        self.assertIn("local_semantic", reason)

    def test_tier_config_beats_legacy_aux(self):
        # 新配置优先于旧 aux（旧配置仍在回落链里，不破坏现网）
        router = PR.ProviderRouter()
        plugin = ConfPlugin({"model_tier_light": "new-one",
                             "aux_provider_extract": "old-one"})
        provider, _, reason = asyncio.run(
            router.pick_tier(plugin, "extract", all_available("new-one", "old-one")))
        self.assertEqual(provider, "provider:new-one")
        self.assertIn("new-one", reason)

    def test_legacy_aux_still_works_when_tier_empty(self):
        # 不破坏现网：model_tier_* 全空时，老 aux_provider_extract 照常用
        router = PR.ProviderRouter()
        plugin = ConfPlugin({"aux_provider_extract": "old-one"})
        provider, tier, _ = asyncio.run(
            router.pick_tier(plugin, "classify", all_available("old-one")))
        self.assertEqual((provider, tier), ("provider:old-one", "light"))

    def test_stats_counts_tiers(self):
        router = PR.ProviderRouter()
        plugin = ConfPlugin({"model_tier_light": "a"})
        asyncio.run(router.pick_tier(plugin, "classify", all_available("a")))
        asyncio.run(router.pick_tier(plugin, "emotion", all_available("a")))
        asyncio.run(router.pick_tier(plugin, "decide", all_available()))
        stats = router.stats()
        self.assertEqual(stats["tiers"], {"light": 2, "strong": 1})


class FallbackChainTest(unittest.TestCase):
    """降级链：轻量失败→中等→主模型，reason 可解释。"""

    def test_light_unconfigured_falls_to_mid(self):
        router = PR.ProviderRouter()
        plugin = ConfPlugin({"model_tier_mid": "mid-b"})   # light 没配，mid 配了
        provider, tier, reason = asyncio.run(
            router.pick_tier(plugin, "classify", all_available("mid-b")))
        self.assertEqual((provider, tier), ("provider:mid-b", "mid"))
        self.assertIn("light 档未配置", reason)      # 为什么没用轻量档，说得出来
        self.assertIn("mid-b", reason)

    def test_light_all_fail_falls_to_mid(self):
        # 轻量候选存在但全取不到 → 降级到中等档
        router = PR.ProviderRouter()
        plugin = ConfPlugin({"model_tier_light": "dead-a", "model_tier_mid": "mid-b"})
        provider, tier, reason = asyncio.run(
            router.pick_tier(plugin, "classify", all_available("mid-b")))
        self.assertEqual((provider, tier), ("provider:mid-b", "mid"))
        self.assertIn("dead-a", reason)             # 轻量档谁挂了，说得出来

    def test_whole_chain_empty_goes_main_with_state_note(self):
        # 全链路无可用 → 主模型；人格状态不丢（状态在插件/平台，不在模型）
        router = PR.ProviderRouter()
        provider, tier, reason = asyncio.run(
            router.pick_tier(ConfPlugin({}), "classify", all_available()))
        self.assertIsNone(provider)
        self.assertEqual(tier, "light")
        self.assertIn("主模型", reason)
        self.assertIn("人格状态", reason)

    def test_unhealthy_candidate_skipped_with_reason(self):
        router = PR.ProviderRouter()
        router.note("bad-a", False, TimeoutError("timed out"))
        plugin = ConfPlugin({"model_tier_light": "bad-a,mid-ok"})
        provider, tier, reason = asyncio.run(
            router.pick_tier(plugin, "classify", all_available("mid-ok")))
        self.assertEqual((provider, tier), ("provider:mid-ok", "light"))
        self.assertIn("bad-a", reason)              # 跳过谁、为什么，说得出来


class PersonaNotInModelTest(unittest.TestCase):
    """模型不可用时人格状态不丢：状态真源在插件/平台（psyche/state），不在模型层。"""

    def test_router_holds_no_persona_state(self):
        # 路由器实例只许有路由观测数据；出现状态字段就是回归
        router = PR.ProviderRouter()
        self.assertEqual(set(vars(router).keys()),
                         {"_health", "_calls", "_tier_calls"})

    def test_all_providers_dead_state_untouched(self):
        # 模拟「模型全挂」：pick_tier 正常返回主模型决策，不抛错、不写状态
        router = PR.ProviderRouter()
        plugin = ConfPlugin({"model_tier_light": "dead-a", "model_tier_mid": "dead-b"})

        async def dead_getter(pid):
            return None

        provider, tier, reason = asyncio.run(
            router.pick_tier(plugin, "decide", dead_getter))
        self.assertIsNone(provider)                 # 走主模型
        self.assertEqual(tier, "strong")            # 档位判断不受模型可用性影响
        self.assertIn("主模型", reason)
        # 状态侧（假 psyche）全程没被碰过
        self.assertEqual(set(vars(plugin).keys()), {"conf"})

    def test_module_exports_no_state_store(self):
        # 模型层模块不 import/持有状态存储——只导出路由工具
        for name in PR.__all__:
            self.assertTrue(hasattr(PR, name), name)
        source = open(os.path.join(ROOT, "amo_core/provider_router.py"),
                      encoding="utf-8").read()
        self.assertNotIn("import psyche", source)
        self.assertNotIn("import state", source)


if __name__ == "__main__":
    unittest.main(verbosity=2)