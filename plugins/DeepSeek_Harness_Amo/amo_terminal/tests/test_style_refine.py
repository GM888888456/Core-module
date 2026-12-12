# -*- coding: utf-8 -*-
"""AI 润色 · style_refine（抄 SIiOC style_core）回归（2026-12-06）。

锁四块（全部纯函数，离线可跑）：
1. 指纹 compute_fingerprint / fingerprint_prompt：样本闸门、比例字段；
2. 实现层 realize_style / realize_question / should_short_bubble：
   指纹闸门（无指纹 no-op）、只动句尾不改内容、幂等、ineligible 不动；
3. 提炼提示词 build_refine_prompt / build_extract_prompt / parse_profile_json；
4. 注入渲染 build_style_section / build_example_section：空档案不注入、
   换行拍平防围栏跳出。
另加源码扫描：main.py 出口已接 realize_message，且原 check_broken 润色
拦截原样在位（新增不覆盖）。
"""

from __future__ import annotations

import importlib.util
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, path))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


SR = load("amo_style_refine", "amo_core/style_refine.py")


def read(path):
    with open(os.path.join(ROOT, path), encoding="utf-8") as handle:
        return handle.read()


def fp(**kw):
    """造一个样本足够的指纹（默认省略号/语气词/问句比例都拉满）。"""
    base = {
        "version": 1,
        "sample_size": 40,
        "avg_chars": 12,
        "median_chars": 10,
        "p10_chars": 4,
        "p90_chars": 25,
        "short_ratio": 0.5,
        "long_ratio": 0.05,
        "question_ratio": 0.3,
        "exclaim_ratio": 0.1,
        "period_ratio": 0.6,
        "ellipsis_ratio": 0.0,
        "tilde_ratio": 0.0,
        "emoji_ratio": 0.0,
        "comma_per_msg": 1.2,
        "particle_ratio": 0.0,
        "top_particles": ["啊"],
    }
    base.update(kw)
    return base


class FingerprintTest(unittest.TestCase):
    def test_empty_sample(self):
        out = SR.compute_fingerprint([])
        self.assertEqual(out["sample_size"], 0)
        self.assertEqual(SR.fingerprint_prompt(out), "")

    def test_stats_and_prompt_gate(self):
        texts = ["今天有点累。", "真的吗？", "哈哈哈哈", "嗯嗯", "去不去？"] * 6
        out = SR.compute_fingerprint(texts)
        self.assertEqual(out["sample_size"], 30)
        for key in ("avg_chars", "short_ratio", "question_ratio",
                    "ellipsis_ratio", "particle_ratio"):
            self.assertIn(key, out)
        self.assertGreaterEqual(out["sample_size"], 1)
        prompt = SR.fingerprint_prompt(out)
        self.assertTrue(prompt, "30 条样本应生成指纹提示")
        self.assertIn("样本", prompt)
        self.assertIn("真实说话数据", prompt)
        # 样本 < 20 不出提示
        self.assertEqual(SR.fingerprint_prompt(SR.compute_fingerprint(texts[:5])), "")
        self.assertEqual(SR.fingerprint_prompt(None), "")

    def test_collect_user_texts_roles(self):
        rows = [{"role": "user", "content": "在吗"},
                {"role": "assistant", "content": "在的"},
                "纯文本行"]
        self.assertIn("在吗", SR.collect_user_texts(rows))
        self.assertIn("纯文本行", SR.collect_user_texts(rows))

    def test_select_exemplars_prefers_style(self):
        texts = ["普通的一句话啊", "今天……有点累", "嗯嗯", "好吧", "真的吗？",
                 "去不去嘛", "哈哈哈", "行吧"]
        out = SR.select_exemplars(texts, limit=3)
        self.assertTrue(0 < len(out) <= 3)
        for item in out:
            self.assertNotIn("\n", item)


