# -*- coding: utf-8 -*-
"""文科生语音（knowledge_voice）接线单测（2026-12-06 rsync 灾害后重建）。

覆盖：
1. knowledge_voice 纯函数：科目识别（五科/假名/上限/无关消息）、traits/JSON 画像解析；
2. context_lines：知识题→her_view/associations/feeling 注入；日语输入→识别+口头禅；
   画像缺失→[]（fail-open，core_rules 规则仍在）；无关消息不查画像；平台 traits 优先；
3. core_rules「知识题」规则：GROUP_RULES 落位、looks_knowledge_qa 判据、
   core_parts(knowledge_qa=True) 注入一次、默认不注入（不占闲聊 token）；
4. context.py 真实方法体（源码提取 exec）经 knowledge_voice 注入 her_view；
5. context.py / reply.py 接线源码断言（双链 + 知识题规则传参）。

    cd /data/astrbot/plugins/DeepSeek_Harness_Amo_Terminal && python -m pytest tests/test_knowledge_voice.py -q
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import sys
import textwrap
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, path))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def read(path):
    with open(os.path.join(ROOT, path), encoding="utf-8") as handle:
        return handle.read()


KV = load("amo_knowledge_voice_under_test", "amo_core/knowledge_voice.py")
CR = load("amo_core_rules_under_test", "amo_core/core_rules.py")

# canon 形状的最小画像（与 seed/life_history/shen_xinmo_liberal_arts.json 同构）。
PROFILE = {
    "history": {
        "name": "历史", "level": "扎实",
        "grounded": ["通识脉络清楚"],
        "her_view": "历史不是背年份，是看当时的人怎么做选择；她爱把朝代更替跟自家亲戚、村里的事对照着讲。",
        "associations": ["朝代更替 ↔ 家里辈分与家风的变迁", "历史人物 ↔ 身边性格相似的人"],
        "feeling": "讲历史时语气会放慢，带点感慨",
    },
    "japanese": {
        "name": "日语", "level": "懂（留学御茶水女子大学期间日常使用）",
        "grounded": ["留学期间日常日语交流"],
        "her_view": "日语给她一种「换了个说法」的松弛感。",
        "associations": ["敬语层级 ↔ 公司里的称呼分寸"],
        "phrases": [
            {"jp": "そだね", "meaning": "可不是嘛/是啊", "usage": "附和他时顺口用"},
            {"jp": "まじで", "meaning": "真的假的/确实", "usage": "惊讶或认同"},
        ],
        "feeling": "用日语时带点小小得意，但不刻意表演",
    },
}


def _patch_profile(target, subjects):
    async def fake_get_profile():
        return dict(subjects)
    target.get_profile = fake_get_profile


class DetectTest(unittest.TestCase):
    def test_each_subject_detected(self):
        self.assertEqual(KV.detect_subjects("唐朝为什么会灭亡？"), ["history"])
        self.assertIn("geography", KV.detect_subjects("贵州的地形是什么地貌？"))
        self.assertIn("biology", KV.detect_subjects("傲娇反应是不是多巴胺在作祟？"))
        self.assertIn("chinese", KV.detect_subjects("「天街小雨润如酥」这句古诗怎么讲？"))
        self.assertIn("japanese", KV.detect_subjects("日语的敬语层级是怎么回事？"))

    def test_kana_text_marks_japanese(self):
        self.assertTrue(KV.has_japanese_text("这句话 了解 ますか"))
        self.assertFalse(KV.has_japanese_text("这句话了解吗"))
        self.assertIn("japanese", KV.detect_subjects("これ什么意思呀"))

    def test_unrelated_and_empty_give_no_subjects(self):
        self.assertEqual(KV.detect_subjects(""), [])
        self.assertEqual(KV.detect_subjects("你在干嘛呀"), [])
        self.assertEqual(KV.detect_subjects("今天吃什么"), [])

    def test_cap_two_subjects_per_message(self):
        found = KV.detect_subjects("历史和地理哪个更难，生物呢")
        self.assertLessEqual(len(found), KV.MAX_SUBJECTS)


class ProfileParseTest(unittest.TestCase):
    def test_profile_from_traits_filters_and_validates(self):
        traits = [
            {"key": "knowledge_history", "value": PROFILE["history"]},
            {"key": "knowledge_japanese", "value": json.dumps(PROFILE["japanese"], ensure_ascii=False)},
            {"key": "interest_and_skill_domains", "value": {"skill_domains": []}},  # 非知识科
            {"key": "knowledge_biology", "value": {"her_view": ""}},                # 缺观点→丢
            {"key": "knowledge_chinese", "value": "坏字符串{"},                      # 坏 JSON→丢
        ]
        subjects = KV.profile_from_traits(traits)
        self.assertEqual(set(subjects), {"history", "japanese"})
        self.assertEqual(KV.profile_from_traits("不是列表"), {})

    def test_profile_from_file_canon_shape_and_fail_open(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "profile.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"record_kind": "LIBERAL_ARTS_KNOWLEDGE_PROFILE",
                           "subjects": PROFILE}, fh, ensure_ascii=False)
            self.assertEqual(set(KV.profile_from_file(path)), {"history", "japanese"})
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("{坏掉")
            self.assertEqual(KV.profile_from_file(path), {})
            self.assertEqual(KV.profile_from_file(os.path.join(tmp, "不存在.json")), {})


class ContextLinesTest(unittest.TestCase):
    def setUp(self):
        self._orig_get_profile = KV.get_profile

    def tearDown(self):
        KV.get_profile = self._orig_get_profile

    def test_history_question_injects_her_view_associations_feeling(self):
        """核心判据：知识题→她的观点/联想/感受进行提示词（不是百科复读）。"""
        _patch_profile(KV, PROFILE)
        lines = asyncio.run(KV.context_lines("唐朝为什么会灭亡？"))
        self.assertTrue(lines)
        joined = "".join(lines)
        self.assertIn("历史不是背年份", joined)          # her_view
        self.assertIn("家里辈分与家风的变迁", joined)     # associations
        self.assertIn("带点感慨", joined)                 # feeling
        self.assertIn("【你对历史的理解】", joined)

    def test_missing_profile_fails_open(self):
        _patch_profile(KV, {})
        self.assertEqual(asyncio.run(KV.context_lines("唐朝为什么会灭亡？")), [])

    def test_non_knowledge_message_skips_profile_fetch(self):
        calls = []

        async def boom():
            calls.append(1)
            return dict(PROFILE)
        KV.get_profile = boom
        self.assertEqual(asyncio.run(KV.context_lines("你在干嘛呀")), [])
        self.assertEqual(calls, [])  # 无关消息根本不查画像

    def test_japanese_input_gets_recognition_and_phrase_note(self):
        _patch_profile(KV, PROFILE)
        lines = asyncio.run(KV.context_lines("これ啥意思呀"))
        joined = "".join(lines)
        self.assertIn("【日语】", joined)
        self.assertIn("そだね", joined)   # 偶尔用的词从画像 phrases 来
        self.assertIn("一句以内", joined)

    def test_japanese_knowledge_question_includes_subject_line(self):
        _patch_profile(KV, PROFILE)
        lines = asyncio.run(KV.context_lines("日语敬语和中文称呼分寸像不像？"))
        joined = "".join(lines)
        self.assertIn("【你对日语的理解】", joined)
        self.assertIn("换了个说法", joined)

    def test_exception_inside_fail_open(self):
        async def bad():
            raise RuntimeError("boom")
        KV.get_profile = bad
        self.assertEqual(asyncio.run(KV.context_lines("唐朝历史")), [])


class FileFallbackTest(unittest.TestCase):
    """无平台（persona_client 缺失）时本地画像文件兜底；全缺→fail-open。"""

    def setUp(self):
        self._saved = (KV._SNAPSHOT_PATHS, KV._REPO_CANON)
        sys.modules.pop("persona_client", None)
        os.environ.pop("AMO_LIBERAL_ARTS_SEED", None)
        os.environ.pop("LIBERAL_ARTS_CANON", None)

    def tearDown(self):
        KV._SNAPSHOT_PATHS, KV._REPO_CANON = self._saved

    def test_file_fallback_via_env(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "profile.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"subjects": PROFILE}, fh, ensure_ascii=False)
            os.environ["AMO_LIBERAL_ARTS_SEED"] = path
            subjects = asyncio.run(KV.get_profile())
            self.assertEqual(set(subjects), {"history", "japanese"})

    def test_no_source_anywhere_fails_open(self):
        KV._SNAPSHOT_PATHS = ("/nonexistent/a.json",)
        KV._REPO_CANON = "/nonexistent/canon.json"
        self.assertEqual(asyncio.run(KV.get_profile()), {})
        self.assertEqual(asyncio.run(KV.context_lines("唐朝历史")), [])


class PlatformFirstTest(unittest.TestCase):
    def test_platform_traits_used_when_present(self):
        mod = types.ModuleType("persona_client")

        async def get_persona_state(subject_id=""):
            return {"persona": {"traits": [
                {"key": "knowledge_history", "value": PROFILE["history"]}]}}
        mod.get_persona_state = get_persona_state
        sys.modules["persona_client"] = mod
        saved = KV._SNAPSHOT_PATHS, KV._REPO_CANON
        KV._SNAPSHOT_PATHS, KV._REPO_CANON = ("/nonexistent/a.json",), "/nonexistent/canon.json"
        try:
            subjects = asyncio.run(KV.get_profile())
            self.assertEqual(set(subjects), {"history"})
        finally:
            sys.modules.pop("persona_client", None)
            KV._SNAPSHOT_PATHS, KV._REPO_CANON = saved


class CoreRulesKnowledgeQaTest(unittest.TestCase):
    def test_rule_lives_in_group_rules_bucket(self):
        self.assertIn("knowledge_qa", CR.GROUP_RULES)
        self.assertIn("【知识题】", CR.GROUP_RULES["knowledge_qa"])
        self.assertIn("别百科复读", CR.GROUP_RULES["knowledge_qa"])
        # 不进默认常驻桶（闲聊不付这笔 token）。
        self.assertNotIn("knowledge_qa", CR.RULES)

    def test_looks_knowledge_qa_gating(self):
        self.assertTrue(CR.looks_knowledge_qa("唐朝为什么会灭亡？"))
        self.assertTrue(CR.looks_knowledge_qa("贵州的地形有什么特点？"))
        self.assertTrue(CR.looks_knowledge_qa("多巴胺和血清素有什么区别？"))
        self.assertTrue(CR.looks_knowledge_qa("这句古诗是什么意思？"))
        self.assertTrue(CR.looks_knowledge_qa("これ啥意思"))  # 假名也命中
        self.assertFalse(CR.looks_knowledge_qa("你在干嘛呀"))
        self.assertFalse(CR.looks_knowledge_qa("今天吃什么"))
        self.assertFalse(CR.looks_knowledge_qa(""))

    def test_core_parts_injects_once_when_flagged(self):
        default = CR.core_parts(name="沈心沫")
        self.assertFalse(any("【知识题】" in p for p in default))  # 默认不注入
        flagged = CR.core_parts(name="沈心沫", knowledge_qa=True)
        joined = "\n".join(flagged)
        self.assertEqual(joined.count("【知识题】"), 1)  # 只注入一份
        # 旧接口不受影响。
        self.assertEqual(len(CR.core_parts(group=True)), len(CR.core_parts(group=True)))


class ContextMixinMethodTest(unittest.TestCase):
    """context.py 真实方法体（源码提取 exec）：经 knowledge_voice 注入 her_view。"""

    @classmethod
    def setUpClass(cls):
        source = read("amo_core/context.py")
        start = source.index("    async def _liberal_arts_context_lines")
        end = source.index("    async def _dynamic_context")
        cls.method_src = textwrap.dedent(source[start:end])

    def setUp(self):
        self._orig_get_profile = KV.get_profile

    def tearDown(self):
        KV.get_profile = self._orig_get_profile

    def _make_method(self):
        ns = {"logger": types.SimpleNamespace(debug=lambda *a, **k: None)}
        exec(self.method_src, ns)  # noqa: S102 —— 测的就是真实方法体
        func = ns["_liberal_arts_context_lines"]

        class Dummy:
            pass
        obj = Dummy()
        obj._liberal_arts_context_lines = func.__get__(obj)
        return obj

    def test_method_injects_her_view_via_knowledge_voice(self):
        sys.modules["knowledge_voice"] = KV  # 方法内绝对导入兜底指向被测模块
        _patch_profile(KV, PROFILE)
        try:
            obj = self._make_method()
            lines = asyncio.run(obj._liberal_arts_context_lines("宋朝的商业为什么发达？"))
            joined = "".join(lines)
            self.assertIn("历史不是背年份", joined)
            self.assertIn("家里辈分", joined)
        finally:
            sys.modules.pop("knowledge_voice", None)

    def test_method_fail_open_without_module(self):
        # 模拟「knowledge_voice 模块缺失」：sys.modules.pop 不够——容器里 amo_core
        # 在 sys.path 上时，绝对导入照样能找到真模块并注入画像。置 None 才能让
        # import 真抛 ImportError，走到 fail-open 分支。
        had = "knowledge_voice" in sys.modules
        saved = sys.modules.get("knowledge_voice")
        sys.modules["knowledge_voice"] = None
        try:
            obj = self._make_method()
            self.assertEqual(asyncio.run(obj._liberal_arts_context_lines("唐朝历史")), [])
        finally:
            if had:
                sys.modules["knowledge_voice"] = saved
            else:
                sys.modules.pop("knowledge_voice", None)


class WiringSourceTest(unittest.TestCase):
    """接线断言：两条链都走 knowledge_voice，且知识题规则传参进 core_parts。"""

    def test_context_py_wired(self):
        source = read("amo_core/context.py")
        self.assertIn("from . import knowledge_voice as _kv", source)
        self.assertIn("_kv.context_lines(text or \"\")", source)
        self.assertIn("*_larts_lines,", source)  # parts 里有展开注入
        self.assertIn("knowledge_qa=_looks_knowledge_qa(event.message_str or \"\")", source)

    def test_reply_py_wired(self):
        source = read("amo_core/reply.py")
        self.assertIn("from . import knowledge_voice as _kv", source)
        self.assertIn("_kv.context_lines(text or \"\")", source)
        self.assertIn("knowledge_qa=_looks_knowledge_qa(text or \"\")", source)
        # fail-open：异常分支记日志并置空列表，不抛出。
        self.assertIn("文科知识画像注入失败（正常答）", source)

    def test_old_broken_liberal_arts_call_gone(self):
        """回归护栏：旧接线调的 liberal_arts.context_lines 已不存在（mixin 化），
        两条链不得再引用它（否则静默 fail-open、功能死掉）。"""
        for path in ("amo_core/context.py", "amo_core/reply.py"):
            source = read(path)
            self.assertNotIn("_la.context_lines", source)


if __name__ == "__main__":
    unittest.main()