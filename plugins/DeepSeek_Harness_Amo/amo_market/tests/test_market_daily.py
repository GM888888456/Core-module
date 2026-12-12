# -*- coding: utf-8 -*-
"""Market 插件 · 每日盘面确定性单测（daily.state_for）。

口径（daily.py docstring）：同一个日期只有一种盘面（确定性随机），
聊天、面板、账号本看到的价格一致——本套件钉死这个不变量。

运行方式（两种皆可，68 用例全过已验证）：
1. 插件容器内（有 astrbot）：插件根目录 ``python -m pytest -q tests/``；
2. 无 astrbot 环境：``cd tests && python -m pytest -q .``
   （根目录直跑会触发插件 __init__→main→astrbot 导入，与 Terminal 等插件一致）。
"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import daily  # noqa: E402

DAYS_30 = ["2026-12-%02d" % d for d in range(1, 31)]


class StateForTest(unittest.TestCase):
    def test_same_day_is_stable(self):
        first = daily.state_for("2026-12-06")
        second = daily.state_for("2026-12-06")
        self.assertEqual(first, second)
        self.assertEqual(json.dumps(first, sort_keys=True),
                         json.dumps(second, sort_keys=True))

    def test_structure_contract(self):
        state = daily.state_for("2026-12-06")
        self.assertEqual(state["day"], "2026-12-06")
        self.assertIn(state["weather"], [w[0] for w in daily.WEATHERS])
        self.assertTrue(state["note"])
        self.assertEqual(set(state["factors"]), set(daily.KIND_SENSITIVE))
        self.assertIsInstance(state["soldout"], dict)
        self.assertIsInstance(state["discount"], dict)

    def test_factors_in_plausible_band(self):
        state = daily.state_for("2026-12-06")
        for kind, factor in state["factors"].items():
            self.assertGreater(factor, 0.8, kind)
            self.assertLess(factor, 1.3, kind)

    def test_different_days_give_different_boards(self):
        states = [daily.state_for(day) for day in DAYS_30]
        weathers = {s["weather"] for s in states}
        self.assertGreater(len(weathers), 1, "30 天至少出现两种天气")
        boards = {json.dumps(s, sort_keys=True) for s in states}
        self.assertGreater(len(boards), 1, "盘面随日期变化")

    def test_empty_day_does_not_crash(self):
        state = daily.state_for("")
        self.assertEqual(state["day"], "")
        self.assertIn(state["weather"], [w[0] for w in daily.WEATHERS])

    def test_sensitivity_ordering_is_design_constant(self):
        # 敏感度表本身是契约：groceries 最敏感、jewelry 最弱。
        self.assertEqual(daily.KIND_SENSITIVE["groceries"], 1.0)
        self.assertEqual(daily.KIND_SENSITIVE["drugs"], 0.2)
        self.assertEqual(daily.KIND_SENSITIVE["jewelry"], 0.1)


if __name__ == "__main__":
    unittest.main()