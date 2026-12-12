# -*- coding: utf-8 -*-
"""LLM 守卫回归测试：错误响应绝不进聊天，但正常文本提到错误词不能被误杀。"""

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


LG = load("amo_llm_guard", "amo_core/llm_guard.py")


class TrueErrorTest(unittest.TestCase):
    def test_exception_object(self):
        self.assertTrue(LG.is_llm_error_response(RuntimeError("connection reset")))

    def test_structured_error_dict(self):
        self.assertTrue(LG.is_llm_error_response({"error": {"message": "bad gateway"}}))
        self.assertTrue(LG.is_llm_error_response({"role": "err", "text": "x"}))
        self.assertTrue(LG.is_llm_error_response({"status": 500, "message": "boom"}))

    def test_error_payload_text(self):
        for text in (
            "Error code: 502",
            "status: 500",
            "502 Bad Gateway",
            "HTTP 503 Service Unavailable",
            "All chat models failed",
            "APIConnectionError: connection reset",
            '{"error": {"message": "rate limit exceeded"}}',
            "provider error: upstream connect error",
        ):
            self.assertTrue(LG.is_llm_error_response(text), text)


class FalsePositiveTest(unittest.TestCase):
    def test_normal_text_mentioning_errors(self):
        for text in (
            "the request failed because the server was busy, but we fixed it later",
            "provider error is mentioned in the article",
            "HTTP 500 is discussed here in the paper",
            "他说 502 那天网不好，后来换了路由器",
            "我今天看到一篇讲 status code 500 的文章",
            "你上次问的 provider error 我查了，是网关的问题",
            "500 是我生日，不是报错",
            "今天好累，想早点睡。",
        ):
            self.assertFalse(LG.is_llm_error_response(text), text)

    def test_action_leak_still_blocked(self):
        self.assertTrue(LG.is_llm_error_response("半信半疑（真的假的）"))
        self.assertTrue(LG.is_llm_error_response("【接话动作】"))
        self.assertFalse(LG.is_llm_error_response("我有点半信半疑，你确定？"))


if __name__ == "__main__":
    unittest.main()
