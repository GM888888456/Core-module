# -*- coding: utf-8 -*-
"""拍照物理/生活常态＋服装一致性单测（2026-12-06 用户反馈）。

    cd /data/astrbot/plugins/DeepSeek_Harness_Amo_Terminal
    python3 -m unittest tests.test_photo_physics_clothing -v

两条用户口径：
① 车里站起来拍不符合物理规律 → 姿势块带 PHYSICS_CLAUSE（车里坐着拍/不悬空），
   POSE_NEGATIVE 禁车里站拍/悬空；
② 设定汉服＋JK，照片不许冒连衣裙 → 服装块禁连衣裙、negative 禁裙款、
   DEFAULT_OUTFITS/FALLBACK 无连衣裙、wardrobe 池里连衣裙降权出自动搭配。
"""

from __future__ import annotations

import importlib.util
import os
import sys
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
MEDIA = os.path.join(ROOT, "amo_core", "media_image")


def _stub_astrbot():
    class _Any:
        def __init__(self, n="*"):
            self.n = n

        def __call__(self, *a, **k):
            return _Any()

        def __getattr__(self, n):
            if n.startswith("__"):
                raise AttributeError(n)
            return _Any(n)

    def mod(name):
        m = types.ModuleType(name)
        m.__getattr__ = lambda n: _Any(n)
        return m

    for nm in ("astrbot", "astrbot.api", "astrbot.api.star",
               "astrbot.api.message_components", "astrbot.api.web",
               "astrbot.core", "astrbot.core.utils"):
        sys.modules.setdefault(nm, mod(nm))
    path_mod = mod("astrbot.core.utils.astrbot_path")
    path_mod.get_astrbot_data_path = lambda: "/data/astrbot"
    sys.modules["astrbot.core.utils.astrbot_path"] = path_mod


_stub_astrbot()
sys.path.insert(0, MEDIA)   # engine 扁平加载时要能找到同目录的 config_watch
sys.path.insert(0, ROOT)    # outfit_engine 扁平加载时要能找到同目录的 wardrobe


