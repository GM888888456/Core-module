# -*- coding: utf-8 -*-
"""mining 模块接入回归（2026-12-06 mine-fuse）。

锁住 5 个抄进来模块与现有功能的接点（wiring 最小化、fail-open）：

- special_days   → world/dates：hint 叠通用日子（solemn 压 meme）、upcoming 合并；
- sleep_ledger   → sleep_cycle：醒来记账本、亏空→陪聊宽限、困意爬坡、熬夜分档；
- emotion_extras → human_state：态度矩阵/意愿四档进 mental_text、负向偏差放大；
- sentiment_tiers→ human_state：affect_event 分档、affect_on_message 权重合成；
- sim_discipline → ticker：补写日记 prompt 带截止纪律。

    cd /data/astrbot/plugins/DeepSeek_Harness_Amo_Terminal
    python3 -m pytest tests/test_mining_wiring.py -q
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import types
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def _stub_astrbot():
    """桩 astrbot：真实包可导入就不动，只补缺失的子模块（同 test_action_consent）。"""
    try:
        import astrbot  # noqa: F401
        return
    except Exception:
        pass

    class StubModule(types.ModuleType):
        def __getattr__(self, name):
            if name.startswith("__"):
                raise AttributeError(name)
            if name == "logger":
                import logging
                obj = logging.getLogger("amo_stub")
            else:
                obj = type(name, (), {})
            setattr(self, name, obj)
            return obj

    class Finder:
        def find_module(self, fullname, path=None):
            if fullname == "astrbot" or fullname.startswith("astrbot."):
                if fullname not in sys.modules:
                    return self
            return None

        def load_module(self, fullname):
            if fullname in sys.modules:
                return sys.modules[fullname]
            mod = StubModule(fullname)
            mod.__path__ = []
            sys.modules[fullname] = mod
            return mod

    sys.meta_path.insert(0, Finder())


_stub_astrbot()


class FakeDB:
    """kv 内存桩：SleepCycle / ticker 补写路径都只碰 kv_get/kv_set。"""

    def __init__(self):
        self.kv = {}
        self.diaries = []

    def kv_get(self, key, default=None):
        return self.kv.get(key, default)

    def kv_set(self, key, value):
        self.kv[key] = value

    def get_diary(self, day, start):
        return ""

    def save_diary(self, day, start, text):
        self.diaries.append((day, start, text))


# ---------------------------------------------------------------------------
# ① special_days → world/dates
# ---------------------------------------------------------------------------

def test_dates_hint_builtin_holiday():
    from world import dates
    hint = dates.hint("2026-12-25")
    assert "圣诞节" in hint
    assert "[今日特殊日程" in hint          # build_prompt_block 的块头


def test_dates_personal_mark_intact():
    from world import dates
    assert "领证" in dates.hint("2026-03-15")   # 个人纪念日不受 wiring 影响


def test_dates_hint_solemn_suppresses_meme():
    from world import dates
    import special_days as sd
    builtin = [
        {"id": "memorial_x", "name": "家中忌日", "tone": "solemn", "priority": 60,
         "rule": {"type": "annual", "mmdd": "04-04"}, "description": "庄重"},
        {"id": "meme_y", "name": "玩梗日", "tone": "meme", "priority": 60,
         "rule": {"type": "annual", "mmdd": "04-04"}, "description": "玩梗"},
    ]
    store = sd.SpecialDayStore(path="/tmp/amo_mining_wiring_no_such.json",
                               builtin=builtin)
    old = dict(dates._special_cache)
    dates._special_cache.update({"mod": sd, "store": store, "tried": True})
    try:
        hint = dates.hint("2026-04-04")
        assert "家中忌日" in hint
        assert "玩梗日" not in hint            # solemn 在场压 meme
        assert "保持庄重" in hint               # solemn 的 tone 提示
    finally:
        dates._special_cache.clear()
        dates._special_cache.update(old)


def test_dates_upcoming_includes_special_days():
    from world import dates
    names = {str(i.get("name")) for i in dates.upcoming(30, "2026-12-10")}
    assert "圣诞节" in names                    # 12-25 在 30 天窗口内
    assert "领证" not in names                  # 03-15 不在窗口


# ---------------------------------------------------------------------------
# ② sleep_ledger → sleep_cycle
# ---------------------------------------------------------------------------

def test_sleep_cycle_records_normal_night(tmp_path):
    from sleep_cycle import SleepCycle
    cyc = SleepCycle(FakeDB(), ledger_path=str(tmp_path / "ledger_a.json"))
    cyc.go_to_sleep(datetime(2026, 12, 5, 23, 30))
    cyc.wake_up(datetime(2026, 12, 6, 7, 30))
    ledger = cyc.ledger()
    assert ledger is not None
    nights = ledger.load()["nights"]
    assert len(nights) == 1
    assert float(nights[0]["stayup_min"]) == 0.0     # 8h 正常夜不记亏空
    assert cyc.grace_allowance() == 240.0            # 亏空 <3h → 240 分钟宽限
    assert cyc.drowsy_line() == ""                   # 档 0 无事实行


def test_sleep_ledger_stayup_tier_and_grace(tmp_path):
    from sleep_cycle import SleepCycle
    cyc = SleepCycle(FakeDB(), ledger_path=str(tmp_path / "ledger_b.json"))
    cyc.go_to_sleep(datetime(2026, 12, 5, 2, 0))     # 02:00 才睡、只睡 4h
    cyc.wake_up(datetime(2026, 12, 5, 6, 0))
    ledger = cyc.ledger()
    night = ledger.last_night()
    assert night is not None
    assert ledger.stayup_tier_of(float(night["stayup_min"])) == 2   # ≥60 → 很困
    line = cyc.drowsy_line()
    assert "很困" in line
    # 困类状态行节流：当日第 1~3 次放行，第 4 次为空
    assert cyc.drowsy_line() != ""
    assert cyc.drowsy_line() != ""
    assert cyc.drowsy_line() == ""
    # 亏空 210 分钟：3~6h 档 → 陪聊上限 90；≥3h → 爬坡加速（起始档 +1）
    assert cyc.grace_allowance() == 90.0
    grace = cyc.grace_open(1_000_000.0)
    assert grace["start_level"] >= 2
    assert cyc.grace_level(1_000_000.0 + 3600, grace) == 3   # 硬顶前 30 分钟=重档


def test_sleep_cycle_without_ledger_still_works(tmp_path):
    """账本路径指到坏文件也不炸状态机（fail-open）。"""
    from sleep_cycle import SleepCycle
    bad = tmp_path / "broken"
    bad.mkdir()
    bad.joinpath("sleep_ledger.json").write_text("{not json", encoding="utf-8")
    cyc = SleepCycle(FakeDB(), ledger_path=str(bad / "sleep_ledger.json"))
    cyc.go_to_sleep(datetime(2026, 12, 5, 23, 30))
    state = cyc.wake_up(datetime(2026, 12, 6, 7, 30))
    assert state["phase"] == "awake"
    assert cyc.grace_allowance() == 240.0    # 账本损坏 → 空账本、满宽限
    assert cyc.drowsy_line() == ""


# ---------------------------------------------------------------------------
# ③ emotion_extras → human_state（态度矩阵注入 / 负向偏差）
# ---------------------------------------------------------------------------

class _SpyMS:
    def __init__(self, data=None):
        self.data = data if data is not None else {}
        self.applied = []

    def tick(self):
        pass

    def apply(self, event, weight=1.0, now=None):
        self.applied.append((event, weight))
        return self


def test_attitude_lines_inject_willingness():
    from amo_core import human_state as HS

    class Stub(HS.HumanState):
        def __init__(self, ms):
            self._spy = ms

        def mental(self):
            return self._spy

    data = {"inner": {"pleasure": 0.8},
            "axes": {"energy": 0.7, "stress": 0.2},
            "relation": {"stage": "亲近", "attachment": 0.6}}
    stub = Stub(_SpyMS(data))
    lines = stub._attitude_lines(_SpyMS(data))
    assert lines
    assert "【此刻的状态】" in lines
    assert any("这次说话" in l for l in lines)      # 意愿四档的说话指导


def test_negative_bias_amplifies_threats():
    from amo_core import human_state as HS

    class Stub(HS.HumanState):
        def __init__(self, ms):
            self._spy = ms

        def mental(self):
            return self._spy

    stub = Stub(_SpyMS())
    stub.mental_apply("被凶", weight=1.0)
    event, weight = stub._spy.applied[-1]
    assert event == "被凶" and weight > 1.0          # NEG_PUSH 1.6 放大
    stub.mental_apply("被夸", weight=1.0)
    assert stub._spy.applied[-1][1] == 1.0          # 正向不放大


# ---------------------------------------------------------------------------
# ④ sentiment_tiers → human_state.affect_on_message（权重合成）
# ---------------------------------------------------------------------------

def test_affect_on_message_tier_weights():
    from amo_core import human_state as HS

    class Ev:
        unified_msg_origin = "aiocqhttp:FriendMessage:1"

        def is_private_chat(self):
            return True

    class Stub(HS.HumanState):
        def __init__(self):
            self._spy = _SpyMS()
            self.db = FakeDB()

        def mental(self):
            return self._spy

    stub = Stub()
    stub.affect_on_message(Ev(), "滚蛋")             # severe → 被凶 ×2.0（再叠 NEG_PUSH）
    event, weight = stub._spy.applied[-1]
    assert event == "被凶" and weight >= 2.0
    stub.affect_on_message(Ev(), "随便你")           # 冷淡 → 被冷落 轻扣
    event, weight = stub._spy.applied[-1]
    assert event == "被冷落" and weight <= 1.0
    stub.affect_on_message(Ev(), "你真好看")         # 夸奖 → 被夸 ×1.0 不放大
    event, weight = stub._spy.applied[-1]
    assert event == "被夸"


# ---------------------------------------------------------------------------
# ⑤ sim_discipline → ticker._maybe_chat_digest（补写截止纪律）
# ---------------------------------------------------------------------------

def test_backfill_cutoff_rule_in_digest_prompt():
    from amo_core import ticker as TK
    from amo_core import sim_discipline as SD

    class FakeLLM:
        def __init__(self):
            self.seen = []

        async def chat_raw(self, history, system, prompt, kind=""):
            self.seen.append((system, prompt))
            return json.dumps({"diary": "他跟我聊了几句，" + "嗯" * 30},
                              ensure_ascii=False)

    obj = object.__new__(TK.TickerMixin)
    obj.cfg_bool = lambda key, default=None: default
    obj.cfg_int = lambda key, default=None: default
    obj.llm = FakeLLM()
    obj.db = FakeDB()
    obj.state = type("S", (), {"current_activity": lambda self: {
        "activity": "待着", "place": "家", "outfit": "常服", "start": "20:00"}})()
    obj._digest_lines = lambda since: ["他刚才说了一句闲话。"]
    asyncio.run(obj._maybe_chat_digest())
    assert obj.llm.seen, "补写模型没被调用"
    system, _prompt = obj.llm.seen[-1]
    assert SD.BACKFILL_CUTOFF_RULE in system         # 截止纪律进了补写 prompt
    assert obj.db.diaries, "日记应已写回"