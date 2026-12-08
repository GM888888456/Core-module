# -*- coding: utf-8 -*-
"""model_router 测试：错误分类、五档认知路由（任务→档位→候选→降级链→主模型）、
健康缓存、候选解析。路由决策必须带 reason。

断言基于 src/nucleus/terminal/model_router.py 真实 API。
"""
import pytest

from nucleus.terminal import model_router as mr


class _Cfg:
    """配置源同构对象：get_str / cfg_str 都认。"""

    def __init__(self, mapping):
        self._m = dict(mapping)

    def get_str(self, key, default=""):
        return self._m.get(key, default)

    def cfg_str(self, key, default=""):
        return self._m.get(key, default)


class TestClassifyError:
    @pytest.mark.parametrize("exc,expected", [
        (TimeoutError("request timeout"), "timeout"),
        (RuntimeError("upstream timed out"), "timeout"),
        (ValueError("quota exceeded"), "quota_exceeded"),
        (ValueError("余额不足 payment required"), "quota_exceeded"),
        (ConnectionRefusedError("connection refused"), "provider_unavailable"),
        (RuntimeError("provider not found"), "provider_unavailable"),
        (ValueError("vision not support"), "capability_not_supported"),
        (ValueError("返回格式不对"), "invalid_output"),
        (ValueError("bad json decode"), "parse_error"),
        (RuntimeError("something else"), "unknown"),
    ])
    def test_kinds(self, exc, expected):
        assert mr.classify_error(exc) == expected

    def test_all_kinds_in_vocabulary(self):
        got = {mr.classify_error(e) for e in (
            TimeoutError("timeout"), ValueError("quota"),
            ConnectionRefusedError("connection"), ValueError("not support"),
            ValueError("invalid schema"), ValueError("json"), RuntimeError("x"),
        )}
        assert got <= set(mr.ERROR_KINDS)


class TestTierRouting:
    def test_task_tier_map(self):
        assert mr.ProviderRouter.tier_for_task("classify")[0] == "light"
        assert mr.ProviderRouter.tier_for_task("emotion")[0] == "light"
        assert mr.ProviderRouter.tier_for_task("understand")[0] == "mid"
        assert mr.ProviderRouter.tier_for_task("summarize")[0] == "mid"
        assert mr.ProviderRouter.tier_for_task("decide")[0] == "strong"
        assert mr.ProviderRouter.tier_for_task("plan")[0] == "strong"
        assert mr.ProviderRouter.tier_for_task("chat")[0] == "gen"
        assert mr.ProviderRouter.tier_for_task("retrieve")[0] == "embed"

    def test_no_model_tasks_skip_model(self):
        for task in ("tick", "heartbeat", "schedule", "bookkeep"):
            tier, reason = mr.ProviderRouter.tier_for_task(task)
            assert tier is None
            assert "不需要调模型" in reason          # 轻量调度器自己的活
            assert mr.ProviderRouter.needs_model(task) is False

    def test_unmapped_task_does_not_guess(self):
        tier, reason = mr.ProviderRouter.tier_for_task("dance")
        assert tier is None
        assert "未映射" in reason and "主模型" in reason
        assert mr.ProviderRouter.needs_model("dance") is False

    def test_mapped_task_needs_model(self):
        assert mr.ProviderRouter.needs_model("classify") is True

    def test_tier_candidates_order_and_dedupe(self):
        router = mr.ProviderRouter(config=_Cfg({
            "model_tier_light": "auxL1，auxL2",       # 中文逗号也认
            "aux_provider_classify": "auxL2,auxL3",   # 旧配置回落，去重
        }))
        assert router.tier_candidates(router, "light") == ("auxL1", "auxL2", "auxL3")

    def test_tier_candidates_empty_without_config(self):
        router = mr.ProviderRouter()
        assert router.tier_candidates(router, "light") == ()


