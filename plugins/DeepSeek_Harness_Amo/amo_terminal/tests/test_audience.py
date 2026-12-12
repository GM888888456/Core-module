# -*- coding: utf-8 -*-
"""群聊听众闸门（A001–A007 底座）：硬信号判 to_me，其余算气氛。

纯逻辑，宿主机与容器都能跑：
    python -m pytest tests/test_audience.py -q
"""

from __future__ import annotations

import importlib.util
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

NAMES = ["阿墨", "小墨", "Amo"]


def load():
    path = os.path.join(ROOT, "amo_core", "audience.py")
    spec = importlib.util.spec_from_file_location("amo_audience", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


A = load()


class HardSignalTest(unittest.TestCase):
    def test_mention_wins(self):
        row = A.judge("你们看这个", mentions_me=True)
        self.assertEqual(row["verdict"], A.TO_ME)
        self.assertGreaterEqual(row["score"], 0.9)

    def test_reply_to_her_wins(self):
        self.assertEqual(A.judge("嗯？", replies_to_me=True)["verdict"], A.TO_ME)

    def test_name_call(self):
        self.assertEqual(A.judge("阿墨你觉得呢", names=NAMES)["verdict"], A.TO_ME)

    def test_single_char_name_is_ignored(self):
        # 单字名字太容易撞车，不判
        self.assertEqual(A.judge("墨水没了", names=["墨"])["verdict"], A.AMBIENT)


class OthersTest(unittest.TestCase):
    def test_at_someone_else(self):
        row = A.judge("@小叽 你吃了吗", targets_other=True)
        self.assertEqual(row["verdict"], A.NOT_FOR_ME)
        self.assertEqual(A.should_call_llm(row["verdict"]), False)

    def test_mention_beats_other_target(self):
        row = A.judge("@小叽 阿墨也来", targets_other=True, names=NAMES)
        self.assertEqual(row["verdict"], A.TO_ME)


class AmbientTest(unittest.TestCase):
    def test_plain_chatter(self):
        self.assertEqual(A.judge("今天好热啊")["verdict"], A.AMBIENT)

    def test_unaddressed_question_is_ambient(self):
        row = A.judge("谁去吃饭？")
        self.assertEqual(row["verdict"], A.AMBIENT)
        self.assertEqual(row["score"], 0.5)

    def test_laughter(self):
        self.assertEqual(A.judge("哈哈哈哈", is_laughter=True)["verdict"], A.AMBIENT)

    def test_empty(self):
        self.assertEqual(A.judge("")["verdict"], A.AMBIENT)


class PolicyTest(unittest.TestCase):
    def test_agent_decides_keeps_ambient(self):
        # 现网口径：气氛消息也进主模型，由她自己决定说不说
        self.assertTrue(A.should_call_llm(A.AMBIENT, ambient=True))
        self.assertTrue(A.should_call_llm(A.TO_ME, ambient=False))

    def test_token_saving_mode(self):
        self.assertFalse(A.should_call_llm(A.AMBIENT, ambient=False))
        self.assertFalse(A.should_call_llm(A.NOT_FOR_ME, ambient=True))

    def test_summarise(self):
        rows = [{"verdict": A.TO_ME}, {"verdict": A.AMBIENT},
                {"verdict": A.AMBIENT}, {"verdict": A.NOT_FOR_ME}]
        self.assertEqual(A.summarise(rows), {"to_me": 1, "ambient": 2, "not_for_me": 1})

    def test_question_detection(self):
        for text in ("吃了吗", "你在干嘛？", "几点回来呢"):
            self.assertTrue(A.is_question(text), text)
        for text in ("吃了", "今天很热", "我先睡了"):
            self.assertFalse(A.is_question(text), text)


if __name__ == "__main__":
    unittest.main()
