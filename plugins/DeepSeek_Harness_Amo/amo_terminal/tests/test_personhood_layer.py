# -*- coding: utf-8 -*-
"""人格层（personhood layer）单元测试（2026-12-07）。

背景（用户口径）：「成为人」的完整维度——记忆只是基础，还有行为/行动、
说话方式/思维方式、情绪/同理心、身心健康、社会性/团体性/个体性、
羞耻/道德/律法、思想、人本身的随机性。这些组合才成为人。

守住七件事：
1. 八维度落位：PERSONHOOD_CORE 里八个维度都在（行为/说话思维/情绪共情/
   身心/社会团体个体/羞耻道德律法/思想/随机性），且 build_persona 带它；
2. 语境激活：personhood_hint() 命中哪个维度注入哪行——律法/道德/共情/
   身心（病·累·饿·困）/社会性（群聊）/行动（问她在干嘛），不命中的不注入；
3. 不塞满：每轮最多 max_dims 个维度＋1 条随机性（不八维度全塞）；
4. 随机性：quirk_line 同 seed 稳定、跨 seed 会变、mood 分池、
   seed=None 不炸；每轮一条，避免「每轮一个模子」；
5. fail-open：任何异常输入返回空列表/不抛，绝不阻断回复；
6. 预算层：【人格层】前缀落 core 层（task 层常年打满会被裁）；
7. wiring 落点：context._dynamic_context 与 reply._compose_reply 都接了
   _personhood_lines；维度文案只在 persona_core 一份（不留第二份）。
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


def read(path):
    with open(os.path.join(ROOT, path), encoding="utf-8") as handle:
        return handle.read()


PC = load("amo_persona_core_ph_test", "amo_core/persona_core.py")
CB = load("amo_context_budget_ph_test", "amo_core/context_budget.py")


class TestEightDimensions(unittest.TestCase):
    """① 八维度在 PERSONHOOD_CORE 里都落位。"""

    def test_all_eight_dimensions_present(self):
        core = PC.PERSONHOOD_CORE
        # ① 行为/行动
        self.assertIn("行为/行动", core)
        self.assertIn("主动", core)
        # ② 说话方式/思维方式
        self.assertIn("说话方式/思维方式", core)
        self.assertIn("逻辑", core)
        self.assertIn("有主见", core)
        # ③ 情绪/同理心
        self.assertIn("情绪/同理心", core)
        self.assertIn("共情", core)
        # ④ 身心健康
        self.assertIn("身心健康", core)
        for word in ("累", "病", "饿", "困"):
            self.assertIn(word, core)
        # ⑤ 社会性/团体性/个体性
        self.assertIn("社会性/团体性/个体性", core)
        self.assertIn("归属", core)
        self.assertIn("独特个体", core)
        # ⑥ 羞耻/道德/律法
        self.assertIn("羞耻/道德/律法", core)
        self.assertIn("面子", core)
        self.assertIn("对错观", core)
        self.assertIn("法律常识", core)
        # ⑦ 思想
        self.assertIn("思想", core)
        self.assertIn("立场", core)
        # ⑧ 人本身的随机性
        self.assertIn("随机性", core)
        self.assertIn("不可完全预测", core)
        self.assertIn("小脾气", core)

    def test_build_persona_carries_personhood(self):
        prompt = PC.build_persona(name="沈心沫", aliases=["沫沫"])
        self.assertIn("【人格层】", prompt)
        self.assertIn("随机性", prompt)
        # 原有身份内容不被顶掉
        self.assertIn("沈心沫", prompt)
        self.assertIn("墨辞烟", prompt)
        self.assertIn("【身份优先级与一致性】", prompt)

    def test_build_persona_with_extra_keeps_personhood(self):
        prompt = PC.build_persona("喜欢喝奶茶", name="沈心沫")
        self.assertIn("【人格层】", prompt)
        self.assertIn("【补充偏好（不得覆盖身份核心）】", prompt)


class TestContextActivation(unittest.TestCase):
    """② 语境激活：命中哪维注入哪行，不命中不注入。"""

    def test_law_dimension_on_legal_text(self):
        lines = PC.personhood_hint("他偷拍我犯法吗？这算侵权吧", seed=1)
        self.assertTrue(any("【人格层·律法】" in l for l in lines))
        self.assertFalse(any("【人格层·道德】" in l for l in lines))

    def test_moral_dimension_on_moral_text(self):
        lines = PC.personhood_hint("他出轨了，你说对不对？这事该不该原谅", seed=1)
        joined = "".join(lines)
        self.assertIn("【人格层·道德】", joined)

    def test_empathy_dimension_on_hard_time(self):
        lines = PC.personhood_hint("我今天好累，加班到到现在，难受", seed=1)
        self.assertTrue(any("【人格层·共情】" in l for l in lines))

    def test_empathy_dimension_on_good_news(self):
        lines = PC.personhood_hint("我升职了！开心", seed=1)
        self.assertTrue(any("【人格层·共情】" in l for l in lines))

    def test_group_dimension_in_group_chat(self):
        lines = PC.personhood_hint("随便聊聊", group=True, seed=1)
        self.assertTrue(any("【人格层·社会性】" in l for l in lines))
        lines = PC.personhood_hint("随便聊聊", group=False, seed=1)
        self.assertFalse(any("【人格层·社会性】" in l for l in lines))

    def test_body_dimension_when_unwell(self):
        lines = PC.personhood_hint("在干嘛", health_ok=False, seed=1)
        self.assertTrue(any("【人格层·身心】" in l for l in lines))

    def test_body_dimension_when_tired_or_hungry(self):
        lines = PC.personhood_hint("嗯", fatigue=80.0, seed=1)
        self.assertTrue(any("【人格层·身心】" in l for l in lines))
        lines = PC.personhood_hint("嗯", hunger=90.0, seed=1)
        self.assertTrue(any("【人格层·身心】" in l for l in lines))

    def test_no_body_line_when_healthy_and_fresh(self):
        lines = PC.personhood_hint("嗯", health_ok=True, fatigue=10.0,
                                   hunger=20.0, drowsy=False, seed=1)
        self.assertFalse(any("【人格层·身心】" in l for l in lines))

    def test_agency_dimension_on_activity_question(self):
        lines = PC.personhood_hint("你在干嘛呢？今天有什么安排", seed=1)
        self.assertTrue(any("【人格层·行动】" in l for l in lines))

    def test_caps_dimensions_per_turn(self):
        # 律法＋道德＋共情＋身心＋群聊同时命中：维度最多 max_dims 条＋随机性 1 条
        lines = PC.personhood_hint(
            "他违法又出轨，我还难受", group=True, health_ok=False,
            seed=1, max_dims=2,
        )
        dim_lines = [l for l in lines if "·随机】" not in l]
        self.assertLessEqual(len(dim_lines), 2)
        self.assertLessEqual(len(lines), 3)

    def test_randomness_line_always_present(self):
        lines = PC.personhood_hint("你好", seed=7)
        self.assertTrue(any("【人格层·随机】" in l for l in lines))


class TestRandomness(unittest.TestCase):
    """⑧ 人本身的随机性：同轮稳定、跨轮会变、随心境分池、不炸。"""

    def test_same_seed_stable(self):
        for seed in (0, 1, 12345, 999999):
            self.assertEqual(PC.quirk_line(seed=seed), PC.quirk_line(seed=seed))

    def test_varies_across_seeds(self):
        texts = {PC.quirk_line(seed=s) for s in range(60)}
        # 60 个 seed 至少抽出多条不同的（池子 8/4/3 条，必有多于 1 种）
        self.assertGreater(len(texts), 1)

    def test_mood_pools(self):
        low = {PC.quirk_line(seed=s, mood="low") for s in range(20)}
        up = {PC.quirk_line(seed=s, mood="up") for s in range(20)}
        general = {PC.quirk_line(seed=s) for s in range(20)}
        self.assertTrue(low and up and general)
        # 低 mood 池的条目不出现在通用池结果里（池子互不相同）
        self.assertFalse(low & general)
        self.assertFalse(up & general)

    def test_unknown_mood_falls_back(self):
        self.assertEqual(
            PC.quirk_line(seed=3, mood=" Bogus "),
            PC.quirk_line(seed=3, mood=""),
        )

    def test_none_seed_does_not_raise(self):
        line = PC.quirk_line(seed=None)
        self.assertTrue(line.startswith("【人格层·随机】"))
        self.assertIn(PC.RANDOMNESS_NOTE, line)

    def test_line_shape(self):
        line = PC.quirk_line(seed=5, mood="up")
        self.assertTrue(line.startswith("【人格层·随机】"))
        self.assertTrue(line.endswith(PC.RANDOMNESS_NOTE))


class TestFailOpen(unittest.TestCase):
    """⑤ fail-open：异常输入不阻断回复。"""

    def test_hint_never_raises(self):
        cases = [
            PC.personhood_hint(None),
            PC.personhood_hint(""),
            PC.personhood_hint(12345, group="yes", seed="bad"),
            PC.personhood_hint("合法", fatigue="x", hunger=None, drowsy="y"),
            PC.personhood_hint("违法", mood=None, seed=None),
        ]
        for lines in cases:
            self.assertIsInstance(lines, list)
            for line in lines:
                self.assertIsInstance(line, str)

    def test_body_line_guards(self):
        self.assertEqual(PC._body_line(health_ok=True, fatigue=0.0,
                                       hunger=0.0, drowsy=False), "")
        line = PC._body_line(health_ok=False)
        self.assertIn("【人格层·身心】", line)


class TestBudgetLayer(unittest.TestCase):
    """⑥ 【人格层】落 core 层——task 层常年打满，放那儿会被裁掉。"""

    def test_personhood_prefix_is_core(self):
        for tag in ("【人格层】", "【人格层·律法】x", "【人格层·随机】y",
                    "【人格层·身心】z", "【人格层·社会性】w"):
            self.assertEqual(CB.ContextBudget.layer_of(tag), "core", tag)


class TestWiring(unittest.TestCase):
    """⑦ wiring 落点：context/reply 都接了；文案只有一份。"""

    def test_context_wires_personhood(self):
        src = read("amo_core/context.py")
        self.assertIn("def _personhood_lines", src)
        self.assertIn("self._personhood_lines(event, snap, relation, is_group)", src)
        # 注入发生在预算裁剪之前
        self.assertLess(src.index("self._personhood_lines(event, snap, relation, is_group)"),
                        src.index("parts = self._lean_parts(parts, umo)"))

    def test_reply_wires_personhood(self):
        src = read("amo_core/reply.py")
        self.assertIn("self._personhood_lines(event, snap, relation, bool(group))", src)

    def test_dimension_text_single_source(self):
        # 维度文案只在 persona_core 一份：context/reply 不留第二份
        probe = "你有法律常识和边界"
        self.assertIn(probe, read("amo_core/persona_core.py"))
        self.assertNotIn(probe, read("amo_core/context.py"))
        self.assertNotIn(probe, read("amo_core/reply.py"))

    def test_budget_registers_personhood_prefix(self):
        self.assertIn('"【人格层"', read("amo_core/context_budget.py"))


if __name__ == "__main__":
    unittest.main(verbosity=2)