def load(alias: str, path: str):
    spec = importlib.util.spec_from_file_location(alias, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[alias] = module
    spec.loader.exec_module(module)
    return module


C = load("ppc_consistency", os.path.join(MEDIA, "consistency.py"))
PP = load("ppc_photo_prompt", os.path.join(MEDIA, "photo_prompt.py"))
ENG = load("ppc_engine", os.path.join(MEDIA, "engine.py"))
OE = load("ppc_outfit_engine", os.path.join(ROOT, "outfit_engine.py"))


class PhysicsClauseTest(unittest.TestCase):
    def test_pose_clause_carries_physics_constraint(self):
        for selfie in (True, False):
            text = C.pose_clause(selfie, seed="p1")
            self.assertIn(C.PHYSICS_CLAUSE, text)
            self.assertIn("车里就坐着拍", text)
            self.assertIn("不悬空", text)

    def test_physics_clause_mentions_compliance(self):
        self.assertIn("合理合规", C.PHYSICS_CLAUSE)

    def test_pose_negative_bans_impossible_poses(self):
        for word in ("standing in car", "floating", "车里站拍", "悬空"):
            self.assertIn(word, C.POSE_NEGATIVE)


class ClothingConsistencyTest(unittest.TestCase):
    def test_outfit_block_bans_dress(self):
        text = PP.assemble_photo_prompt(scene="街上", outfit="JK·樱粉格裙",
                                        hairstyle="黑长直空气刘海")
        self.assertIn("不要连衣裙", text)
        self.assertIn("不要改颜色", text)          # 锁套原样保留
        text = PP.build_photo_prompt("街上", "JK·樱粉格裙", "黑长直空气刘海")
        self.assertIn("不要连衣裙", text)

    def test_default_outfit_is_hanfu_or_jk(self):
        self.assertNotEqual(PP.DEFAULT_OUTFIT, "日常便装")
        self.assertTrue("JK" in PP.DEFAULT_OUTFIT or "汉服" in PP.DEFAULT_OUTFIT)

    def test_default_outfits_pool_no_dress(self):
        for entry in ENG.DEFAULT_OUTFITS:
            self.assertNotIn("连衣裙", entry, entry)
        self.assertTrue(any("汉服" in e or "JK" in e for e in ENG.DEFAULT_OUTFITS))

    def test_negative_bans_dress_styles(self):
        for word in ("dress", "连衣裙", "礼服"):
            self.assertIn(word, C.CONSISTENCY_NEGATIVE)

    def test_fallback_sets_no_dress(self):
        for scene, value in OE.FALLBACK_SETS.items():
            if scene in ("commute", "casual", "out"):
                self.assertTrue("JK" in value or "汉服" in value, value)
            self.assertNotIn("连衣裙", value)


class WardrobeDressDemoteTest(unittest.TestCase):
    class _FakeStore:
        def __init__(self, names):
            self._names = names

        def pool(self, gender, scene, weather=""):
            return list(self._names)

    class _FakePlugin:
        def __init__(self, names):
            self.wardrobe = WardrobeDressDemoteTest._FakeStore(names)

    def _pool(self, names):
        engine = OE.OutfitEngine(self._FakePlugin(names))
        return engine._pool("女", "out", "")

    def test_dress_demoted_from_auto_pool(self):
        names = ["JK·樱粉｜白衬衫", "日常·樱粉方领｜泡泡袖连衣裙", "汉服·长安月｜齐胸襦裙"]
        pool = self._pool(names)
        self.assertNotIn("日常·樱粉方领｜泡泡袖连衣裙", pool)
        self.assertIn("JK·樱粉｜白衬衫", pool)

    def test_all_dress_pool_falls_back_to_original(self):
        names = ["日常·A｜连衣裙", "日常·B｜蕾丝连衣裙"]
        self.assertEqual(set(self._pool(names)), set(names),
                         "全被滤空要回落原池，别写不出衣服")

    def test_hanfu_jk_pool_untouched(self):
        names = ["汉服·听雨｜褙子", "JK·藏青｜格裙"]
        self.assertEqual(set(self._pool(names)), set(names))


class NoT2iFallbackTest(unittest.TestCase):
    """2026-12-06 用户口径：文生图分支删除，只走图生图（锁脸靠母图）。"""

    def _engine(self):
        ctx = types.SimpleNamespace(get_registered_star=lambda name: None)
        return ENG.AmoImageEngine(ctx, {})

    def test_generate_without_reference_refuses(self):
        import asyncio
        eng = self._engine()
        eng._reference_image = lambda: b""
        with self.assertRaises(RuntimeError) as ctx:
            asyncio.run(eng._generate("自拍"))
        self.assertIn("没有母参考图", str(ctx.exception))
        self.assertNotIn("文生图没通过", str(ctx.exception))

    def test_generate_with_reference_goes_edit_path(self):
        import asyncio
        eng = self._engine()
        calls = []

        async def fake_edit(prompt, raw):
            calls.append((prompt, raw))
            return b"png-out"

        eng._reference_image = lambda: b"png-ref"
        eng._generate_edit = fake_edit
        eng._size_expects_landscape = lambda: False
        data = asyncio.run(eng._generate("自拍"))
        self.assertEqual(data, b"png-out")
        self.assertEqual(len(calls), 1, "有母图必须走 /images/edits 图生图")


class StaleDressLockTest(unittest.TestCase):
    """降权前写下的连衣裙旧锁必须作废重配（用户设定汉服＋JK）。"""

    def test_assign_drops_dress_lock(self):
        import asyncio  # noqa: F401  (test_outfit_weather 模块级 import 需要)
        tow = load("ppc_tow", os.path.join(HERE, "test_outfit_weather.py"))
        day = "2026-12-06"
        rows = [
            {"name": "汉服·听雨｜素色褙子", "slot": "outerwear", "gender": "女",
             "scenes": ["out", "casual"], "weather": "", "enabled": True},
            {"name": "日常·桃夭粉｜桃粉收腰连衣裙", "slot": "dress", "gender": "女",
             "scenes": ["out", "casual"], "weather": "", "enabled": True},
        ]
        plugin = tow._StubPlugin(rows, {"temp": 20})
        engine = OE.OutfitEngine(plugin)
        key = engine._look_lock_key(day)
        plugin.db.kv_set(key, {"outfit": "日常·桃夭粉｜桃粉收腰连衣裙，粉色小皮鞋",
                               "scene": "out", "ts": 0.0})
        items = [{"activity": "逛街", "place": "商场", "start": "10:00",
                  "category": "play"}]
        engine.assign([dict(item) for item in items], day, "她")
        lock = plugin.db.kv_get(key, {}) or {}
        self.assertNotIn("连衣裙", str(lock.get("outfit") or ""),
                         "旧连衣裙锁作废后重配仍带裙款")
        self.assertTrue(lock.get("outfit"), "重配要真写出一套衣服")


if __name__ == "__main__":
    unittest.main(verbosity=2)