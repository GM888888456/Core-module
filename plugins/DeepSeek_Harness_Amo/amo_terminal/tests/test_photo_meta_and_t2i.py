# -*- coding: utf-8 -*-
"""拍照元话术剥离＋文生图死代码清理单测。

    cd /data/astrbot/plugins/DeepSeek_Harness_Amo_Terminal
    python3 -m unittest tests.test_photo_meta_and_t2i -v

- 元话术（2026-12-06 用户口径：发照片就发照片）：sanitize 主流程挂
  photo_meta.strip_photo_meta，摘「给你拍的/拍好了/给你发」子句；
- 文生图死代码（2026-12-07 用户口径：只走图生图锁脸）：engine 的
  _endpoint()/generations 端点、wanx t2i 预设、providers.generate 调用方
  全部清掉或确认不可达。
"""

from __future__ import annotations

import importlib.util
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
MEDIA = os.path.join(ROOT, "amo_core", "media_image")
SAN = os.path.join(ROOT, "amo_core", "output_sanitizer")


def load(alias: str, path: str):
    spec = importlib.util.spec_from_file_location(alias, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[alias] = module
    spec.loader.exec_module(module)
    return module


PM = load("pm_photo_meta", os.path.join(SAN, "photo_meta.py"))


class PhotoMetaStripTest(unittest.TestCase):
    def test_strips_meta_clauses(self):
        text, n = PM.strip_photo_meta("今天天气不错，给你拍的")
        self.assertEqual(text, "今天天气不错")
        self.assertEqual(n, 1)
        text, _ = PM.strip_photo_meta("拍好了哦，看看")
        self.assertEqual(text, "看看")
        text, _ = PM.strip_photo_meta("给你发过去了")
        self.assertEqual(text, "")

    def test_keeps_ordinary_text(self):
        for text in ("这张是上周拍的", "我给你拍过照吗？", "拍好了告诉我"):
            out, n = PM.strip_photo_meta(text)
            self.assertEqual(n, 0, text)
            self.assertEqual(out, text)

    def test_sanitize_hook(self):
        # sanitizer 用相对导入，扁平加载会破包 → 造包上下文再加载
        import types
        pkg = types.ModuleType("oSan")
        pkg.__path__ = [SAN]
        sys.modules["oSan"] = pkg
        san = load("oSan.sanitizer", os.path.join(SAN, "sanitizer.py"))
        res = san.sanitize("今天天气不错，给你拍的")
        self.assertNotIn("给你拍的", res.text)
        self.assertIn("photo_meta_removed", res.reasons)


class T2iDeadCodeTest(unittest.TestCase):
    def test_engine_has_no_t2i_endpoint(self):
        with open(os.path.join(MEDIA, "engine.py"), "r", encoding="utf-8") as fh:
            src = fh.read()
        # 死代码按「调用点/构造点」判，不按裸字符串判（docstring/正则里
        # 提到 /images/generations 和 wanx 不算活代码）
        self.assertNotIn("self._endpoint()", src)
        self.assertNotIn('self._api_root() + "/images/generations"', src)
        # 按预设条目字面量判（注释里提到模型名不算活配置）
        self.assertNotIn('"model": "wanx2.1-t2i-turbo"', src)
        self.assertNotIn("_provider().generate", src)

    def test_providers_generate_unreachable(self):
        with open(os.path.join(MEDIA, "providers.py"), "r", encoding="utf-8") as fh:
            src = fh.read()
        # generate 还在（抽象层参考实现），但 docstring 必须标明无调用方
        self.assertIn("已无调用方", src)


if __name__ == "__main__":
    unittest.main(verbosity=2)