class TestPickTier:
    def test_picks_configured_candidate_with_reason(self, run_async):
        router = mr.ProviderRouter(config=_Cfg({"model_tier_light": "auxL1,auxL2"}))

        async def getter(pid):
            return {"pid": pid}

        provider, tier, reason = run_async(
            router.pick_tier(None, "classify", getter))
        assert provider == {"pid": "auxL1"}
        assert tier == "light"
        assert "light 档" in reason and "auxL1" in reason

    def test_skips_unhealthy_and_missing(self, run_async):
        router = mr.ProviderRouter(config=_Cfg({"model_tier_light": "auxL1,auxL2"}))
        router.note("auxL1", False, RuntimeError("503"))   # 近期失败 → 跳过
        seen = []

        async def getter(pid):
            seen.append(pid)
            return {"pid": pid}

        provider, tier, reason = run_async(
            router.pick_tier(None, "classify", getter))
        assert provider == {"pid": "auxL2"}
        assert "auxL1" in reason and "跳过" in reason       # 说不清为什么跳过不行

    def test_getter_none_marks_unhealthy_and_falls_to_main(self, run_async):
        router = mr.ProviderRouter(config=_Cfg({"model_tier_light": "auxL1"}))

        async def getter(pid):
            return None                                    # 取不到 provider

        provider, tier, reason = run_async(
            router.pick_tier(None, "classify", getter))
        assert provider is None
        assert tier == "light"                             # 档位仍要说清
        assert "降级链" in reason and "主模型" in reason
        assert router.healthy("auxL1") is False            # 失败已记健康缓存

    def test_gen_tier_defaults_to_main_model(self, run_async):
        router = mr.ProviderRouter()

        async def getter(pid):
            return {"pid": pid}

        provider, tier, reason = run_async(
            router.pick_tier(None, "chat", getter))
        assert provider is None and tier == "gen"
        assert "主模型" in reason

    def test_no_model_task_returns_none_tier(self, run_async):
        router = mr.ProviderRouter()

        async def getter(pid):
            return {"pid": pid}

        provider, tier, reason = run_async(
            router.pick_tier(None, "tick", getter))
        assert (provider, tier) == (None, None)
        assert reason

    def test_stats_counts_tier_calls(self, run_async):
        router = mr.ProviderRouter(config=_Cfg({"model_tier_light": "auxL1"}))

        async def getter(pid):
            return {"pid": pid}

        run_async(router.pick_tier(None, "classify", getter))
        run_async(router.pick_tier(None, "emotion", getter))
        stats = router.stats()
        assert stats["tiers"]["light"] == 2
        assert "auxL1" in stats["health"]


class TestAuxiliaryCandidates:
    def test_candidates_parse_comma_list(self):
        router = mr.ProviderRouter(config=_Cfg(
            {"aux_provider_gen": "g1, g2，g3"}))
        assert router.candidates("gen") == ("g1", "g2", "g3")

    def test_candidates_empty_when_unconfigured(self):
        router = mr.ProviderRouter()
        assert router.candidates("gen") == ()

    def test_health_ttl_expiry(self):
        router = mr.ProviderRouter()
        router.note("p1", False)
        assert router.healthy("p1") is False
        # 直接拨回时间戳模拟 TTL 过期（健康状态只在内存，重启即清空）
        pid = "p1"
        ok, _ts, kind = router._health[pid]
        assert kind == mr.classify_error(None)   # note 无 exc → unknown
        router._health[pid] = (ok, _ts - mr.HEALTH_TTL - 1, kind)
        assert router.healthy("p1") is True      # TTL 过期 → 重新当它健康
        assert router.health()["p1"] == {"ok": False, "kind": kind}


class TestPickLegacyArity:
    def test_pick_resolves_candidates_without_arity_error(self, run_async):
        router = mr.ProviderRouter(config=_Cfg({"aux_provider_classify": "auxL1"}))

        async def getter(pid):
            return {"pid": pid}

        provider, reason = run_async(router.pick(None, "classify", getter))
        assert provider == {"pid": "auxL1"}