class RealizeStyleTest(unittest.TestCase):
    TEXTS = ["今天有点累。", "刚吃完饭。", "外面雨好大。", "这个真的可以吗。",
             "明天再说吧。", "我先去洗澡了。", "你怎么还不睡。", "有点不想动。"]

    def test_no_fingerprint_is_noop(self):
        for t in self.TEXTS:
            self.assertEqual(SR.realize_style(t, None), t)
            self.assertEqual(SR.realize_style(t, {}), t)
            self.assertEqual(SR.realize_style(t, {"sample_size": 5,
                                                  "ellipsis_ratio": 0.9}), t)

    def test_ellipsis_only_changes_sentence_end(self):
        f = fp(ellipsis_ratio=0.5, particle_ratio=0.0)
        changed = unchanged = 0
        for t in self.TEXTS:
            out = SR.realize_style(t, f)
            body = t[:-1]
            if out == t:
                unchanged += 1
            else:
                changed += 1
                # 只可能变成 body+「……」，内容一字不改
                self.assertEqual(out, body + "……")
        self.assertGreater(changed, 0, "40 条指纹下省略号一次都没生效")
        self.assertGreater(unchanged, 0)

    def test_particle_only_appends_safe_particle(self):
        f = fp(ellipsis_ratio=0.0, particle_ratio=0.5)
        changed = 0
        for t in self.TEXTS:
            out = SR.realize_style(t, f)
            if out != t:
                changed += 1
                body = t[:-1]
                self.assertTrue(out.startswith(body))
                self.assertTrue(out.endswith("。"))
                particle = out[len(body):-1]
                self.assertIn(particle, SR._SAFE_PARTICLES)
        self.assertGreater(changed, 0)

    def test_idempotent(self):
        for ratio in ({"ellipsis_ratio": 0.5}, {"particle_ratio": 0.5},
                      {"ellipsis_ratio": 0.4, "particle_ratio": 0.4}):
            f = fp(**ratio)
            for t in self.TEXTS:
                once = SR.realize_style(t, f)
                twice = SR.realize_style(once, f)
                self.assertEqual(once, twice, (t, once))

    def test_ineligible_untouched(self):
        f = fp(ellipsis_ratio=0.9, particle_ratio=0.9)
        bad = ["多行\n文本。", "带链接 https://x.cn/a 。", "这是问句真的吗。",
               "太好了！", "已经……好了。", "太" * 70 + "。"]
        for t in bad:
            self.assertEqual(SR.realize_style(t, f), t, t)

    def test_existing_particle_not_stacked(self):
        f = fp(ellipsis_ratio=0.9, particle_ratio=0.0)
        for t in ["今天有点累啊。", "真的嘛。", "好哦。"]:
            self.assertEqual(SR.realize_style(t, f), t)

    def test_low_ratios_gate_off(self):
        # ellipsis < 0.25 且 particle < 0.30 → 不动
        f = fp(ellipsis_ratio=0.2, particle_ratio=0.25)
        for t in self.TEXTS:
            self.assertEqual(SR.realize_style(t, f), t)


class RealizeQuestionTest(unittest.TestCase):
    def test_gated_and_idempotent(self):
        t = "今天不去图书馆了。"
        f = fp(question_ratio=0.3)
        out = SR.realize_question(t, f)
        if out != t:
            self.assertTrue(out.endswith(SR._QUESTION_SUFFIXES))
            self.assertEqual(SR.realize_question(out, f), out)  # 不叠加
        f0 = fp(question_ratio=0.0)
        self.assertEqual(SR.realize_question(t, f0), t)
        self.assertEqual(SR.realize_question(t, None), t)

    def test_questions_and_exclaims_untouched(self):
        f = fp(question_ratio=0.9)
        for t in ["真的吗？", "太好了！", "行吧。", "太" * 70 + "。"]:
            self.assertEqual(SR.realize_question(t, f), t)

    def test_scan_hits_some_suffix(self):
        """桶驱动契约（确定性）+ 统计扫描：≥8 字的陈述句才可能被补反问。"""
        f = fp(question_ratio=0.3)          # pct = min(30, round(0.3*130)) = 30
        texts = ["今天有点累不想动了。", "刚吃完饭不想说话。", "外面雨好大记得带伞。",
                 "这个真的可以吗。", "明天再说吧你先睡。", "我先去洗澡了一小会。",
                 "有点不想动只想躺着。", "有点困了眼睛睁不开。", "周末一起去爬山吧。",
                 "最近工作有点忙不过来。",
                 # 以下三条 _bucket(..., "question") < 30，必中反问后缀
                 "昨天那件事后来怎么样了。", "这个项目下周就要交了。",
                 "他今天居然主动来找我了。"]
        for t in texts:
            out = SR.realize_question(t, f)
            expect_hit = SR._bucket(t, "question") < 30
            if expect_hit:
                self.assertTrue(out.endswith(SR._QUESTION_SUFFIXES), (t, out))
                self.assertTrue(out.startswith(t[:-1]))
            else:
                self.assertEqual(out, t, t)
        self.assertTrue(any(SR.realize_question(t, f) != t for t in texts))


