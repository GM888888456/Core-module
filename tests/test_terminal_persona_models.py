# -*- coding: utf-8 -*-
"""persona_models 测试：人格事实（只读）/短时状态（事件回放）/情绪向量/
回复策略/会话策略五对象分离，及 PersonaRuntime 装配。

断言基于 src/nucleus/terminal/persona_models.py 真实 API。
"""
import pytest

from nucleus.terminal.persona_models import (
    ConversationPolicy, EmotionState, PersonaProfile, PersonaRuntime,
    PersonaState, ReplyPolicy,
)


class TestPersonaProfile:
    def test_from_facts(self):
        profile = PersonaProfile.from_facts({
            "name": "阿莫", "aliases": "小明、阿明",
            "identity_line": "她是阿莫", "relations": {"spouse": "他"},
        })
        assert profile.name == "阿莫"
        assert profile.aliases == ("小明", "阿明")
        assert profile.identity_line == "她是阿莫"
        assert profile.relations == {"spouse": "他"}
        assert profile.source == "amo_data"

    def test_from_facts_alias_variants(self):
        assert PersonaProfile.from_facts({"alias_names": ["a", "b"]}).aliases \
            == ("a", "b")
        assert PersonaProfile.from_facts(
            {"persona_text": "正文"}).identity_line == "正文"
        assert PersonaProfile.from_facts(None) == PersonaProfile()

    def test_to_block_fail_open(self):
        empty = PersonaProfile()
        assert empty.to_block() == ""            # 空事实不注入假身份
        profile = PersonaProfile(name="阿莫", aliases=("小明",),
                                 identity_line="她是阿莫")
        block = profile.to_block()
        assert "阿莫" in block and "小明" in block and "她是阿莫" in block

    def test_profile_is_frozen(self):
        profile = PersonaProfile(name="阿莫")
        with pytest.raises(AttributeError):
            profile.name = "别人"


class TestEmotionState:
    def test_decay_toward_baseline(self):
        emo = EmotionState(valence=0.9, arousal=0.9, dominance=0.9)
        decayed = emo.decay(rate=0.5)
        assert decayed.valence == pytest.approx(0.7)
        assert decayed.arousal == pytest.approx(0.7)

    def test_blend(self):
        a = EmotionState(valence=0.0)
        b = EmotionState(valence=1.0)
        assert a.blend(b, weight=0.5).valence == pytest.approx(0.5)
        assert a.blend(b, weight=2.0).valence == pytest.approx(1.0)  # 权重夹住

    def test_dominant_label(self):
        assert EmotionState(valence=0.6, arousal=0.8).dominant_label() == "激动"
        assert EmotionState(valence=0.3, arousal=0.8).dominant_label() == "上头"
        assert EmotionState(valence=0.2, arousal=0.5).dominant_label() == "低落"
        assert EmotionState(valence=0.5, arousal=0.5,
                            dominance=0.8).dominant_label() == "强势"
        assert EmotionState().dominant_label() == "平稳"

    def test_to_dict(self):
        d = EmotionState(valence=0.6, arousal=0.8).to_dict()
        assert d["label"] == "激动" and d["valence"] == 0.6


class TestPersonaState:
    def test_apply_event_updates_state(self):
        state = PersonaState()
        state.apply_event({
            "type": "persona.state",
            "payload": {"scene": "group", "activity": "work", "health": "健康",
                        "mood_note": "忙",
                        "emotion": {"valence": 0.9, "arousal": 0.4},
                        "extra": {"venue": "公司"}, "updated_at": 123.0},
        })
        assert state.scene == "group" and state.activity == "work"
        assert state.emotion.valence == pytest.approx(0.9)
        assert state.emotion.arousal == pytest.approx(0.4)
        assert state.emotion.dominance == 0.5          # 未给的维度保持
        assert state.extra == {"venue": "公司"}
        assert state.updated_at == 123.0

    def test_unknown_event_type_ignored(self):
        state = PersonaState()
        state.apply_event({"type": "other.event", "payload": {"scene": "x"}})
        assert state.scene == "private"

    def test_to_events_roundtrip(self):
        state = PersonaState(scene="group", activity="work")
        events = state.to_events(now=42.0)
        assert len(events) == 1
        restored = PersonaState()
        restored.apply_event(events[0])
        assert restored.scene == "group" and restored.activity == "work"
        assert restored.updated_at == 42.0


