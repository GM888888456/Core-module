# -*- coding: utf-8 -*-
"""夸/凶/关心要真的进心相（2026-12-01 用户口径：夸了半天心相不动）。"""
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _stub_astrbot():
    """桩 astrbot：真实包可导入就不动（同 test_action_consent）。"""
    try:
        import astrbot  # noqa: F401
        return
    except Exception:
        pass

    class StubModule(types.ModuleType):
        def __getattr__(self, name):
            if name.startswith("__"):
                raise AttributeError(name)
            if name == "logger":
                import logging
                obj = logging.getLogger("amo_stub")
            else:
                obj = type(name, (), {})
            setattr(self, name, obj)
            return obj

    class Finder:
        def find_module(self, fullname, path=None):
            if fullname == "astrbot" or fullname.startswith("astrbot."):
                if fullname not in sys.modules:
                    return self
            return None

        def load_module(self, fullname):
            if fullname in sys.modules:
                return sys.modules[fullname]
            mod = StubModule(fullname)
            mod.__path__ = []
            sys.modules[fullname] = mod
            return mod

    sys.meta_path.insert(0, Finder())


_stub_astrbot()

from amo_core import human_state as HS  # noqa: E402


class Stub(HS.HumanState):
    def __init__(self):
        pass


def test_praise_is_an_event():
    stub = Stub()
    assert stub.affect_event("你真好看") == "被夸"
    assert stub.affect_event("怎么这么可爱啊") == "被夸"
    assert stub.affect_event("我越来越喜欢你了") == "被夸"


def test_negated_praise_is_not_an_event():
    stub = Stub()
    assert stub.affect_event("你不可爱") == ""
    # 2026-12-06 mining wiring：「没什么好说的」落 sentiment_tiers 冷淡档 →
    # 被冷落（旧行为无关键词命中 → ""；冷淡/敷衍现在独立成档，轻扣靠累积）
    assert stub.affect_event("今天没什么好说的") == "被冷落"


def test_sentiment_tier_wiring():
    """sentiment_tiers 接进 affect_event：分档/自述排除/客套归零。"""
    stub = Stub()
    # 自述状态不进她的情绪账（旧表会把「烦死」误判成被凶）
    assert stub.affect_event("我今天好烦") == ""
    assert stub.affect_event("今天累死了") == ""
    # 辱骂三档都映射被凶
    assert stub.affect_event("滚蛋") == "被凶"     # severe
    assert stub.affect_event("你傻的") == "被凶"   # moderate
    # 冷淡/敷衍独立档 → 被冷落（事件表里现成，之前没人触发）
    assert stub.affect_event("随便你") == "被冷落"
    assert stub.affect_event("嗯") == "被冷落"
    # 客套整句归零
    assert stub.affect_event("你好") == ""
    assert stub.affect_event("好的") == ""
    # 否定语境夸奖不算
    assert stub.affect_event("不喜欢") == ""


def test_scold_and_care_and_clingy():
    stub = Stub()
    assert stub.affect_event("滚") == "被凶"
    assert stub.affect_event("你有病吧") == "被凶"
    assert stub.affect_event("吃饭了吗") == "被关心"
    assert stub.affect_event("早点睡别熬夜") == "被关心"
    assert stub.affect_event("抱抱") == "撒娇"
    assert stub.affect_event("想你") == "撒娇"


def test_plain_chat_is_none():
    stub = Stub()
    assert stub.affect_event("今天天气还行") == ""
