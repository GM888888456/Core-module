# -*- coding: utf-8 -*-
"""照片同意闸＋Amo 知晓层测试（2026-12-06 bug⑤）。

用户口径：「拍照要经过她同意才进入流程啊？而不是她还没同意就进入流程
她自己不知道。」「Amo 是主体啊？」

测三件事（对应任务三条）：
1. 同意闸拦截：她没同意，不进生成/发送流程（含 TTL 过期、按会话隔离）；
2. Amo 知晓动作：「我拍了/我发了」写进她的自我叙事（image_share_note）；
3. 与 agent10 状态闸协同：同意＋状态都过才发。
另含 draw_engine.decide 的行为测试（explicit 登记同意 / topic 无同意拦截）
与各接线点的源码级校验（沿用 test_state_photo_geo.py 的做法）。
"""

from __future__ import annotations

import importlib.util
import os
import sys
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def _stub_astrbot():
    """桩 astrbot：只补 sys.modules 里缺的子模块（同 test_state_photo_geo）。"""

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

from amo_core import consent_gate as CG  # noqa: E402
from amo_core import photo_gate as PG    # noqa: E402


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, path))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class FakeDB:
    def __init__(self, kv=None):
        self.kv = dict(kv or {})

    def kv_get(self, key, default=None):
        return self.kv.get(key, default)

    def kv_set(self, key, value):
        self.kv[key] = value

    def get_profile(self, uid):
        return {}

    def messages_by_uid(self, uid, limit):
        return []


class FakePlugin:
    """DrawEngine.decide 所需的最小 Amo 终端桩。"""

    def __init__(self, cfg=None):
        self.db = FakeDB()
        self.cfg = dict(cfg or {})
        self._last_photo_at = {}
        self.state = self._State()

    class _State:
        def current_activity(self):
            return {}

    def cfg_bool(self, key, default=False):
        return bool(self.cfg.get(key, default))

    def cfg_int(self, key, default=0):
        try:
            return int(self.cfg.get(key, default))
        except Exception:
            return default

    def cfg_float(self, key, default=0.0):
        try:
            return float(self.cfg.get(key, default))
        except Exception:
            return default

    def cfg_str(self, key, default=""):
        return str(self.cfg.get(key, default))

    def _canonical_uid(self, event):
        return "u1"

    def _is_admin(self, event):
        return True

    def _promise_photo_later(self, reply_text):
        return ""

    def _sleeping_now(self):
        return False

    def _activity_snapshot(self, umo="", max_age=None):
        return {}


class FakeEvent:
    def __init__(self, text, umo="PrivateMessageTest:u1"):
        self.message_str = text
        self.unified_msg_origin = umo
        self.message_obj = None

    def is_private_chat(self):
        return True

    def get_sender_id(self):
        return "u1"

    def get_self_id(self):
        return ""

    def is_admin(self):
        return False


# ---------------------------------------------------------------------------
# 1. 同意闸拦截
# ---------------------------------------------------------------------------

class ConsentLedgerTest(unittest.TestCase):
    def test_no_consent_blocks(self):
        p = FakePlugin()
        self.assertTrue(CG.consent_blocked(p, "umo1"))          # 有原因串
        self.assertFalse(CG.consent_held(p, "umo1"))

    def test_register_then_held(self):
        p = FakePlugin()
        CG.register_consent(p, "umo1", CG.SOURCE_USER_ASKED, "拍张照")
        self.assertTrue(CG.consent_held(p, "umo1"))
        self.assertEqual(CG.consent_blocked(p, "umo1"), "")

    def test_consent_expired_by_ttl(self):
        p = FakePlugin()
        now = 1_000_000.0
        CG.register_consent(p, "umo1", "user_asked", now=now)
        self.assertTrue(CG.consent_held(p, "umo1", now=now + 100))
        # 超过 TTL（默认 1800 秒）就失效
        self.assertFalse(CG.consent_held(p, "umo1", now=now + CG.CONSENT_TTL_SECONDS + 1))
        self.assertTrue(CG.consent_blocked(p, "umo1", now=now + CG.CONSENT_TTL_SECONDS + 1))

    def test_consent_is_per_conversation(self):
        p = FakePlugin()
        CG.register_consent(p, "umoA", "user_asked")
        self.assertTrue(CG.consent_held(p, "umoA"))
        self.assertFalse(CG.consent_held(p, "umoB"))            # 不串会话

    def test_register_needs_umo(self):
        p = FakePlugin()
        self.assertIsNone(CG.register_consent(p, "", "user_asked"))
        self.assertFalse(CG.consent_held(p, ""))