class ShortBubbleTest(unittest.TestCase):
    def test_gates(self):
        self.assertFalse(SR.should_short_bubble("这就去。", None))
        self.assertFalse(SR.should_short_bubble("短", fp(short_ratio=0.5)))       # <13 字
        self.assertFalse(SR.should_short_bubble("很" * 40 + "。", fp(short_ratio=0.5)))  # >30 字
        self.assertFalse(SR.should_short_bubble("带链接 https://x.cn/ab 呀。", fp(short_ratio=0.5)))
        self.assertFalse(SR.should_short_bubble("短句一个。", fp(short_ratio=0.0)))  # 比例闸门
        # 13~30 字窗口内的变体：逐条锁桶驱动契约，且确有命中
        base = "我现在就去洗澡了先不聊了。"
        variants = [base + "啊" * i for i in range(30)
                    if 13 <= len(base + "啊" * i) <= 30]
        hits = 0
        for v in variants:
            expect = SR._bucket(v, "short_bubble") < 25
            self.assertEqual(SR.should_short_bubble(v, fp(short_ratio=0.5)), expect, v)
            hits += 1 if expect else 0
        self.assertGreater(hits, 0)


class RealizeMessageTest(unittest.TestCase):
    def test_noop_without_fingerprint(self):
        t = "今天有点累。"
        self.assertEqual(SR.realize_message(t), t)
        self.assertEqual(SR.realize_message(t, {}), t)
        self.assertEqual(SR.realize_message(""), "")

    def test_chain_and_idempotent(self):
        f = fp(ellipsis_ratio=0.4, particle_ratio=0.4, question_ratio=0.3)
        t = "今天有点累。"
        once = SR.realize_message(t, f)
        self.assertEqual(once, SR.realize_message(once, f))
        # 链条 = 先 realize_style 再 realize_question
        self.assertEqual(once, SR.realize_question(SR.realize_style(t, f), f))


class ExtractPromptTest(unittest.TestCase):
    def test_refine_prompt_contents(self):
        old = {"name": "阿魔", "catchphrases": ["要得"], "avoid": ["书面语"]}
        p = SR.build_refine_prompt(old, ["新语料一句。", "第二句"], source_note="群聊")
        self.assertIn("【旧档案】", p)
        self.assertIn("要得", p)
        self.assertIn("新语料一句。", p)
        self.assertIn("【新增语料句子】", p)
        self.assertIn("群聊", p)
        self.assertIn("只输出 JSON 对象", p)

    def test_extract_prompt_escapes_newlines(self):
        p = SR.build_extract_prompt(["第一行\n第二行"], source_note="x")
        self.assertIn("第一行 第二行", p)          # 换行被拍平，防伪造指令行
        self.assertNotIn("第一行\n第二行", p)

    def test_parse_profile_json(self):
        good = '{"name": "甲", "catchphrases": ["要得"]}'
        self.assertEqual(SR.parse_profile_json(good)["name"], "甲")
        fenced = "```json\n" + good + "\n```"
        self.assertEqual(SR.parse_profile_json(fenced)["name"], "甲")
        noisy = "好的，这是结果：\n" + good + "\n以上。"
        self.assertEqual(SR.parse_profile_json(noisy)["name"], "甲")
        self.assertIsNone(SR.parse_profile_json("没有 json"))
        self.assertIsNone(SR.parse_profile_json("{bad json"))
        self.assertIsNone(SR.parse_profile_json(""))
        self.assertIsNone(SR.parse_profile_json("[1,2,3]"))  # 非 dict


