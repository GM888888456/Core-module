# -*- coding: utf-8 -*-
"""一日三餐记录（meal_log）的单元测试：记录/周窗口/周总结/检索应答。"""

from __future__ import annotations

import importlib.util
import os
import sys
import unittest
from datetime import date, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def load():
    spec = importlib.util.spec_from_file_location("amo_meal_log",
                                                  os.path.join(ROOT, "meal_log.py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


ML = load()


class FakeDB:
    def __init__(self):
        self.kv = {}

    def kv_get(self, key, default=None):
        return self.kv.get(key, default)

    def kv_set(self, key, value):
        self.kv[key] = value


def causal_day_items(day="2026-12-06"):
    """因果日典型三餐格（生活模拟产出）。"""
    return [
        {"start": "00:00", "end": "07:00", "activity": "睡觉", "place": "家",
         "category": "sleep", "zone": "home"},
        {"start": "07:30", "end": "08:00", "activity": "吃了早饭", "place": "家",
         "category": "meal", "zone": "home"},
        {"start": "12:00", "end": "12:35", "activity": "在公司食堂吃午饭",
         "place": "公司", "category": "meal", "zone": "office"},
        {"start": "19:00", "end": "20:30", "activity": "和朋友吃饭",
         "place": "私房菜", "category": "social", "zone": "restaurant"},
        {"start": "23:00", "end": "24:00", "activity": "睡觉", "place": "家",
         "category": "sleep", "zone": "home"},
    ]


class ParseTest(unittest.TestCase):
    def test_three_slots_parsed(self):
        meals = ML.parse_meals(causal_day_items(), "2026-12-06")
        slots = {m["slot"] for m in meals}
        self.assertEqual(slots, {"breakfast", "lunch", "dinner"})
        by_slot = {m["slot"]: m for m in meals}
        self.assertIn("早饭", by_slot["breakfast"]["what"])
        self.assertIn("食堂", by_slot["lunch"]["what"])
        # 「和朋友吃饭」是 social 类别，靠活动词兜底识别
        self.assertIn("朋友", by_slot["dinner"]["what"])

    def test_no_meal_no_record(self):
        items = [{"start": "09:00", "end": "12:00", "activity": "上班",
                  "place": "公司", "category": "work", "zone": "office"}]
        self.assertEqual(ML.parse_meals(items, "2026-12-06"), [])

    def test_one_per_slot(self):
        items = causal_day_items() + [
            {"start": "07:40", "end": "07:50", "activity": "又吃了点东西",
             "place": "家", "category": "meal", "zone": "home"}]
        meals = ML.parse_meals(items, "2026-12-06")
        breakfasts = [m for m in meals if m["slot"] == "breakfast"]
        self.assertEqual(len(breakfasts), 1)  # 每餐段只记主餐


class RecordWindowTest(unittest.TestCase):
    def test_record_idempotent(self):
        db = FakeDB()
        n1 = ML.record_from_schedule(db, "2026-12-06", causal_day_items())
        n2 = ML.record_from_schedule(db, "2026-12-06", causal_day_items())
        self.assertEqual(n1, 3)
        self.assertEqual(n2, 3)  # 重记覆盖，不重复堆
        self.assertEqual(len(db.kv["meal_log_2026-12-06"]["meals"]), 3)

    def test_index_keeps_7_days(self):
        db = FakeDB()
        for i in range(10):
            day = (date(2026, 11, 25) + timedelta(days=i)).isoformat()
            ML.record_from_schedule(db, day, causal_day_items(day))
        self.assertLessEqual(len(db.kv["meal_log_days"]), 7)

    def test_rolling_week_window(self):
        db = FakeDB()
        today = "2026-12-06"
        for i in range(9):  # 9 天前 → 今天
            day = (date(2026, 11, 28) + timedelta(days=i)).isoformat()
            ML.record_from_schedule(db, day, causal_day_items(day))
        week = ML.rolling_week(db, today)
        self.assertLessEqual(len(week["days"]), 7)
        self.assertNotIn("2026-11-28", week["days"])  # 窗口外
        self.assertIn(today, week["days"])
        self.assertTrue(all(e["day"] in week["days"] for e in week["entries"]))


class SummaryTest(unittest.TestCase):
    def _week(self, db, today="2026-12-06", days=7):
        end = date.fromisoformat(today)
        for i in range(days):
            day = (end - timedelta(days=days - 1 - i)).isoformat()
            ML.record_from_schedule(db, day, causal_day_items(day))

    def test_summary_text_stats(self):
        db = FakeDB()
        self._week(db)
        week = ML.rolling_week(db, "2026-12-06")
        text = ML.weekly_summary_text(week["entries"])
        self.assertIn("早饭", text)
        self.assertIn("午饭", text)
        self.assertIn("晚饭", text)
        self.assertIn("外食", text)  # 食堂/朋友聚餐 → 外食
        self.assertTrue(text.endswith("。"))
        # 「7点半」别写成「7点点半」
        self.assertNotIn("点点半", text)

    def test_slot_words_not_counted_as_taste(self):
        # 纯餐词记录（吃了早饭/食堂吃午饭）不该数出「饭」这种假口味
        items = [
            {"start": "07:30", "end": "08:00", "activity": "吃了早饭",
             "place": "家", "category": "meal", "zone": "home"},
            {"start": "12:00", "end": "12:30", "activity": "在公司食堂吃午饭",
             "place": "公司", "category": "meal", "zone": "office"},
            {"start": "19:00", "end": "20:00", "activity": "吃了晚饭",
             "place": "家", "category": "meal", "zone": "home"},
        ]
        meals = ML.parse_meals(items, "2026-12-06")
        text = ML.weekly_summary_text(meals)
        self.assertNotIn("吃得最多", text)  # 没有真实口味词 → 不编
        # 有真实口味词时才统计（牛肉粉 → 粉）
        items[0]["activity"] = "吃了一碗牛肉粉"
        meals2 = ML.parse_meals(items, "2026-12-06")
        text2 = ML.weekly_summary_text(meals2)
        self.assertIn("粉", text2)

    def test_maybe_summarize_once_per_week(self):
        db = FakeDB()
        self._week(db, days=6)
        self.assertIsNone(ML.maybe_summarize(db, "2026-12-06"))  # 没满一周
        self._week(db, days=7)
        summary = ML.maybe_summarize(db, "2026-12-06")
        self.assertTrue(summary)
        self.assertIn("meal_summary_2026-12-06", db.kv)
        self.assertEqual(db.kv["meal_summary_last_day"], "2026-12-06")
        # 同周再问 → 不重复总结
        self.assertIsNone(ML.maybe_summarize(db, "2026-12-06"))
        # 7 天后 → 可以再次总结
        self._week(db, today="2026-12-13", days=7)
        again = ML.maybe_summarize(db, "2026-12-13")
        self.assertTrue(again)

    def test_summary_not_fabricated(self):
        # 记录里没有的口味/频次不会被编进总结
        db = FakeDB()
        self._week(db)
        week = ML.rolling_week(db, "2026-12-06")
        text = ML.weekly_summary_text(week["entries"])
        self.assertNotIn("火锅", text)  # 记录里没有火锅


class RetrievalTest(unittest.TestCase):
    def _db_with_history(self):
        db = FakeDB()
        today = "2026-12-06"
        end = date.fromisoformat(today)
        for i in range(7):
            day = (end - timedelta(days=6 - i)).isoformat()
            ML.record_from_schedule(db, day, causal_day_items(day))
        ML.maybe_summarize(db, today)
        return db

    def test_meal_question_gets_details_and_summary(self):
        db = self._db_with_history()
        line = ML.meal_memory_context(db, "你中午吃的啥呀", "2026-12-06")
        self.assertIn("三餐记忆", line)
        self.assertIn("昨天", line)          # 近几天明细
        self.assertIn("周总结", line)         # 更早的总结
        self.assertIn("食堂", line)

    def test_non_meal_question_empty(self):
        db = self._db_with_history()
        self.assertEqual(ML.meal_memory_context(db, "你在干嘛呢", "2026-12-06"), "")
        self.assertEqual(ML.meal_memory_context(db, "", "2026-12-06"), "")

    def test_no_records_honest(self):
        db = FakeDB()
        line = ML.meal_memory_context(db, "你吃了吗", "2026-12-06")
        self.assertIn("记不太清", line)
        self.assertIn("别编", line)

    def test_is_meal_question(self):
        for t in ("你吃了吗", "早上吃的什么", "中午吃的啥", "晚饭吃了吗", "这周吃的啥"):
            self.assertTrue(ML.is_meal_question(t), t)
        for t in ("你在干嘛", "天气真好", ""):
            self.assertFalse(ML.is_meal_question(t), t)


class HookWiringTest(unittest.TestCase):
    def test_human_state_wired(self):
        with open(os.path.join(ROOT, "amo_core/human_state.py"),
                  encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn("record_from_schedule", src)
        self.assertIn("maybe_summarize", src)
        self.assertIn("一周三餐总结", src)  # 写长期记忆的标题

    def test_context_wired(self):
        with open(os.path.join(ROOT, "amo_core/context.py"),
                  encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn("meal_memory_context", src)
        self.assertIn("_meal_mem_line", src)


if __name__ == "__main__":
    unittest.main()