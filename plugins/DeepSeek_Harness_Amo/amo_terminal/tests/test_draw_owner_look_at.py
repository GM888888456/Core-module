# -*- coding: utf-8 -*-
"""画图触发口径回归：群聊谁喊都拍 / 私聊仍受限、「看看X」= 要照片。

锁的是 2026-12-04 生产热修（draw_engine.py）的两块：
- ``LOOK_AT_SELF`` / ``LOOK_AT_SKIP`` / ``LOOK_AT_RE`` 与 ``DrawEngine._look_at``：
  「看看腿 / 看看手 / 看看新发型 / 让我看看你的锁骨」是在要她的照片；
  「看看你 / 看看这个 / 看看天气 / 看看手机 / 看看照片」不算（代词/疑问/内容词）。
- ``DrawEngine.is_owner``：群聊直接放行（用户口径「群聊不做限制，都能触发」）；
  私聊仍按 draw_owner_ids > 管理员 > 关系「相恋」，陌生人不拍。

引擎 import 了 astrbot，所以这套用例在容器里跑：
    docker exec DeepSeek-Amo sh -c \\
        'cd /AstrBot/data/plugins/DeepSeek_Harness_Amo_Terminal && \\
         python -m pytest tests/test_draw_owner_look_at.py -q'
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from draw_engine import LOOK_AT_SELF, DrawEngine  # noqa: E402


class FakeDB:
    def __init__(self, profile=None):
        self.profile = dict(profile or {})

    def get_profile(self, uid):
        return self.profile


class FakePlugin:
    """DrawEngine 只用到这几个接口（fake 写法参考 tests/test_behavior_judge.py）。"""

    def __init__(self, cfg=None, uid="10086", admin=False, profile=None):
        self.cfg = dict(cfg or {})
        self.uid = uid
        self.admin = admin
        self.db = FakeDB(profile)

    def cfg_str(self, key, default=""):
        return str(self.cfg.get(key, default))

    def _canonical_uid(self, event):
        return self.uid

    def _is_admin(self, event):
        return self.admin


class FakeEvent:
    def __init__(self, private=False):
        self._private = private

    def is_private_chat(self):
        return self._private


class BrokenEvent:
    """平台适配层没有 is_private_chat() 时不能炸：按非群聊（受限）处理。"""

    def is_private_chat(self):
        raise RuntimeError("no such attr")


def _engine(cfg=None, uid="10086", admin=False, profile=None):
    return DrawEngine(FakePlugin(cfg=cfg, uid=uid, admin=admin, profile=profile))


# ---------- 「看看X」= 要照片 ----------

def test_look_at_positive_examples():
    for text in ("看看腿", "看看手", "看看新发型", "让我看看你的锁骨"):
        assert DrawEngine._look_at(text), "「%s」应该识别成要照片" % text


def test_look_at_returns_the_object():
    assert DrawEngine._look_at("看看腿") == "腿"
    assert DrawEngine._look_at("看看手") == "手"
    assert DrawEngine._look_at("看看新发型") == "发型"
    assert DrawEngine._look_at("让我看看你的锁骨") == "锁骨"
    assert DrawEngine._look_at("给我看看你的手") == "手"


def test_look_at_negative_pronoun_question_content():
    for text in ("看看你", "看看这个", "看看天气", "看看手机", "看看照片"):
        assert DrawEngine._look_at(text) == "", "「%s」不是在要照片" % text


def test_look_at_empty_and_unrelated():
    for text in ("", "   ", None, "今天天气不错", "在干嘛呢", "吃了吗"):
        assert DrawEngine._look_at(text) == "", repr(text)


def test_look_at_self_objects_are_her_own_body_outfit():
    # decide() 里靠 LOOK_AT_SELF 把「看看腿」判成自拍；「看看猫」是他拍
    assert "腿" in LOOK_AT_SELF
    assert "发型" in LOOK_AT_SELF
    assert "猫" not in LOOK_AT_SELF


# ---------- is_owner：群聊放行 / 私聊受限 ----------

def test_owner_group_allows_stranger():
    assert _engine().is_owner(FakeEvent(private=False)) is True


def test_owner_group_ignores_owner_whitelist():
    # 群里谁喊都拍：draw_owner_ids 名单只约束私聊
    engine = _engine(cfg={"draw_owner_ids": "999"})
    assert engine.is_owner(FakeEvent(private=False)) is True


def test_owner_private_stranger_denied():
    assert _engine().is_owner(FakeEvent(private=True)) is False


def test_owner_private_whitelist():
    assert _engine(cfg={"draw_owner_ids": "10086, 2"}).is_owner(FakeEvent(private=True)) is True
    assert _engine(cfg={"draw_owner_ids": "999"}).is_owner(FakeEvent(private=True)) is False


def test_owner_private_admin_allowed():
    assert _engine(admin=True).is_owner(FakeEvent(private=True)) is True


def test_owner_private_lover_allowed():
    assert _engine(profile={"relation": "相恋"}).is_owner(FakeEvent(private=True)) is True
    assert _engine(profile={"relation": "朋友"}).is_owner(FakeEvent(private=True)) is False


def test_owner_missing_private_chat_api_does_not_crash():
    # 群里拿不到 is_private_chat() 时退回旧的受限判断：管理员放行、陌生人拒绝
    assert _engine(admin=True).is_owner(BrokenEvent()) is True
    assert _engine().is_owner(BrokenEvent()) is False