class InjectSectionTest(unittest.TestCase):
    def test_empty_profile_not_injected(self):
        self.assertEqual(SR.build_style_section({"name": "空"}), "")
        self.assertEqual(SR.build_style_section({}), "")

    def test_profile_renders_with_fences(self):
        profile = {"name": "阿魔", "persona": "像熟悉的朋友",
                   "catchphrases": ["要得"], "avoid": ["客服腔"],
                   "sentence_patterns": ["多用短句"]}
        sec = SR.build_style_section(profile)
        self.assertIn(SR.SECTION_HEADER, sec)
        self.assertIn(SR.SECTION_FOOTER, sec)
        self.assertIn("要得", sec)
        self.assertIn("客服腔", sec)
        self.assertIn("发送前自检", sec)

    def test_newlines_flattened_in_content(self):
        profile = {"persona": "第一行\n第二行"}
        sec = SR.build_style_section(profile)
        self.assertIn("第一行 第二行", sec)
        self.assertNotIn("第一行\n第二行", sec)

    def test_fingerprint_and_exemplars_appended(self):
        profile = {"name": "阿魔", "persona": "朋友"}
        f = fp()
        sec = SR.build_style_section(profile, fingerprint=f,
                                     exemplars=["嗯嗯，好吧"])
        self.assertIn("真实说话数据", sec)
        self.assertIn("语气锚点", sec)

    def test_example_section_pairing(self):
        rows = [{"role": "user", "content": "在吗"},
                {"role": "assistant", "content": "在的"}]
        sec = SR.build_example_section(rows)
        self.assertIn(SR.EXAMPLE_HEADER, sec)
        self.assertIn("在吗", sec)
        self.assertIn("在的", sec)
        self.assertIn(SR.DATA_FENCE_NOTICE, sec)
        self.assertEqual(SR.build_example_section([]), "")
        single = SR.build_example_section([{"content": "单条示例"}])
        self.assertIn("单条示例", single)
        long_row = SR.build_example_section([{"content": "很" * 200}])
        self.assertIn("…", long_row)


class MainWiringTest(unittest.TestCase):
    """main.py 出口接线扫描：新增 realize 钩子在，原润色拦截不丢。"""

    def setUp(self):
        self.src = read("main.py")

    def test_realize_hook_wired(self):
        self.assertIn("from .amo_core import style_refine as _sref", self.src)
        self.assertIn("_sref.realize_message(text, _sfp)", self.src)

    def test_realize_before_polish_check(self):
        """顺序锁：风格实现在出口校验（check_broken）之前。"""
        self.assertLess(self.src.index("_sref.realize_message"),
                        self.src.index("from .amo_core.polish import check_broken"))

    def test_existing_polish_intact(self):
        self.assertIn("from .amo_core.polish import check_broken", self.src)
        self.assertIn("_bad_reason = check_broken(text, _inc)", self.src)
        # 出口书面腔→口语（voice_guard）与八股重写链仍在位
        self.assertIn("from .amo_core.voice_guard import scrub_reply_detailed, polish_generic",
                      self.src)
        self.assertIn("from .amo_core.polish import (check_broken as _cb2, is_vague as _vague,",
                      self.src)

    def test_fingerprint_hook_optional(self):
        """指纹源是可选属性：没接语料统计时 no-op，不抛异常。"""
        self.assertIn('_amo_style_fingerprint', self.src)


if __name__ == "__main__":
    unittest.main(verbosity=2)