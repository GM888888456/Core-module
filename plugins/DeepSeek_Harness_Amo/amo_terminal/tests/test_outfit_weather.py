# -*- coding: utf-8 -*-
"""天气 → 穿搭（2026-12-06 用户口径：拍照衣服得根据天气）。

- 她所在城市的当天天气 → 冷/热/常温分带；
- 冷天从「外套款」套里挑（汉服/JK 每个风格都有外套款）；
- 热天只挑清爽款（绝不带外套）；
- 服装库条目带 weather 维度（""/cold/hot/mild），能写进衣柜并读回。
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from outfit_engine import OutfitEngine  # noqa: E402
from wardrobe import (  # noqa: E402
    Wardrobe, hanfu_jk_items, is_outerwear, pair_ok, clean_weather,
)


# ---------- 测试替身 ----------

class _StubDB:
    def __init__(self):
        self.kv = {}

    def kv_get(self, key, default=None):
        return self.kv.get(key, default)

    def kv_set(self, key, value):
        self.kv[key] = value


class _StubState:
    def __init__(self, weather=None):
        self.weather = weather if weather is not None else {}
        self.schedule = {}

    def current_activity(self):
        return {}


class _FakeStore:
    """内存版衣柜：outfit_engine 只用到 items() / pool()。"""

    def __init__(self, rows):
        self._rows = [dict(row) for row in rows]

    def items(self, only_enabled=False):
        rows = [dict(row) for row in self._rows]
        if only_enabled:
            rows = [row for row in rows if row.get("enabled", True)]
        return rows

    def pool(self, gender, scene, weather=""):
        out = []
        for row in self.items(only_enabled=True):
            if row.get("gender") in ("女", "男") and gender in ("女", "男") \
                    and row["gender"] != gender:
                continue
            if scene and scene not in (row.get("scenes") or []):
                continue
            if weather == "hot" and (clean_weather(row.get("weather")) == "cold"
                                     or is_outerwear(row)):
                continue
            out.append(row["name"])
        return out


class _StubPlugin:
    def __init__(self, rows, weather=None):
        self.db = _StubDB()
        self.state = _StubState(weather)
        self.wardrobe = _FakeStore(rows)
        self._data_bot_id = lambda: "test-bot"
        self._data_call = None

        class _Logger:
            def debug(self, *args, **kwargs):
                pass

            def error(self, *args, **kwargs):
                pass

        self.logger = _Logger()


def _engine(weather=None, rows=None):
    return OutfitEngine(_StubPlugin(rows if rows is not None else hanfu_jk_items(),
                                    weather))


def _has_outerwear(outfit_text):
    """这套穿搭里有没有外套件（按槽位标记的套名/件名认）。"""
    rows = {row["name"]: row for row in hanfu_jk_items()}
    for piece in str(outfit_text or "").split("，"):
        row = rows.get(piece.strip())
        if row is not None and is_outerwear(row):
            return True
    return False


# ---------- 天气分带 ----------

def test_weather_band_by_temp():
    engine = _engine({"temp": 5})
    assert engine.weather_band() == "cold"
    engine = _engine({"temp": 14.5})
    assert engine.weather_band() == "cold"
    engine = _engine({"temp": 20})
    assert engine.weather_band() == "mild"
    engine = _engine({"temp": 26.9})
    assert engine.weather_band() == "mild"
    engine = _engine({"temp": 27})
    assert engine.weather_band() == "hot"
    engine = _engine({"temp": 33})
    assert engine.weather_band() == "hot"


def test_weather_band_snow_and_missing():
    assert _engine({"temp": 20, "tag": "snow"}).weather_band() == "cold"
    assert _engine({}).weather_band() == "mild"
    assert _engine({"temp": "abc"}).weather_band() == "mild"
    # 天气完全读不到（state 抛错）也必须是 mild，不能崩
    class _Broken:
        @property
        def weather(self):
            raise RuntimeError("no weather")

    plugin = _StubPlugin(hanfu_jk_items())
    plugin.state = _Broken()
    assert OutfitEngine(plugin).weather_band() == "mild"


# ---------- 冷天穿外套款 ----------

def test_cold_day_picks_outerwear_set():
    engine = _engine({"temp": 5})
    outfit = engine._compose("out", "2026-12-06", "女", "cold")
    assert outfit, "冷天也要有衣服"
    assert _has_outerwear(outfit), "冷天那套必须带外套：%s" % outfit


def test_hot_day_never_outerwear():
    engine = _engine({"temp": 33})
    for day in ("2026-12-06", "2026-12-07", "2026-06-01", "2026-08-15"):
        outfit = engine._compose("out", day, "女", "hot")
        assert outfit
        assert not _has_outerwear(outfit), "热天不能穿外套：%s" % outfit


def test_no_band_still_composes():
    # 不带天气（旧调用方式）行为不变：照常出一套，不崩
    engine = _engine({"temp": 20})
    outfit = engine._compose("out", "2026-12-06", "女")
    assert outfit


def test_compose_deterministic_same_day():
    engine = _engine({"temp": 5})
    first = engine._compose("out", "2026-12-06", "女", "cold")
    second = engine._compose("out", "2026-12-06", "女", "cold")
    assert first == second, "同一天冷天穿搭必须固定"


def test_cold_hot_give_different_pools():
    # 冷天和热天从不同的套里挑（冷=外套款，热=清爽款）
    cold = _engine({"temp": 5})._compose("out", "2026-12-06", "女", "cold")
    hot = _engine({"temp": 33})._compose("out", "2026-12-06", "女", "hot")
    assert _has_outerwear(cold)
    assert not _has_outerwear(hot)


# ---------- 各风格都有外套款 ----------

def test_every_style_has_outerwear_version():
    rows = hanfu_jk_items()
    sets = {}
    for row in rows:
        head = row["name"].split("｜", 1)[0]
        sets.setdefault(head, []).append(row)
    hanfu_bases = [name for name in sets if name.startswith("汉服·")
                   and not name.endswith(("·披风", "·褙子"))]
    jk_bases = [name for name in sets if name.startswith("百褶·")
                and not name.endswith(("·外套", "·开衫"))]
    assert len(hanfu_bases) == 10 and len(jk_bases) == 10
    for base in hanfu_bases:
        winter = [name for name in sets
                  if name.startswith(base + "·") and name != base]
        assert winter, "汉服 %s 没有外套款" % base
        for name in winter:
            assert any(is_outerwear(row) for row in sets[name]), \
                "%s 外套款里没有外套件" % name
    for base in jk_bases:
        winter = [name for name in sets
                  if name.startswith(base + "·") and name != base]
        assert winter, "JK %s 没有外套款" % base
        for name in winter:
            assert any(is_outerwear(row) for row in sets[name]), \
                "%s 外套款里没有外套件" % name


def test_outerwear_items_carry_cold_tag():
    rows = hanfu_jk_items()
    outer = [row for row in rows if row.get("slot") == "outerwear"]
    assert len(outer) == 20, "汉服/JK 各 10 件外套，共 20 件"
    for row in outer:
        assert row.get("weather") == "cold", row["name"]
        assert is_outerwear(row)


# ---------- 搭配规则 ----------

def test_pair_ok_outerwear_matches_any_style():
    # 任何风格都能配外套：JK 衬衣+格裙+外套、连衣裙+外套都成立
    assert pair_ok({"jk_shirt", "jk_skirt", "outerwear"})
    assert pair_ok({"dress", "outerwear"})
    assert pair_ok({"top", "bottom", "outerwear"})
    assert pair_ok({"jk_shirt", "outerwear"})
    # 原来的独占规则不变
    assert not pair_ok({"jk_shirt", "top"})
    assert not pair_ok({"dress", "top"})


# ---------- 服装库 weather 维度 ----------

def test_normalize_keeps_weather():
    item = Wardrobe._normalize({
        "name": "测试外套", "slot": "outerwear", "weather": "COLD",
    })
    assert item["weather"] == "cold"
    assert Wardrobe._normalize({"name": "普通上衣"})["weather"] == ""
    assert Wardrobe._normalize({"name": "怪标签", "weather": "typhoon"})["weather"] == ""


def test_wardrobe_add_and_pool_respect_weather():
    plugin = _StubPlugin([])
    store = Wardrobe(plugin)

    async def run():
        await store.add("白色制服外套·淡灰线", scenes=["casual", "out"],
                        slot="outerwear", weather="cold", note="测试")
        await store.add("薄荷绿抹胸", scenes=["casual", "out"], slot="top")

    asyncio.run(run())
    names = store.items()
    assert any(row.get("weather") == "cold" for row in names)
    # 热天池子里没有外套件
    hot_pool = store.pool("女", "out", "hot")
    assert "白色制服外套·淡灰线" not in hot_pool
    assert "薄荷绿抹胸" in hot_pool
    # 冷天池子里有
    cold_pool = store.pool("女", "out", "cold")
    assert "白色制服外套·淡灰线" in cold_pool


def test_assign_writes_weather_outfit_into_schedule():
    # 完整链路：assign 按当天天气给日程写 outfit（冷→外套款，热→清爽款）
    day = "2026-12-06"
    items = [{"activity": "逛街", "place": "商场", "start": "10:00",
              "category": "play"}]

    cold_plugin = _StubPlugin(hanfu_jk_items(), {"temp": 5})
    OutfitEngine(cold_plugin).assign([dict(item) for item in items], day, "她")
    cold_outfit = items and cold_plugin.db.kv_get(
        "look_lock:" + day, {}).get("outfit", "")
    assert cold_outfit and _has_outerwear(cold_outfit), \
        "冷天写进日程的必须是外套款：%s" % cold_outfit

    hot_plugin = _StubPlugin(hanfu_jk_items(), {"temp": 33})
    OutfitEngine(hot_plugin).assign([dict(item) for item in items], day, "她")
    hot_outfit = hot_plugin.db.kv_get("look_lock:" + day, {}).get("outfit", "")
    assert hot_outfit and not _has_outerwear(hot_outfit), \
        "热天写进日程的不能带外套：%s" % hot_outfit