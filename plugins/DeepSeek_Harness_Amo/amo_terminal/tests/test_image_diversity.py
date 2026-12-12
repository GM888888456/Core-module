# -*- coding: utf-8 -*-
"""生图多样性单测：语境/姿势/表情/光线/构图要变，锁（脸/身材/无眼镜）不能动。

    cd /data/astrbot/plugins/DeepSeek_Harness_Amo_Terminal
    python3 -m unittest tests.test_image_diversity -v

约束来源 2026-12-06 用户口径：多样性维度＝姿势/场景/服装/表情/光线/构图；
一致性保持＝锁脸锁身材无眼镜＋当日着装一致；多样性不破坏一致性。
"""

from __future__ import annotations

import importlib.util
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
MEDIA = os.path.join(ROOT, "amo_core", "media_image")


def load(alias: str, fname: str):
    spec = importlib.util.spec_from_file_location(alias, os.path.join(MEDIA, fname))
    module = importlib.util.module_from_spec(spec)
    sys.modules[alias] = module
    spec.loader.exec_module(module)
    return module


C = load("div_consistency", "consistency.py")
PP = load("div_photo_prompt", "photo_prompt.py")
SF = load("div_self_face", "self_face.py")


class DiversityPoolsTest(unittest.TestCase):
    def test_pools_big_enough(self):
        self.assertGreaterEqual(len(C.EXPRESSION_POOL), 6)
        self.assertGreaterEqual(len(C.COMPOSITION_POOL), 5)
        self.assertGreaterEqual(len(C.SELFIE_BODY_POOL), 12)   # 10 老 + 4 语境
        self.assertGreaterEqual(len(C.HEAD_POSE_POOL), 5)
        self.assertGreaterEqual(len(C.CONTEXT_SCENES), 5)      # 约会/居家/季节/海边/正式

    def test_every_selfie_pose_keeps_phone_out_of_frame(self):
        # 池里每一条都必须自带「手机在画面外/不入镜」，加条目不许漏
        for entry in C.SELFIE_BODY_POOL:
            self.assertTrue("画面外" in entry or "不入镜" in entry, entry)

    def test_seed_deterministic_and_varies(self):
        for fn in (C.expression_clause, C.composition_clause, C.head_pose):
            self.assertEqual(fn("s1"), fn("s1"), "同种子应同一条")
            seen = {fn("k%d" % i) for i in range(14)}
            self.assertGreater(len(seen), 3, "不同种子应换条目")

    def test_pose_clause_carries_expression_and_composition(self):
        for selfie in (True, False):
            text = C.pose_clause(selfie, seed="z1")
            self.assertIn("表情：", text)
            self.assertIn("构图：", text)
            # 一致性锚原样在块里：参考图只定长相/身材，姿势重摆
            self.assertIn(C.REF_ONLY_CLAUSE, text)

    def test_context_poses_have_no_props_in_frame(self):
        for seed in ("p1", "p2", "p3"):
            text = C.pose_clause(True, seed=seed)
            for prop in ("花束", "咖啡", "饮料", "奶茶", "雨伞", "书", "玩偶", "气球"):
                self.assertNotIn(prop, text)


class ContextSceneTest(unittest.TestCase):
    def test_context_hits_when_place_and_zone_miss(self):
        self.assertIn("约会", C.match_scene("", "", extra="今晚和他约会"))
        seaside = C.match_scene("", "", extra="周末去海边")
        self.assertTrue("海边" in seaside or "泳池" in seaside, seaside)
        self.assertIn("居家", C.match_scene("", "", extra="放假窝在家休息"))
        formal = C.match_scene("", "", extra="参加正式宴会")
        self.assertTrue("宴会" in formal or "正式" in formal, formal)

    def test_place_and_zone_still_win_over_context(self):
        # 地名命中：办公室永远是办公室，不被「约会」带走
        self.assertIn("写字楼", C.match_scene("办公室", extra="约会"))
        # zone 命中：日程说在酒店就是酒店客房（多样性不抢一致性的老 bug）
        self.assertIn("酒店客房", C.match_scene("", "hotel", extra="约会"))

    def test_context_scene_seed_stable(self):
        first = C.match_scene("", "", extra="樱花季节出门")
        self.assertEqual(first, C.match_scene("", "", extra="樱花季节出门"))
        self.assertTrue(first)

    def test_context_lighting_adds_accent_only(self):
        self.assertIn("约会", C.context_lighting("和他约会"))
        self.assertIn("强光", C.context_lighting("去海边"))
        self.assertEqual(C.context_lighting(""), "")
        self.assertEqual(C.context_lighting("上班"), "")


class LocksUntouchedTest(unittest.TestCase):
    """多样性是加维度，不是拆锁：脸/身材/无眼镜的锁句一字不动。"""

    def test_face_and_body_lock_intact(self):
        for word in ("155cm", "六头身", "不戴眼镜", "禁止换脸"):
            self.assertIn(word, C.FACE_LOCK)
            self.assertIn(word, PP.IDENTITY_LOCK)

    def test_locked_appearance_intact(self):
        for word in ("155cm", "六头身", "不戴眼镜"):
            self.assertIn(word, SF.LOCKED_APPEARANCE)
        # 可变项基线仍在（多样性靠它兜底，不靠锁句）
        for word in ("黑长直", "水手服"):
            self.assertIn(word, SF.SIGNATURE_LOOK)

    def test_outfit_source_priority_unchanged(self):
        class St(object):
            today_outfit = "JK·樱粉"
        self.assertEqual(C.outfit_from_state(St()), "JK·樱粉")

    def test_assembled_prompt_still_carries_locks(self):
        text = PP.assemble_photo_prompt(
            scene="街角咖啡馆室内", outfit="当日 life 着装", hairstyle="黑长直空气刘海",
            photo_mode="selfie",
            identity=PP.IDENTITY_LOCK + "。" + C.FACE_LOCK,
            pose=C.pose_clause(True, seed="d1"), extra="自拍")
        for word in ("155cm", "六头身", "不戴眼镜", "表情：", "构图："):
            self.assertIn(word, text)


if __name__ == "__main__":
    unittest.main(verbosity=2)