# -*- coding: utf-8 -*-
"""视觉身份一致性验证的单元测试（不依赖 AstrBot、不依赖人脸识别模型、不出网）。

    cd /data/astrbot/plugins/DeepSeek_Harness_Amo_Terminal
    python3 -m unittest tests.test_visual_identity -v

验四件事（与 tools/amo_visual_check.py 同一套信号）：

1. 文本锁层：IDENTITY_LOCK / FACE_LOCK / LOCKED_APPEARANCE / CONSISTENCY_NEGATIVE
   带着 2026-12-06 定稿特征（155cm 六头身、黑长直＋空气刘海、不戴眼镜、禁换脸）；
2. 状态层：母图解析到 character_reference.png、旧 ref_body.png 已隔离且有备份、
   face_lock.json 已是新角色态、engine 的 /images/edits 图生图通路在线；
3. 像素层：PIL 启发式——三视图版式检测、母图自检、合成单人照不误报；
4. 同源层：生图提示词拼装结果必须带齐锁定特征（assemble_photo_prompt 出口审计）。

**文本测试不等于图片质量通过**；真机验收见 amo_visual_check.py --steps。
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
MEDIA = os.path.join(ROOT, "amo_core", "media_image")
TOOLS = os.path.join(ROOT, "tools")


def load(alias: str, path: str):
    spec = importlib.util.spec_from_file_location(alias, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[alias] = module
    spec.loader.exec_module(module)
    return module


SF = load("vi_self_face", os.path.join(MEDIA, "self_face.py"))
CONS = load("vi_consistency", os.path.join(MEDIA, "consistency.py"))
PP = load("vi_photo_prompt", os.path.join(MEDIA, "photo_prompt.py"))
TOOL = load("vi_tool", os.path.join(TOOLS, "amo_visual_check.py"))

#: 环境感知：宿主 /data/astrbot 或 bot 容器 /AstrBot/data，测试两边都能跑
DATA_ROOT = TOOL.DEFAULT_DATA_ROOT
MEDIA_DIR = os.path.join(DATA_ROOT, "media_image")


class FakePlugin(object):
    """最小插件替身：配置外观留空，数据目录指向真实 Terminal 媒体目录。"""

    plugin_dir = os.path.join(ROOT, "DeepSeek_Harness_Amo_Terminal")

    def _plugin_data_dir(self):
        return MEDIA_DIR

    def _cfg(self, key, default=None):
        return {"core_appearance": "", "character_appearance": ""}.get(key, default)


PLUGIN = FakePlugin()


class TextLockTest(unittest.TestCase):
    def test_locked_markers_in_constants(self):
        for module_name, const_name, markers in TOOL.TEXT_MARKERS:
            value = str(getattr({"self_face": SF, "photo_prompt": PP,
                                 "consistency": CONS}[module_name], const_name))
            for word in markers:
                self.assertIn(word, value, "%s.%s 缺 %s" % (module_name, const_name, word))

    def test_locked_appearance_holds_locked_items_only(self):
        text = SF.LOCKED_APPEARANCE
        for word in ("155cm", "六头身", "圆脸", "不戴眼镜"):
            self.assertIn(word, text)
        # lockv2：发型/衣物是可变项，锁定文本里不该残留
        for word in TOOL.VARIABLE_LEAK_WORDS:
            self.assertNotIn(word, text)
        # 2026-12-06 眼镜回退：眼镜变形/歪斜锁定组随眼镜方案退役
        for word in ("眼镜变形", "镜框歪斜"):
            self.assertNotIn(word, CONS.CONSISTENCY_NEGATIVE)

    def test_signature_look_is_variable_baseline(self):
        for word in TOOL.VARIABLE_MARKERS[2]:
            self.assertIn(word, SF.SIGNATURE_LOOK)

    def test_identity_and_face_lock_drop_hairstyle_lock(self):
        for value in (PP.IDENTITY_LOCK, CONS.FACE_LOCK):
            for word in TOOL.VARIABLE_LEAK_WORDS:
                self.assertNotIn(word, value)
            for word in ("155cm", "六头身", "禁止换脸", "不戴眼镜"):
                self.assertIn(word, value)

    def test_negative_is_plain_string_with_drift_guards(self):
        self.assertIsInstance(CONS.CONSISTENCY_NEGATIVE, str)
        for word in TOOL.NEGATIVE_MARKERS:
            self.assertIn(word, CONS.CONSISTENCY_NEGATIVE)

    def test_sleep_lock_has_no_old_glasses_removal(self):
        self.assertNotIn("眼镜摘掉", PP.SLEEP_IDENTITY_LOCK)
        self.assertIn("身材", PP.SLEEP_IDENTITY_LOCK)

    def test_ref_only_clause_marks_hairstyle_outfit_as_text_driven(self):
        clause = CONS.REF_ONLY_CLAUSE
        for word in ("长相", "身高比例", "发型和衣服以文字里写的为准", "重新摆"):
            self.assertIn(word, clause)

    def test_negative_drops_hairstyle_outfit_locks(self):
        negative = CONS.CONSISTENCY_NEGATIVE
        for word in TOOL.NEGATIVE_LEAK_WORDS:
            self.assertNotIn(word, negative)
        for word in ("different background", "different face", "glasses",
                     "身材走样", "elongated legs"):
            self.assertIn(word, negative)
        # 眼镜变形/歪斜锁定组已随眼镜方案退役
        self.assertNotIn("deformed glasses", negative)

    def test_outfit_from_state_shapes_and_fail_open(self):
        self.assertEqual(CONS.outfit_from_state({"outfit": "白衬衫＋灰裙"}), "白衬衫＋灰裙")
        self.assertEqual(CONS.outfit_from_state({"today_outfit": {"name": "雾蓝格"}}), "雾蓝格")

        class Attr(object):
            today_outfit = "JK·樱粉"

        class Method(object):
            def current_outfit(self):
                return "米色针织开衫"

        class Snapshot(object):
            def snapshot(self):
                return {"look": "藏青格裙套装"}

        class Empty(object):
            pass

        self.assertEqual(CONS.outfit_from_state(Attr()), "JK·樱粉")
        self.assertEqual(CONS.outfit_from_state(Method()), "米色针织开衫")
        self.assertEqual(CONS.outfit_from_state(Snapshot()), "藏青格裙套装")

        class LifeSim(object):
            """Agent 10 统一读取接口：get_today_outfit() 返回衣物＋发型 dict。"""

            def get_today_outfit(self, day=None):
                return {"outfit": "白水手服＋粉格裙", "hairstyle": "黑长直空气刘海",
                        "umbrella": "无"}

        outfit, hair = CONS.look_from_state(LifeSim())
        self.assertEqual(outfit, "白水手服＋粉格裙")
        self.assertEqual(hair, "黑长直空气刘海")

        class NotReady(object):
            def get_today_outfit(self, day=None):
                return {}

        self.assertEqual(CONS.outfit_from_state(NotReady()), "")
        # fail-open：没就位一律空串，不抛异常
        self.assertEqual(CONS.outfit_from_state(Empty()), "")
        self.assertEqual(CONS.outfit_from_state(None), "")
        self.assertEqual(CONS.outfit_from_state({}), "")


class StateLayerTest(unittest.TestCase):
    def test_reference_resolves_to_character_reference(self):
        path = SF.reference_path(PLUGIN)
        self.assertTrue(path.endswith(("character_reference_glasses.png",
                                       "character_reference.png")), path)
        self.assertTrue(os.path.isfile(path))
        raw = SF.reference_image(PLUGIN)
        self.assertGreater(len(raw), 100 * 1024)
        self.assertIsNotNone(SF.hash_image(raw))

    def test_glasses_anchor_retired(self):
        # 2026-12-06 眼镜回退：带眼镜锚必须改名隔离，母图回到无眼镜定稿
        self.assertFalse(os.path.isfile(os.path.join(DATA_ROOT,
                         "character_reference_glasses.png")),
                         "带眼镜锚没退役（仍是活跃文件）")
        self.assertEqual(os.path.basename(SF.reference_path(PLUGIN)),
                         "character_reference.png",
                         "母图优先级应回到无眼镜定稿")
        retired = [name for name in os.listdir(DATA_ROOT)
                   if name.startswith("character_reference_glasses.png")
                   and ".retired." in name]
        self.assertTrue(retired, "带眼镜锚没有退役备份")

    def test_old_ref_retired_and_backed_up(self):
        self.assertFalse(os.path.isfile(os.path.join(MEDIA_DIR, "ref_body.png")),
                         "旧母图还在兜底链里")
        backups = [name for name in os.listdir(MEDIA_DIR)
                   if name.startswith("ref_body.png") and ".bak.agent9." in name]
        self.assertTrue(backups, "旧母图没有 .bak.agent9 备份")
        with open(os.path.join(MEDIA_DIR, backups[0]), "rb") as handle:
            old_digest = hashlib.sha256(handle.read()).hexdigest()
        with open(SF.reference_path(PLUGIN), "rb") as handle:
            new_digest = hashlib.sha256(handle.read()).hexdigest()
        self.assertNotEqual(old_digest, new_digest, "新旧母图是同一张图？换人没生效")

    def test_face_lock_state_is_new_character(self):
        with open(os.path.join(MEDIA_DIR, "face_lock.json"), "r", encoding="utf-8") as handle:
            lock = json.load(handle)
        # 2026-12-06 眼镜回退：无眼镜定稿
        self.assertIs(lock.get("glasses"), False)
        self.assertIn("黑长直", str(lock.get("hairstyle") or ""))
        self.assertEqual(str(lock.get("appearance") or ""), SF.LOCKED_APPEARANCE)

    def test_appearance_prefers_locked_when_ref_present(self):
        self.assertEqual(SF.appearance(PLUGIN), SF.LOCKED_APPEARANCE)
        self.assertIn("155cm", SF.identity_clause(PLUGIN))

    def test_engine_edit_path_still_wired(self):
        with open(os.path.join(MEDIA, "engine.py"), "r", encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn("/images/edits", source)
        self.assertIn('filename="ref.png"', source)

    def test_tool_state_audit_on_live_data(self):
        report = TOOL.Report()
        TOOL.audit_text(report)
        TOOL.audit_state(DATA_ROOT, report)
        self.assertEqual([], [(lv, lb, dt) for lv, lb, dt in report.fails()],
                         "状态层有 FAIL")


class PixelLayerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from PIL import Image, ImageDraw  # noqa: F401
        except Exception:  # pragma: no cover
            raise unittest.SkipTest("没装 PIL")
        cls.Image = Image
        cls.ImageDraw = ImageDraw

    def _sheet_bytes(self):
        img = self.Image.new("RGB", (240, 360), (250, 250, 250))
        draw = self.ImageDraw.Draw(img)
        for x0 in (10, 90, 170):
            draw.ellipse((x0, 20, x0 + 60, 140), fill=(25, 22, 24))      # 黑发
            draw.rectangle((x0 + 10, 140, x0 + 50, 240), fill=(250, 250, 250))  # 白上衣
            draw.rectangle((x0 + 5, 240, x0 + 55, 320), fill=(235, 170, 185))   # 粉格裙
        import io
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()

    def _single_person_bytes(self):
        img = self.Image.new("RGB", (240, 360), (248, 246, 242))
        draw = self.ImageDraw.Draw(img)
        draw.ellipse((80, 10, 160, 130), fill=(25, 22, 24))               # 黑长直
        draw.ellipse((95, 55, 145, 115), fill=(245, 225, 215))            # 脸
        draw.rectangle((70, 125, 170, 225), fill=(252, 252, 252))         # 白水手服
        draw.rectangle((105, 140, 135, 170), fill=(235, 170, 185))        # 粉领结
        draw.rectangle((70, 225, 170, 300), fill=(235, 170, 185))         # 粉格裙
        for x in range(70, 170, 20):
            draw.rectangle((x, 225, x + 8, 300), fill=(252, 252, 252))
        draw.rectangle((95, 300, 115, 340), fill=(245, 225, 215))         # 腿
        draw.rectangle((125, 300, 145, 340), fill=(245, 225, 215))
        import io
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()

    def test_sheet_audit_passes_on_reference(self):
        with open(SF.reference_path(PLUGIN), "rb") as handle:
            raw = handle.read()
        report = TOOL.Report()
        TOOL.sheet_audit(raw, report)
        self.assertEqual([], [(lv, lb, dt) for lv, lb, dt in report.fails()])

    def test_sheet_audit_passes_on_synthetic_sheet(self):
        report = TOOL.Report()
        TOOL.sheet_audit(self._sheet_bytes(), report)
        self.assertEqual([], [(lv, lb, dt) for lv, lb, dt in report.fails()])

    def test_photo_audit_passes_on_synthetic_single_person(self):
        report = TOOL.Report()
        TOOL.photo_audit(self._single_person_bytes(), report)
        self.assertEqual([], [(lv, lb, dt) for lv, lb, dt in report.fails()],
                         "合成单人照被误判")

    def test_photo_audit_flags_sheet_layout(self):
        report = TOOL.Report()
        TOOL.photo_audit(self._sheet_bytes(), report)
        self.assertTrue(report.fails(), "三视图版式的生活照没被拦下")
        self.assertTrue(any("三视图" in lb for _, lb, _ in report.fails()))

    def test_photo_audit_sees_glasses_when_present(self):
        img = self.Image.new("RGB", (240, 360), (248, 246, 242))
        draw = self.ImageDraw.Draw(img)
        draw.ellipse((80, 10, 160, 130), fill=(25, 22, 24))            # 黑长直
        draw.ellipse((95, 55, 145, 115), fill=(245, 225, 215))         # 脸
        for y in (70, 74, 78, 82):                                     # 细边圆框镜框
            draw.rectangle((96, y, 116, y + 2), fill=(40, 30, 30))
            draw.rectangle((124, y, 144, y + 2), fill=(40, 30, 30))
        import io
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        report = TOOL.Report()
        TOOL.photo_audit(buf.getvalue(), report)
        self.assertEqual([], [(lv, lb, dt) for lv, lb, dt in report.fails()])
        # 2026-12-06 眼镜回退：无眼镜定稿下，画出来眼镜＝WARN 人眼复核
        self.assertTrue(any(lb == "眼 band 疑似被画出眼镜" for lv, lb, _ in report
                            if lv == TOOL.WARN), "画了眼镜的合成图没被标记")

    def test_photo_audit_does_not_false_positive_glasses_on_bare_face(self):
        report = TOOL.Report()
        TOOL.photo_audit(self._single_person_bytes(), report)
        # 无眼镜合成图：两侧头发贴边不算眼镜；无痕迹＝符合定稿（OK），不误报
        self.assertEqual([], [(lv, lb, dt) for lv, lb, dt in report.fails()])
        self.assertTrue(any(lb.startswith("眼 band 无眼镜痕迹")
                            for lv, lb, _ in report if lv == TOOL.OK))
        self.assertFalse(any("疑似被画出眼镜" in lb for _, lb, _ in report))


class PromptCarriesLocksTest(unittest.TestCase):
    def test_assembled_prompt_carries_all_locks(self):
        text = PP.assemble_photo_prompt(
            scene="街角咖啡馆室内", outfit="JK·樱粉｜短袖白衬衫，JK·樱粉｜樱粉格裙",
            hairstyle="黑长直空气刘海", photo_mode="selfie",
            identity=PP.IDENTITY_LOCK + "。" + CONS.FACE_LOCK,
            extra="自拍，喝咖啡", no_prop=True)
        for word in ("155cm", "六头身", "黑长直", "空气刘海", "禁止换脸", "眼镜", "母图"):
            self.assertIn(word, text)
        report = TOOL.Report()
        TOOL.prompt_audit(text, report)
        self.assertEqual([], [(lv, lb, dt) for lv, lb, dt in report.fails()])

    def test_prompt_audit_flags_unlocked_prompt(self):
        report = TOOL.Report()
        TOOL.prompt_audit("【场景】街上\n【服装】白T", report)
        self.assertTrue(report.fails())


if __name__ == "__main__":
    unittest.main(verbosity=2)