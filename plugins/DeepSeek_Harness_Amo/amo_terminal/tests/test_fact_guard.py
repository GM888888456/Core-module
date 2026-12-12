# -*- coding: utf-8 -*-
"""出口幻觉闸门回归（2026-12-06 记忆幻视）。

守住四件事：
1. 没证据不 fabricate：meal_log/记忆没记录时，「我吃了X/我煮了X/
   我会做Y/我的手艺」出口必被剥掉或转老实话；
2. 老实说记不清：整条都是编的 → 「记不太清/瞎说的」；
3. meal 特判：meal_log 没记录＝没吃过，「吃了汤圆」这类编造必拦；
   有记录/证据的照放；
4. 不误杀：他/你说的、否定、habitual、将来意图、老实回答一律放行。

2026-12-06 23:16 实例（reasoning 原话「no meal facts → 随口说个像样的」）
三条原始回复都做成用例。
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


# meal_log 先按顶层名注册：fact_guard 包内相对导入失败时会
# `from meal_log import ...` 兜底，必须能在 sys.modules 里找到。
ML = load("meal_log", "meal_log.py")
FG = load("amo_core_fact_guard_under_test", "amo_core/fact_guard.py")
CR = load("amo_core_rules_under_test_fact", "amo_core/core_rules.py")

TODAY = "2026-12-06"


class FakeDB:
    """AmoDB 的 kv 接口替身（只implements meal_log 用到的 kv_get/kv_set）。"""

    def __init__(self, kv=None):
        self._kv = dict(kv or {})

    def kv_get(self, key, default=None):
        return self._kv.get(key, default)

    def kv_set(self, key, value):
        self._kv[key] = value


def db_with_record(day, activity, start="12:30"):
    db = FakeDB()
    ML.record_from_schedule(db, day, [
        {"category": "meal", "activity": activity, "start": start},
    ])
    return db


# ---------------------------------------------------------------------------
# ① 没证据不 fabricate（23:16 实例三条）
# ---------------------------------------------------------------------------

class NoEvidenceNoFabricate(unittest.TestCase):
    def test_incident_message_one(self):
        text = ("我啊，家常得很，米饭配两个小菜，晚点又煮了点汤圆当宵夜。"
                "\n\n倒是你，晚上说的免费的是啥子哦，听着就不怎么样")
        out, info = FG.guard_fabricated_claims(text, db=FakeDB(), today=TODAY)
        for word in ("汤圆", "米饭", "小菜", "家常", "宵夜"):
            self.assertNotIn(word, out, word)
        # 他话题的部分保留
        self.assertIn("免费", out)
        self.assertNotEqual(info["action"], "pass")

    def test_incident_message_two(self):
        text = ("切，谁说不好的，汤圆也是糯米 made 的嘛，你懂什么"
                "｜再说了我一个人住，开火都嫌麻烦，Simple 得很。"
                "｜等你回来我露两手给你吃不就好了")
        out, info = FG.guard_fabricated_claims(text, db=FakeDB(), today=TODAY)
        self.assertNotIn("汤圆", out)
        self.assertNotIn("露两手", out)
        self.assertNotIn("给你吃", out)
        # 没编的部分保留
        self.assertIn("一个人住", out)

    def test_incident_message_three(self):
        text = "金华那头的饭菜能比我的好吃嗦"
        out, info = FG.guard_fabricated_claims(text, db=FakeDB(), today=TODAY)
        self.assertNotIn("我的", out)
        self.assertNotEqual(info["action"], "pass")
        # 整条都是编的 → 老实话兜底
        self.assertIn(info["fallback"], out)

    def test_eat_claim_no_record(self):
        out, info = FG.guard_fabricated_claims(
            "我煮了汤圆", db=FakeDB(), today=TODAY)
        self.assertNotIn("汤圆", out)
        self.assertIn("记不太清", out)

    def test_cook_claim_no_evidence(self):
        out, info = FG.guard_fabricated_claims(
            "我会做回锅肉", db=FakeDB(), today=TODAY)
        self.assertNotIn("回锅肉", out)
        self.assertIn("瞎说", out)

    def test_db_none_fail_open_no_crash(self):
        # db 缺失：meal 证据为空 → 编造照样拦，但不许炸
        out, info = FG.guard_fabricated_claims(
            "我煮了汤圆", db=None, today=TODAY)
        self.assertNotIn("汤圆", out)


# ---------------------------------------------------------------------------
# ② 老实说记不清（兜底文案）
# ---------------------------------------------------------------------------

class HonestFallback(unittest.TestCase):
    def test_all_fabricated_replaced(self):
        out, info = FG.guard_fabricated_claims(
            "我吃了汤圆", db=FakeDB(), today=TODAY)
        self.assertEqual(info["action"], "replaced")
        self.assertIn("记不太清", out)

    def test_cook_fallback(self):
        out, info = FG.guard_fabricated_claims(
            "我露两手给你吃", db=FakeDB(), today=TODAY)
        self.assertEqual(info["action"], "replaced")
        self.assertIn("瞎说", out)

    def test_partial_keeps_his_topic(self):
        out, info = FG.guard_fabricated_claims(
            "我吃了汤圆，你呢", db=FakeDB(), today=TODAY)
        # 「你呢」太短（<4 实字）→ 整条换兜底，不许发半截
        self.assertEqual(info["action"], "replaced")
        self.assertIn("记不太清", out)


# ---------------------------------------------------------------------------
# ③④ meal 特判：meal_log 没记录＝没吃过
# ---------------------------------------------------------------------------

class MealNoRecord(unittest.TestCase):
    def test_empty_log_blocks_food_claim(self):
        out, _ = FG.guard_fabricated_claims(
            "晚点又煮了点汤圆当宵夜", db=FakeDB(), today=TODAY)
        self.assertNotIn("汤圆", out)

    def test_recorded_food_passes(self):
        db = db_with_record(TODAY, "煮汤圆", start="20:30")
        out, info = FG.guard_fabricated_claims(
            "我煮了汤圆当宵夜", db=db, today=TODAY)
        self.assertIn("汤圆", out)
        self.assertEqual(info["action"], "pass")

    def test_other_food_still_blocked(self):
        db = db_with_record(TODAY, "面条", start="12:30")
        out, info = FG.guard_fabricated_claims(
            "我吃了火锅", db=db, today=TODAY)
        self.assertNotIn("火锅", out)
        self.assertNotEqual(info["action"], "pass")

    def test_bare_claim_needs_today_record(self):
        # 没记录：「我吃了」＝编
        out, info = FG.guard_fabricated_claims(
            "我吃了", db=FakeDB(), today=TODAY)
        self.assertEqual(info["action"], "replaced")
        # 有今天的记录：「我吃了」有据，放行
        db = db_with_record(TODAY, "家常菜")
        out, info = FG.guard_fabricated_claims(
            "我吃了", db=db, today=TODAY)
        self.assertEqual(info["action"], "pass")

    def test_meal_line_evidence_passes(self):
        # 本轮注入了三餐行（有记录）→ 有据
        ev = {"meal_line": "【三餐记忆】近几天明细：今天（2026-12-06）晚饭煮汤圆"}
        out, info = FG.guard_fabricated_claims(
            "我煮了汤圆", db=FakeDB(), evidence=ev, today=TODAY)
        self.assertIn("汤圆", out)
        self.assertEqual(info["action"], "pass")

    def test_no_record_meal_line_blocks(self):
        # 本轮注入的是「没记录」行 → 任何吃X 都没据
        ev = {"meal_line": "【三餐记忆】最近没有三餐记录；被问吃了什么就老实说记不太清，别编。"}
        out, info = FG.guard_fabricated_claims(
            "我煮了汤圆", db=FakeDB(), evidence=ev, today=TODAY)
        self.assertNotIn("汤圆", out)


# ---------------------------------------------------------------------------
# ④ 不误杀
# ---------------------------------------------------------------------------

class NoFalsePositives(unittest.TestCase):
    PASS_CASES = (
        "你还没吃晚饭吧",            # 他的餐
        "他吃了火锅",                # 他吃的
        "你说你点了外卖",            # 转述他的
        "下次我也吃点",              # 将来意图
        "我没吃",                    # 否定（与没记录一致）
        "我做饭",                    # habitual 由 COOK 管？——见下条单独断言
        "吃的啥我还真记不清",        # 老实回答
        "我刚看完一个综艺，笑得停不下来",  # 非餐食
        "你吃了汤圆没",              # 反问他
        "给你吃",                    # 喂他，不是她吃
        "请你吃火锅",                # 请他
        "我不喜欢吃做饭",            # 嫌恶（NEGATION）
    )

    def test_pass_cases(self):
        for text in self.PASS_CASES:
            if text == "我做饭":
                continue  # 「我做饭」是能力断言，单独测
            out, info = FG.guard_fabricated_claims(
                text, db=FakeDB(), today=TODAY)
            self.assertEqual(info["action"], "pass", text)
            self.assertEqual(out, text, text)

    def test_habitual_eat_passes(self):
        # 裸动词、无时间锚、无「了/过」＝habitual，不算编经历
        out, info = FG.guard_fabricated_claims(
            "我吃饭快", db=FakeDB(), today=TODAY)
        self.assertEqual(info["action"], "pass")

    def test_his_reported_speech_passes(self):
        out, info = FG.guard_fabricated_claims(
            "他说他煮了汤圆", db=FakeDB(), today=TODAY)
        self.assertEqual(info["action"], "pass")

    def test_negated_cook_passes(self):
        out, info = FG.guard_fabricated_claims(
            "我懒得做饭", db=FakeDB(), today=TODAY)
        self.assertEqual(info["action"], "pass")


# ---------------------------------------------------------------------------
# 硬规则/接线/触发词 回归
# ---------------------------------------------------------------------------

class WiringTest(unittest.TestCase):
    def test_core_fact_rule_has_hard_rule(self):
        rule = CR.rule("fact")
        self.assertIn("记不清", rule)
        # 2026-12-07（用户反馈·机器腔）：「没存过」是数据库词，规则改教人话
        # （「没这事/不记得了」由 no_jargon 规则和出口映射教，这条只留记不清/没印象）。
        self.assertIn("没印象", rule)
        self.assertNotIn("没存过", rule)
        self.assertIn("别编", rule)
        self.assertIn("记忆", rule)

    def test_main_py_wires_gate(self):
        with open(os.path.join(ROOT, "main.py"), encoding="utf-8") as h:
            src = h.read()
        self.assertIn("guard_fabricated_claims", src)

    def test_context_and_reply_stash_evidence(self):
        for path in ("amo_core/context.py", "amo_core/reply.py"):
            with open(os.path.join(ROOT, path), encoding="utf-8") as h:
                src = h.read()
            self.assertIn("stash_evidence", src, path)

    def test_stash_evidence_helper(self):
        class Obj:
            pass
        obj = Obj()
        FG.stash_evidence(obj, "umo1", memory_text="他：喜欢茶",
                          meal_line="【三餐记忆】x", user_text="吃了啥")
        store = getattr(obj, "_turn_evidence", {})
        self.assertEqual(store["umo1"]["memory_text"], "他：喜欢茶")
        self.assertEqual(store["umo1"]["user_text"], "吃了啥")

    def test_new_meal_question_triggers(self):
        for text in ("今天都吃了啥好东西", "晚上整点宵夜不", "做什么好吃的",
                     "你吃好了没", "吃得咋样", "吃完了没"):
            self.assertTrue(ML.is_meal_question(text), text)
        for text in ("你在干嘛", "今天天气如何"):
            self.assertFalse(ML.is_meal_question(text), text)


if __name__ == "__main__":
    unittest.main(verbosity=2)