# ---------------------------------------------------------------------------
# 2. Amo 知晓动作（「我拍了/我发了」进自我叙事）
# ---------------------------------------------------------------------------

class AwarenessTest(unittest.TestCase):
    def test_note_action_writes_self_narrative(self):
        # 机制测试：note_action 把给定文本写进 image_share_note（主动分享带字幕时用）
        p = FakePlugin()
        ok = CG.note_action(p, "umo1", "任意字幕", now=123.0)
        self.assertTrue(ok)
        note = p.db.kv_get("image_share_note", {})
        self.assertEqual(note.get("ts"), 123.0)
        self.assertEqual(note.get("text"), "任意字幕")

    def test_note_action_empty_is_pure_awareness(self):
        # 2026-12-06 用户口径：直接发图的路径知晓文本传空——只记「发过图」，
        # 不塞会被她复述/解释的字幕；注入只剩「你给他发了一张照片」。
        p = FakePlugin()
        ok = CG.note_action(p, "umo1", "", now=123.0)
        self.assertTrue(ok)
        note = p.db.kv_get("image_share_note", {})
        self.assertEqual(note.get("ts"), 123.0)
        self.assertEqual(note.get("text"), "")

    def test_note_action_needs_umo(self):
        p = FakePlugin()
        self.assertFalse(CG.note_action(p, "", "x"))

    def test_injection_wording_not_assume_proactive(self):
        # main.py 注入措辞不能再写死「主动」：同意拍/兑现承诺/换头像都写这条
        with open(os.path.join(ROOT, "main.py"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn("你给他发了一张照片", src)
        self.assertNotIn("你主动给他发了一张照片", src)


# ---------------------------------------------------------------------------
# 3. 与 agent10 状态闸协同（同意＋状态都过才发）
# ---------------------------------------------------------------------------

class FlowGateTest(unittest.TestCase):
    def _gate(self, p, **kw):
        return CG.photo_flow_gate(p, "umo1", **kw)

    def test_sleeping_blocks_even_with_consent(self):
        p = FakePlugin()
        CG.register_consent(p, "umo1", "user_asked")
        why = self._gate(p, sleeping=True)
        self.assertIn("状态闸", why)

    def test_reply_sleep_words_block_even_with_consent(self):
        p = FakePlugin()
        CG.register_consent(p, "umo1", "user_asked")
        why = self._gate(p, sleeping=False, reply_text="等我睡醒午觉再说")
        self.assertIn("状态闸", why)

    def test_activity_sleep_blocks(self):
        p = FakePlugin()
        CG.register_consent(p, "umo1", "user_asked")
        why = self._gate(p, sleeping=False, activity_text="睡午觉")
        self.assertIn("状态闸", why)

    def test_no_consent_blocks_even_when_awake(self):
        p = FakePlugin()
        why = self._gate(p, sleeping=False, activity_text="在上班")
        self.assertIn("同意", why)

    def test_consent_and_state_both_pass(self):
        p = FakePlugin()
        CG.register_consent(p, "umo1", "user_asked")
        self.assertEqual(self._gate(p, sleeping=False, activity_text="在上班"), "")

    def test_insist_passes_state_gate_but_still_needs_consent(self):
        p = FakePlugin()
        # 「就拍一张」是 agent10 状态闸的放行例外，但同意闸仍然要过
        why = self._gate(p, sleeping=True, message_text="就拍一张嘛")
        self.assertIn("同意", why)
        CG.register_consent(p, "umo1", "user_asked")
        self.assertEqual(self._gate(p, sleeping=True, message_text="就拍一张嘛"), "")


# ---------------------------------------------------------------------------
# 4. draw_engine.decide 行为：explicit 登记同意 / topic 无同意拦截
# ---------------------------------------------------------------------------

class DrawEngineConsentTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.DE = load("amo_draw_engine_consent_test", "draw_engine.py")

    def _engine(self, mode):
        plugin = FakePlugin(cfg={"draw_trigger_mode": mode, "draw_enable": True})
        return self.DE.DrawEngine(plugin), plugin

    def test_explicit_registers_consent(self):
        eng, plugin = self._engine("both")
        ev = FakeEvent("发张自拍")
        try:
            eng.decide(ev, "好呀")
        except Exception:
            pass  # decide 后续分支依赖更多终端桩；同意闸在更早处，已生效
        self.assertTrue(CG.consent_held(plugin, ev.unified_msg_origin))
        rec = plugin.db.kv_get(CG.CONSENT_KEY, {}).get(ev.unified_msg_origin, {})
        self.assertEqual(rec.get("source"), "user_asked")

    def test_topic_without_consent_skipped(self):
        eng, plugin = self._engine("topic")
        ev = FakeEvent("在干嘛")
        plan = eng.decide(ev, "在宿舍呢")
        self.assertIsNone(plan)
        # 被同意闸拦下（而不是没命中触发词）
        skip_log = getattr(eng, "_skip_log", {})
        self.assertIn("照片没经过她同意（话题触发无同意记录）", skip_log)
        self.assertFalse(CG.consent_held(plugin, ev.unified_msg_origin))

    def test_topic_with_consent_not_blocked_by_gate(self):
        eng, plugin = self._engine("topic")
        CG.register_consent(plugin, "PrivateMessageTest:u1", "user_asked")
        ev = FakeEvent("在干嘛")
        try:
            eng.decide(ev, "在宿舍呢")
        except Exception:
            pass
        # 同意闸不再拦：跳过原因里不会出现「没经过她同意」
        skip_log = getattr(eng, "_skip_log", {})
        self.assertFalse(any("没经过她同意" in r for r in skip_log))


# ---------------------------------------------------------------------------
# 5. 各接线点源码级校验（mixin 太重，沿用 agent10 的源码校验做法）
# ---------------------------------------------------------------------------

def _src(path):
    with open(os.path.join(ROOT, path), encoding="utf-8") as fh:
        return fh.read()


class WiringTest(unittest.TestCase):
    def test_take_photo_tool_registers_consent_and_knows(self):
        src = _src("main.py")
        self.assertIn("register_consent", src)                 # 工具主体登记同意
        self.assertIn('"user_asked"', src)
        self.assertIn("note_action", src)                      # Amo 知晓「我发了」

    def test_sender_has_consent_fallback(self):
        src = _src("amo_core/media.py")
        self.assertIn("发图被同意闸拦下", src)                  # 发送端兜底
        self.assertIn("consent_blocked", src)
        self.assertIn("register_consent", src)                 # 主动分享登记同意

    def test_draw_engine_wired(self):
        src = _src("draw_engine.py")
        self.assertIn("照片没经过她同意（话题触发无同意记录）", src)
        self.assertIn("她睡下了，图不发了（状态闸复核）", src)
        self.assertIn("_know_sent", src)                       # 发完让她知晓

    def test_promise_fulfillment_wired(self):
        src = _src("amo_core/vitals.py")
        self.assertIn("补拍照片跳过", src)                     # 状态闸
        self.assertIn("promise_fulfill", src)                  # 同意续登记
        self.assertIn("note_action", src)                      # Amo 知晓「我发了」
        # 2026-12-06 用户口径：承诺照发送时无字幕，知晓文本传空（纯知晓，
        # 不再塞「兑现了…」这种会被复述/解释的话）
        self.assertIn('_know_action(self, umo, "")', src)

    def test_photo_sent_directly_no_meta_caption(self):
        # 2026-12-06 用户口径：发照片直接发图，不附「给你拍的」元话术
        src = _src("main.py")
        self.assertNotIn('text="给你拍的"', src)                # 不再塞元话术字幕
        self.assertIn('text="",', src)                          # amo_take_photo 直接发图
        # 直接发图路径的知晓文本传空（注入只剩「你给他发了一张照片」）
        self.assertIn('_know_action(self, umo, "")', src)

    def test_direct_send_notes_empty_not_captions(self):
        # vitals/draw_engine 发图都不带字幕，知晓文本必须为空，别 misuse 成字幕
        self.assertIn('_know_action(self, umo, "")', _src("amo_core/vitals.py"))
        self.assertIn('_know_action(self.plugin, str(umo or ""), "")',
                      _src("draw_engine.py"))

    def test_docstring_photo_text_optional(self):
        # 照片后文字可选自然文本：不强制、非元话术
        src = _src("main.py")
        self.assertIn("照片直接发图、不带「给你拍的」这类元话术", src)
        self.assertIn("可不补", src)

    def test_fabricated_promise_removed(self):
        # 她什么都没说时，不再替她编「等停了车拍给你看」（编造承诺＝绕过主体）
        src = _src("amo_core/misc.py")
        self.assertNotIn("等停了车拍给你看", src)

    def test_subject_documented(self):
        for path in ("amo_core/consent_gate.py", "amo_core/misc.py",
                     "amo_core/context.py", "draw_engine.py", "main.py"):
            src = _src(path)
            self.assertIn("主体", src, path)
            self.assertIn("语言工具", src, path)


if __name__ == "__main__":
    unittest.main()