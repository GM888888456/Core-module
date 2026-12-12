# -*- coding: utf-8 -*-
"""照片同意闸＋Amo 知晓层（2026-12-06 bug⑤）。

用户原话：「拍照要经过她同意才进入流程啊？而不是她还没同意就进入流程
她自己不知道。」「Amo 和 LLM 你不会把 LLM 当主体了吧？Amo 是主体啊？」

bug⑤ 根因：照片/自拍经由画图引擎自动触发、承诺自动兑现等路径直接进入
生成＋发送流程——图先发了，她（大脑）要么不知道、要么根本没同意过；
自我叙事里的「你刚答应给他拍一张」也是系统替她写的（旧 context.py 口径）。

主体分工（写死在代码里，防后人再把 LLM 当主体）：
- Amo（Terminal/状态层）＝主体：持状态、decide、consent、知晓。
  · 拍不拍照由 Amo 的状态层决定（状态闸 photo_gate.py，agent10）；
  · 同意记在本模块的账本里——账本在 Amo 的 db 里，不在 LLM 的文本里；
  · 「我拍了/我发了」由 note_action 写进她的自我叙事（image_share_note）。
- LLM ＝语言工具：只生成文本。
  · 它文本里的「我给你拍/我换好了」只是候选话术；算不算数，由 Amo 的
    状态层（状态闸＋本账本）决定，事后 Amo 必须「知晓」。
  · 把 LLM 的工具调用/文本直接当成她的同意＝把工具当主体，bug⑤ 的根因。

本模块干三件事（对应 bug⑤ 的三条修法）：
1. 同意账本 register_consent / consent_held / consent_blocked：
   她没同意，不进生成/发送流程；
2. Amo 知晓 note_action：动作进她的自我叙事（image_share_note，
   main.py 上下文注入「【你刚才的动作】」），不是无感发出；
3. 组合闸 photo_flow_gate：与 agent10 的状态闸（photo_gate.py）协同，
   同意＋状态都过才发。

主体性审计矩阵（2026-12-06 agency-consent，照片之外的动作类型）：
原则只有一条——**Amo＝主体（持状态/decide/consent/知晓），LLM＝语言工具**。
每类动作问三件事：谁 mediate（Amo 的状态层）、谁 consent（她的账本/意愿）、
她知不知道（动作进不进她的自我叙事/记忆）。
- 照片/自拍：本模块＋photo_gate＋draw_engine（bug⑤ 已修）。
- ① 主动消息/发起话题（ticker._maybe_proactive）：Amo 硬边界＋P4 统一裁决
  mediate；decide_proactive 的 send 只是候选，发送前
  _proactive_send_recheck 由 Amo 状态层复核（睡下/他说话/欠回复/静默→作废）；
  知晓走 record_action＋social_pending＋上下文「【你主动发起】」。
- ② 日程/计划变更：私聊路径 _maybe_user_move 由 Amo 掂量意愿（心情闸）
  ＋答应与否都写记忆；兜底路径 _apply_user_schedule_change 只认主人/恋人
  的话（schedule_change.sender_scope_ok），改完写知晓记忆——日程是她的
  状态，不能无感改、不能群里外人一句话就改。
- ③ 记忆写入/修订：全部经 Amo 的 _write_memory_checked（_mem_prepare 闸）
  或 Amo 的情景/知识管线；LLM 无直写记忆的工具，删除仅管理员
  （/amo forget、面板），知识修订有 protection_guard。记忆＝Amo 自己的
  账本，本就不需「她同意」，需要的是「写在 Amo 名下」——成立。
- ④ 换装/承诺兑现：_settle_outfit_reply（LLM 文本只是话源，Amo 核
  私聊/在家/本轮请求才真换）、_fulfill_outfit_pending（兑现「回家换」
  ＋知晓行注入）、_run_due_promises（状态闸＋同意登记＋note_action）
  都已由 Amo mediate；承诺账本在她名下＝她的同意记录。
新增动作类型时照此三问审计，别再让 LLM 文本/工具调用直接变事实。
"""

from __future__ import annotations

import time

#: 同意账本在 db.kv 里的键：{umo: {"ts":…, "source":…, "text":…}}
CONSENT_KEY = "photo_consent_v1"

