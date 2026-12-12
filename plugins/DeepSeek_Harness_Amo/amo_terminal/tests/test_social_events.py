# -*- coding: utf-8 -*-
"""社会事件同步：只收出门的社交安排、幂等 id、按时间分 done/planned。

    python -m pytest tests/test_social_events.py -q
"""

from __future__ import annotations

import importlib.util
import os
import sys
import unittest
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def load():
    path = os.path.join(ROOT, "amo_core", "social_events.py")
    spec = importlib.util.spec_from_file_location("amo_social_events", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


SE = load()
DAY = "2026-12-03"


def ts(text):
    return datetime.strptime(text, "%Y-%m-%d %H:%M").timestamp()


def item(start, activity, category="play", zone="restaurant", place="观山湖的酒楼"):
    return {"start": start, "end": start, "activity": activity,
            "category": category, "zone": zone, "place": place}


class CollectTest(unittest.TestCase):
    def setUp(self):
        self.schedule = {
            DAY: [
                item("00:00", "睡觉", category="sleep", zone="home"),
                item("09:00", "开高管例会", category="work", zone="office"),
                item("08:00", "出门去集团总部", category="commute", zone="road"),
                item("07:00", "在家吃早饭", category="meal", zone="home"),
                item("19:00", "老周开车带她去观山湖的酒楼", category="meal", zone="restaurant"),
                item("15:00", "逛商场，试了两件大衣", category="play", zone="mall", place="观山湖"),
            ],
        }

    def test_only_out_of_home(self):
        rows = SE.collect_events(self.schedule, [DAY], now=ts("2026-12-03 23:00"))
        titles = [row["title"] for row in rows]
        self.assertEqual(len(rows), 2)
        self.assertIn("老周开车带她去观山湖的酒楼", titles)
        self.assertIn("逛商场，试了两件大衣", titles)
        for bad in ("睡觉", "开高管例会", "出门去集团总部", "在家吃早饭"):
            self.assertNotIn(bad, titles)

    def test_idempotent_ids(self):
        one = SE.collect_events(self.schedule, [DAY], now=0)
        two = SE.collect_events(self.schedule, [DAY], now=0)
        self.assertEqual([r["event_id"] for r in one], [r["event_id"] for r in two])
        self.assertEqual(one[0]["event_id"], "S-2026-12-03-1900")

    def test_done_and_planned(self):
        rows = SE.collect_events(self.schedule, [DAY], now=ts("2026-12-03 20:00"))
        by_start = {row["metadata"]["start"]: row["status"] for row in rows}
        self.assertEqual(by_start["19:00"], "done")
        self.assertEqual(by_start["15:00"], "done")
        rows = SE.collect_events(self.schedule, [DAY], now=ts("2026-12-03 12:00"))
        by_start = {row["metadata"]["start"]: row["status"] for row in rows}
        self.assertEqual(by_start["19:00"], "planned")
        self.assertEqual(by_start["15:00"], "planned")

    def test_bad_start_is_skipped(self):
        schedule = {DAY: [item("", "去酒楼吃饭"), item("25:99", "去酒楼吃饭")]}
        self.assertEqual(SE.collect_events(schedule, [DAY], now=0), [])


class DaysTest(unittest.TestCase):
    def test_window_is_yesterday_today_tomorrow(self):
        schedule = {"2026-12-02": [], "2026-12-03": [], "2026-12-04": [], "2026-12-09": []}
        days = SE.days_for_sync(schedule, now=ts("2026-12-03 10:00"))
        self.assertEqual(days, ["2026-12-02", "2026-12-03", "2026-12-04"])

    def test_empty_schedule(self):
        self.assertEqual(SE.days_for_sync({}, now=ts("2026-12-03 10:00")), [])


if __name__ == "__main__":
    unittest.main()