class TestReplyPolicy:
    def test_default_probability(self):
        policy = ReplyPolicy()
        assert policy.probability(PersonaState(), "普通") == pytest.approx(0.95)

    def test_activity_and_health_factors(self):
        policy = ReplyPolicy()
        sleeping = PersonaState(activity="sleep")
        assert policy.probability(sleeping, "普通") == pytest.approx(0.95 * 0.02)
        sick = PersonaState(health="感冒")
        assert policy.probability(sick, "普通") == pytest.approx(0.95 * 0.55)

    def test_relation_floor_and_multiplier(self):
        policy = ReplyPolicy()
        # 睡眠中 + 相恋：地板 0.90 兜底
        assert policy.probability(PersonaState(activity="sleep"), "相恋") \
            == pytest.approx(0.90)
        # 仇恨：乘 0.2
        assert policy.probability(PersonaState(), "仇恨") == pytest.approx(0.19)

    def test_depressed_multiplier_and_bounds(self):
        policy = ReplyPolicy()
        assert policy.probability(PersonaState(), "普通", depressed=True) \
            == pytest.approx(0.95 * 0.35)
        clamped = ReplyPolicy(max_probability=0.5)
        assert clamped.probability(PersonaState(), "普通") == 0.5


class TestConversationPolicy:
    def test_recall_limit(self):
        policy = ConversationPolicy()
        assert policy.recall_limit(is_group=True, text_len=2) == 2   # 群聊短消息
        assert policy.recall_limit(is_group=True, text_len=10) == 4  # 群聊
        assert policy.recall_limit(is_group=False, text_len=1) == 6  # 私聊全局
        assert policy.recall_limit(True, 2, global_limit=1) == 1     # 全局更小听全局


class _Services:
    def __init__(self):
        self.events = []
        self.persona_facts = _Facts({"name": "阿莫", "aliases": "小明"})

    def now(self):
        return 1000.0

    def emit(self, event_type, payload):
        self.events.append((event_type, payload))


class _Facts:
    def __init__(self, facts):
        self._facts = facts

    def load_profile(self):
        return self._facts


class TestPersonaRuntime:
    def test_from_source(self):
        services = _Services()
        runtime = PersonaRuntime.from_source(services)
        assert runtime.profile.name == "阿莫"
        assert runtime.profile.aliases == ("小明",)
        assert isinstance(runtime.reply_policy, ReplyPolicy)
        assert isinstance(runtime.conversation_policy, ConversationPolicy)

    def test_from_source_fact_failure_fail_open(self):
        class BrokenFacts:
            def load_profile(self):
                raise RuntimeError("data platform down")

        class Svc:
            persona_facts = BrokenFacts()

        runtime = PersonaRuntime.from_source(Svc())
        assert runtime.profile.name == ""          # 拉不到事实 → 空 profile，不崩

    def test_update_state_emits_event(self):
        services = _Services()
        runtime = PersonaRuntime(PersonaProfile(name="阿莫"), services)
        runtime.update_state(activity="work", health="健康")
        assert runtime.state.activity == "work"
        assert runtime.state.updated_at == 1000.0
        assert len(services.events) == 1
        event_type, payload = services.events[0]
        assert event_type == "persona.state"
        assert payload["activity"] == "work"

    def test_replay_events_restores_state(self):
        runtime = PersonaRuntime(PersonaProfile(name="阿莫"))
        runtime.update_state(scene="group", activity="meal")
        events = runtime.state.to_events(now=7.0)
        fresh = PersonaRuntime(PersonaProfile(name="阿莫"))
        fresh.replay_events(events)
        assert fresh.state.scene == "group"
        assert fresh.state.activity == "meal"
        fresh.replay_events([])                    # 空回放不崩