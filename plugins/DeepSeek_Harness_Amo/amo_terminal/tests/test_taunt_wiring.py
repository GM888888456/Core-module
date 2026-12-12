# -*- coding: utf-8 -*-
"""反击授权接线回归测试（2026-12-03）。

背景：``hostility.assess()`` 一直在跑、``amo_force_reply`` 也一直在置位，
但 ``build_hint()`` 只写在 ``_dynamic_context`` 的 parts 里，落的是 task 层
（配额 400 token，audit 常年 ``task=398/400 trimmed=task``）——判定链通了，
**授权被预算丢掉了**。表现就是「知道被骂，却不像被骂的人」。

守住四件事：
1. 授权真的进真实请求路径（``on_llm_request``），不再只靠会被裁掉的动态上下文；
2. 动态上下文里不再留第二份 ``build_hint`` 调用（一处规则一处写）；
3. 反击和告状分开：2 级不告状，3 级告状，同一人 10 分钟内第 3 次升级告状；
4. 预算确实会丢掉落在 task 层的【这轮可以凶】——这条是病根的证据，改回去会红。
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


HOST = load("amo_hostility_under_test", "amo_core/hostility.py")
BUDGET = load("amo_context_budget_under_test", "amo_core/context_budget.py")


def _func_source(source, header, next_headers):
    start = source.index(header)
    end = len(source)
    for nxt in next_headers:
        pos = source.find(nxt, start + len(header))
        if pos != -1:
            end = min(end, pos)
    return source[start:end]


class BuildHintTest(unittest.TestCase):
    def test_levels_all_produce_authorization(self):
        for level, kind in ((1, "嘴贫"), (2, "辱骂"), (3, "黄腔"), (2, "贬低他")):
            hint = HOST.build_hint({"level": level, "kind": kind}, True)
            self.assertIn("可以凶", hint, (level, kind))
            self.assertIn("「", hint)          # 带一句示范，但不许长篇
        self.assertTrue(HOST.build_hint({"level": 1, "kind": "他闹你"}, True))

    def test_level_zero_is_silent(self):
        self.assertEqual(HOST.build_hint({"level": 0, "kind": ""}, True), "")
        self.assertEqual(HOST.build_hint(None, True), "")


class WiringTest(unittest.TestCase):
    def test_real_request_path_injects_hint(self):
        main = read("main.py")
        body = _func_source(main, "async def on_llm_request",
                            ("\n    async def ", "\n    def ", "\n    @"))
        self.assertIn("amo_taunt", body, "on_llm_request 里没读 amo_taunt")
        self.assertIn("build_hint", body, "on_llm_request 里没调 build_hint——授权又断了")

    def test_dynamic_context_has_no_second_copy(self):
        ctx = read("amo_core/context.py")
        self.assertNotIn("hostility import build_hint", ctx,
                         "动态上下文里别再放一份（会被 task 层预算裁掉）")

    def test_report_is_split_from_counter_attack(self):
        main = read("main.py")
        self.assertIn("_report_now", main)
        self.assertIn("_streak >= 3", main)
        # 2 级不再直接告状
        self.assertNotIn('if int(_taunt.get("level") or 0) >= 3 and _can_report:', main)


class BudgetTest(unittest.TestCase):
    def test_task_layer_drops_taunt_hint(self):
        """病根：落 task 层的【这轮可以凶】会被裁掉，所以不能再走这条路。"""
        hint = HOST.build_hint({"level": 2, "kind": "辱骂"}, True).strip()
        budget = BUDGET.ContextBudget(BUDGET.MAX_CONTEXT_TOKENS)
        filler = "【关系网】" + "关系" * 130           # 先把 task 配额吃满
        kept, audit = budget.fit([filler, hint],
                                 allow_layers=("core", "state", "memory",
                                               "task", "dialogue", "tools"))
        self.assertNotIn(hint, kept, audit)
        self.assertIn("task", audit)
        self.assertEqual(BUDGET.ContextBudget.layer_of(hint), "task")


if __name__ == "__main__":
    unittest.main()