#: 同意时效（秒）：她同意拍一张，只对这一段会话窗口有效；
#: 不让昨天的「同意」永远放行今天的自动发送。
CONSENT_TTL_SECONDS = 1800

#: 同意来源——只认 Amo 的决策点，LLM 文本本身不是来源：
SOURCE_USER_ASKED = "user_asked"        # 他要照片，她的状态层放行（工具主体/画图判定）
SOURCE_PROMISE = "promise_fulfill"      # 兑现她自己记下的承诺（承诺账本＝她的同意账本）
SOURCE_AUTONOMOUS = "autonomous_share"  # 她的自主决定（主动分享）
SOURCE_AVATAR = "avatar"                # 她自己换头像（含预览图发送）


def _store(plugin):
    """同意账本：存在 Amo 自己的 kv 里（她是持有人，不存 LLM 上下文）。"""
    try:
        data = plugin.db.kv_get(CONSENT_KEY, {}) or {}
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def register_consent(plugin, umo, source, text="", now=None):
    """Amo 同意：往她的账本记一条。

    只在 Amo 的决策点调用（工具主体 / 画图判定 / 承诺兑现 / 主动分享）；
    不要因为 LLM 文本里说了「我给你拍」就调——那是候选话术，不是同意。
    """
    key = str(umo or "")
    if not key:
        return None
    ts = float(now if now is not None else time.time())
    data = _store(plugin)
    data[key] = {"ts": ts, "source": str(source or ""), "text": str(text or "")[:80]}
    try:
        plugin.db.kv_set(CONSENT_KEY, data)
    except Exception:
        return None
    return data[key]


def consent_held(plugin, umo, now=None, max_age=CONSENT_TTL_SECONDS):
    """她的同意在不在账本里、有没有过期。"""
    rec = _store(plugin).get(str(umo or ""))
    if not isinstance(rec, dict):
        return False
    ts = float(rec.get("ts") or 0)
    if not ts:
        return False
    now = float(now if now is not None else time.time())
    return (now - ts) <= max_age


def consent_blocked(plugin, umo, now=None, max_age=CONSENT_TTL_SECONDS):
    """没同意返回原因（不进流程）；同意过返回空串。"""
    if consent_held(plugin, umo, now=now, max_age=max_age):
        return ""
    return "照片没经过她同意（账本里没有同意记录）"


def note_action(plugin, umo, text, now=None):
    """Amo 知晓「我拍了/我发了」：把动作写进她的自我叙事。

    image_share_note 是 main.py 上下文注入「【你刚才的动作】…」的入口：
    写过之后，她下一轮就知道自己刚发过照片，不会「大脑不知道图发出去了」。
    """
    key = str(umo or "")
    if not key:
        return False
    ts = float(now if now is not None else time.time())
    try:
        plugin.db.kv_set("image_share_note", {"ts": ts, "text": str(text or "")[:80]})
        return True
    except Exception:
        return False


def photo_flow_gate(plugin, umo, *, sleeping=None, activity_text="",
                    reply_text="", message_text="", now=None):
    """同意＋状态双闸（与 agent10 的 photo_gate 协同）：都过才发。

    返回原因串；空串＝放行。顺序：先状态闸（她睡下了，同意也没有意义），
    再同意闸（没同意不进流程）。
    """
    try:
        from .photo_gate import sleep_photo_blocked, reply_sleep_blocked
    except ImportError:  # pragma: no cover
        from photo_gate import sleep_photo_blocked, reply_sleep_blocked  # type: ignore
    if sleeping is None:
        getter = getattr(plugin, "_sleeping_now", None)
        try:
            sleeping = bool(getter()) if callable(getter) else False
        except Exception:
            sleeping = False
    why = sleep_photo_blocked(message_text, sleeping=bool(sleeping),
                              activity_text=activity_text)
    if why:
        return "状态闸：%s" % why
    why = reply_sleep_blocked(reply_text)
    if why:
        return "状态闸：%s" % why
    return consent_blocked(plugin, umo, now=now)


__all__ = [
    "CONSENT_KEY", "CONSENT_TTL_SECONDS",
    "SOURCE_USER_ASKED", "SOURCE_PROMISE", "SOURCE_AUTONOMOUS", "SOURCE_AVATAR",
    "register_consent", "consent_held", "consent_blocked",
    "note_action", "photo_flow_gate",
]