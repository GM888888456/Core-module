# -*- coding: utf-8 -*-
"""小心思 / 小情绪：怀疑·多心·戒心（挖矿自 astrbot_plugin_fish_heart doubt.py，2026-12-06）。

三种基于**客观行为反差**触发的怀疑风味（纯本地 0-token，不加九维负担）：
  · catch（有点怀疑/不太买账）：晚安后群里冒泡、敷衍哄、约定推脱或过期；
  · insecure（有点多心/吃小醋）：私聊等回话期间在群里连聊、高依恋遇长沉默；
  · guarded（有点戒心）：刚哄好又被凶、心结未消再遇敷衍、群友惹生气后定向防备。

设计原则（照抄上游）：
  1. 只由可证明的客观信号触发，绝不凭关键词臆测「对方在撒谎」；
  2. 语气放给角色人设（轻酸/拆台/带小刺/追问说法），只守三条底线：
     围绕真实起因不编造、不骂人威胁、对方认真解释/兑现后愿意给台阶；
  3. 生气/害怕/回避档自动退隐不打架；高怀疑（>=55）时主动开口直奔犯嘀咕的事。

数值口径：轻度 >=25 进心情标签与注入，较重 >=55；每心跳自然回落 8%
（约 6h 掉半）；起因日志保留 48h、最多 4 条（起因要比数值活得久，
防「有怀疑值却说不出来由」）。纯函数、不 import astrbot。
"""

from __future__ import annotations

import time

KIND_CATCH = "catch"          # 有点怀疑 / 拆台
KIND_INSECURE = "insecure"    # 有点多心 / 吃小醋
KIND_GUARDED = "guarded"      # 有点戒心 / 吵后防备
VALID_KINDS = (KIND_CATCH, KIND_INSECURE, KIND_GUARDED)

DOUBT_MILD_AT = 25.0          # 轻度犯嘀咕门槛
DOUBT_HIGH_AT = 55.0          # 较重怀疑门槛
DOUBT_LOG_CAP = 4             # 起因日志最多几条
DOUBT_LOG_KEEP_HOURS = 48.0   # 起因保留时长（明显长于数值淡去时间）
DOUBT_DECAY_RATE = 0.08       # 每心跳自然回落 8%（约 6h 掉半）

KIND_MOOD_CN = {
    KIND_CATCH: "有点怀疑",
    KIND_INSECURE: "有点多心",
    KIND_GUARDED: "有点戒心",
}
KIND_MOOD_HIGH_CN = {
    KIND_CATCH: "不太相信",
    KIND_INSECURE: "胡思乱想",
    KIND_GUARDED: "心存戒备",
}
# 特定铁证型起因的专属轻度心情词（晚安抓包已抓现行，不写「半信半疑」）
CODE_MOOD_CN = {"goodnight_group": "不太买账"}

# 「最近的变化」里的短事件名
CODE_EVENT_CN = {
    "goodnight_group": "晚安抓包",
    "dm_ignore_group": "晾私聊聊群",
    "fake_comfort": "敷衍打发",
    "mind_knot_fake": "旧账又敷衍",
    "praise_bored": "连夸敷衍",
    "promise_expired": "约定过期",
    "promise_deferred": "约定推脱",
    "silent_6h": "久等没回",
    "silent_24h": "一天没回",
    "whiplash": "吵后反复",
}

# 兜底主动台词（LLM 不可用时使用，均不编造具体近况）
FALLBACK_PROACTIVE = {
    KIND_CATCH: (
        "总觉得你刚才那话有点敷衍，真的假的呀",
        "问你个事，你之前说的还算数吗",
        "刚才那件事，我其实还有点不太信",
    ),
    KIND_INSECURE: (
        "你这会儿是不是没那么想理我呀",
        "等半天不见你回，心里有点没底",
        "是不是我有点烦人了，怎么半天不理我",
    ),
    KIND_GUARDED: (
        "前头那件事我其实还没完全信过去，你认真跟我说说",
        "嘴上说没事，但我心里还是有点打鼓",
        "你这次说的是认真的吗",
    ),
}


def event_label(code, why=""):
    """起因代码 → 短事件名（面板那一列很窄，完整起因看虚线框）。"""
    c = str(code or "").strip()
    w = str(why or "").strip()
    if c == "goodnight_group" and "说要去睡" in w:
        return "说睡抓包"
    if c in CODE_EVENT_CN:
        return CODE_EVENT_CN[c]
    return "犯嘀咕（%s）" % w[:8] if w else "犯嘀咕"


def clamp_doubt(v):
    try:
        val = float(v or 0.0)
    except (TypeError, ValueError):
        return 0.0
    if val != val:  # NaN
        return 0.0
    return max(0.0, min(100.0, val))


def doubt_level(value):
    v = clamp_doubt(value)
    if v >= DOUBT_HIGH_AT:
        return 2
    if v >= DOUBT_MILD_AT:
        return 1
    return 0


def is_doubt_suppressed(mode):
    """生气/害怕/回避档由主冲突接管，怀疑层退隐不打架。"""
    return str(mode or "calm") not in ("calm", "wronged")


def prune_doubt_log(rows, now_ts=None):
    """清掉过期/脏起因行，按时间排序，最多留 DOUBT_LOG_CAP 条。"""
    now = float(now_ts if now_ts is not None else time.time())
    keep_sec = DOUBT_LOG_KEEP_HOURS * 3600.0
    out = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        try:
            ts = float(row.get("ts", 0.0) or 0.0)
        except (TypeError, ValueError):
            ts = 0.0
        if ts <= 0 or now - ts > keep_sec:
            continue
        kind = str(row.get("kind") or KIND_CATCH)
        if kind not in VALID_KINDS:
            kind = KIND_CATCH
        why = str(row.get("why") or "").strip()[:48]
        if not why:
            continue
        try:
            delta = round(float(row.get("d", 0.0) or 0.0), 1)
        except (TypeError, ValueError):
            delta = 0.0
        out.append({
            "ts": ts, "kind": kind,
            "code": str(row.get("code") or "")[:32],
            "d": delta, "why": why,
            "private": bool(row.get("private", False)),
        })
    out.sort(key=lambda r: float(r["ts"]))
    return out[-DOUBT_LOG_CAP:]


def dominant_kind(rows, now_ts=None):
    clean = prune_doubt_log(rows, now_ts=now_ts)
    if not clean:
        return KIND_CATCH
    return str(clean[-1].get("kind") or KIND_CATCH)


def dominant_code(rows, now_ts=None):
    clean = prune_doubt_log(rows, now_ts=now_ts)
    if not clean:
        return ""
    return str(clean[-1].get("code") or "")


def mood_cn_for_kind(kind, level=1, code=""):
    k = kind if kind in VALID_KINDS else KIND_CATCH
    if int(level or 0) >= 2:
        return KIND_MOOD_HIGH_CN.get(k, "不太相信")
    c = str(code or "").strip()
    if c and c in CODE_MOOD_CN:
        return CODE_MOOD_CN[c]
    return KIND_MOOD_CN.get(k, "有点怀疑")


def mood_for_doubt(value, rows, mode="calm", now_ts=None):
    """当前心情标签；被压制或没到门槛返回空串。"""
    if is_doubt_suppressed(mode):
        return ""
    level = doubt_level(value)
    if level <= 0:
        return ""
    return mood_cn_for_kind(
        dominant_kind(rows, now_ts=now_ts), level,
        code=dominant_code(rows, now_ts=now_ts),
    )


def decay_doubt(value, n=1):
    """每心跳自然回落；低于 1.0 直接归零（防无限小数值挂着）。"""
    cur = clamp_doubt(value)
    if cur <= 0.0:
        return 0.0
    steps = max(1, int(n or 1))
    nxt = cur * ((1.0 - DOUBT_DECAY_RATE) ** steps)
    return 0.0 if nxt < 1.0 else round(nxt, 2)


def add_doubt(cur_value, log, meta, *, delta, kind, code, why,
              now_ts=None, private=False, cooldown_sec=0.0, cooldown_key=""):
    """累加怀疑值并记一条客观起因；命中冷却时不重复叠加。

    返回 (新值, 新日志, 是否真的加上了)。meta["cooldowns"] 就地维护，
    超过 24h 的旧冷却键顺手清掉防膨胀。
    """
    now = float(now_ts if now_ts is not None else time.time())
    cur = clamp_doubt(cur_value)
    clean_log = prune_doubt_log(log, now_ts=now)
    inc = float(delta or 0.0)
    if inc <= 0.0:
        return cur, clean_log, False

    m = meta if isinstance(meta, dict) else {}
    cds = m.get("cooldowns")
    if not isinstance(cds, dict):
        cds = {}
        m["cooldowns"] = cds
    for ck in list(cds.keys()):
        try:
            if now - float(cds[ck]) > 24 * 3600.0:
                cds.pop(ck, None)
        except (TypeError, ValueError):
            cds.pop(ck, None)

    cd_k = str(cooldown_key or code or "").strip()[:40]
    if cooldown_sec > 0 and cd_k:
        last_ts = float(cds.get(cd_k, 0.0) or 0.0)
        if last_ts > 0 and now - last_ts < cooldown_sec:
            return cur, clean_log, False
        cds[cd_k] = now

    k = kind if kind in VALID_KINDS else KIND_CATCH
    reason = str(why or "").strip()[:48]
    nxt = round(clamp_doubt(cur + inc), 2)
    if reason:
        clean_log.append({
            "ts": now, "kind": k,
            "code": str(code or "")[:32],
            "d": round(inc, 1), "why": reason,
            "private": bool(private),
        })
        clean_log = clean_log[-DOUBT_LOG_CAP:]
    return nxt, clean_log, True


def relieve_doubt(cur_value, log, *, amount, now_ts=None, drop_codes=()):
    """按真诚解释/道歉/哄/兑现约定等正向动作消解怀疑值。

    返回 (新值, 新日志, 实际消解量)。数值归零时日志一并清空；
    drop_codes 只在还剩别的起因时才剔除（防「有值却说不出来由」）。
    """
    now = float(now_ts if now_ts is not None else time.time())
    cur = clamp_doubt(cur_value)
    clean_log = prune_doubt_log(log, now_ts=now)
    dec = max(0.0, float(amount or 0.0))
    if cur <= 0.0 or dec <= 0.0:
        return cur, clean_log, 0.0
    nxt = cur - dec
    if nxt < 1.0:
        return 0.0, [], round(cur, 2)
    nxt = round(nxt, 2)
    if drop_codes:
        drop_set = set(drop_codes)
        kept = [r for r in clean_log
                if str(r.get("code") or "") not in drop_set]
        if kept:
            clean_log = kept
    return nxt, clean_log, round(cur - nxt, 2)


def has_active_code(rows, code, now_ts=None, max_age_hours=6.0):
    now = float(now_ts if now_ts is not None else time.time())
    max_sec = max(0.0, float(max_age_hours)) * 3600.0
    for row in prune_doubt_log(rows, now_ts=now):
        if str(row.get("code") or "") == code and now - float(row["ts"]) <= max_sec:
            return True
    return False


def format_reasons(rows, now_ts=None, is_group=False, limit=2):
    """提炼最近 1–2 条起因；群聊场景自动脱敏私聊小约定原文，防隐私外溢。"""
    clean = prune_doubt_log(rows, now_ts=now_ts)
    if not clean:
        return ""
    picked, seen = [], set()
    for row in reversed(clean):
        why = str(row.get("why") or "").strip()
        if not why:
            continue
        if is_group and bool(row.get("private")):
            code = str(row.get("code") or "")
            if code in ("promise_expired", "promise_deferred"):
                why = "之前答应的事一直没下文"
            else:
                continue
        if why in seen:
            continue
        seen.add(why)
        picked.append(why)
        if len(picked) >= max(1, int(limit)):
            break
    return "；".join(picked)


def build_doubt_injection(value, log, *, mode="calm", is_group=False,
                          now_ts=None, adapt_fn=None):
    """生成注入给模型的怀疑提示行。

    返回 (level, kind, sig, line)；被压制或未达门槛返回 (0, "", "", "")。
    三条底线写死在文案里：围绕真实起因不编造、不骂人威胁、给台阶就软。
    """
    if is_doubt_suppressed(mode):
        return 0, "", "", ""
    level = doubt_level(value)
    if level <= 0:
        return 0, "", "", ""
    kind = dominant_kind(log, now_ts=now_ts)
    code = dominant_code(log, now_ts=now_ts)
    reasons = format_reasons(log, now_ts=now_ts, is_group=is_group, limit=2)
    cause_part = "（起因：%s）" % reasons if reasons else ""
    sig = "%d:%s:%s:%s" % (level, kind, code, reasons[:16])
    ad = adapt_fn if callable(adapt_fn) else (lambda s: s)

    if kind == KIND_CATCH:
        if code == "goodnight_group":
            if level >= 2:
                head = ad("已经抓到他言行不一、现在很不太信他的说辞")
                tail = ad("别轻易被一句甜话糊弄过去，可以顺着你的脾气带点小刺、轻酸、拆台或直接追问他是不是根本没睡；"
                          "只围绕真实起因，别编造没发生过的事、别骂人或威胁，他认真解释清楚了就愿意给台阶软下来。")
            else:
                head = ad("已经抓到他言行不一，对这套说辞不太买账")
                tail = ad("可以顺着你的脾气轻酸、拆台或直接戳穿问他是不是根本没睡；"
                          "只围绕真实起因，别编造没发生过的事，他认真说清楚就顺势松口，别死咬不放。")
        elif level >= 2:
            head = ad("现在不太信他的说辞")
            tail = ad("别轻易被一句甜话糊弄过去，可以顺着你的脾气带点小刺、轻酸、拆台或直接追问要个说法；"
                      "只围绕真实起因，别编造没发生过的事、别骂人或威胁，他认真解释清楚或兑现了就愿意给台阶软下来。")
        else:
            head = ad("心里有点怀疑")
            tail = ad("可以顺着你的脾气轻戳一句、拆个台或带点小酸地问问他怎么回事；"
                      "只围绕真实起因，别编造没发生过的事，他认真说清楚就顺势松口，别死咬不放。")
    elif kind == KIND_INSECURE:
        if level >= 2:
            head = ad("现在有点没安全感、心里一直在多想")
            tail = ad("可以顺着你的脾气带点酸意、试探或直接问他是不是没那么在意你了，别装完全没事；"
                      "只围绕真实起因，别编造没发生过的事、别骂人或威胁，他认真安抚或把话说清就愿意收住、给台阶下。")
        else:
            head = ad("心里有点打鼓、泛着点小醋")
            tail = ad("可以顺着你的脾气带点小酸意或轻声试探他还在不在意你；"
                      "只围绕真实起因，别编造没发生过的事，他好好解释或陪你聊几句就会明显踏实下来。")
    else:  # KIND_GUARDED
        if level >= 2:
            head = ad("现在防备心比较重、不太敢轻易相信")
            tail = ad("话留三分，可以冷一点或直接点出你还没完全信他；"
                      "只围绕真实起因，别编造没发生过的事、别骂人或威胁，他真把话说清、态度稳下来再慢慢回暖。")
        else:
            head = ad("心里还留着一点戒心")
            tail = ad("可以正常说话但慢半拍才信，没那么容易被一句敷衍甜话带过去；"
                      "他态度真诚、把话说清楚后就慢慢放下防备。")
    return level, kind, sig, "%s%s。%s" % (head, cause_part, tail)


def build_proactive_direction(kind, log, now_ts=None, adapt_fn=None):
    """较重怀疑时的主动开口方向：直奔当下犯嘀咕的事，不拿日常寒暄冲淡。"""
    reasons = format_reasons(log, now_ts=now_ts, is_group=False, limit=2)
    cause = "（起因：%s）" % reasons if reasons else ""
    sleep_catch = kind == KIND_CATCH and dominant_code(log, now_ts=now_ts) == "goodnight_group"
    ad = adapt_fn if callable(adapt_fn) else (lambda s: s)
    if kind == KIND_CATCH:
        if sleep_catch:
            head = ad("你已经抓到他刚说要去睡又在群里冒泡")
            body = ad("，对这套说辞不太买账，忍不住先开口戳他一下。"
                      "顺着你的脾气轻酸、拆台或直接问问他是不是根本没睡，别拿「吃饭没」这类日常寒暄敷衍过去")
        else:
            head = ad("你心里对他的说辞很不太相信")
            body = ad("，忍不住先开口戳他一下。"
                      "顺着你的脾气轻酸、拆台或直接问问他到底怎么回事，别拿日常寒暄敷衍过去")
    elif kind == KIND_INSECURE:
        head = ad("你心里有点打鼓、泛着小醋")
        body = ad("，忍不住先开口试探一下。"
                  "顺着你的脾气带点酸意或直接问问他是不是没那么想理你了，别硬绕去说日常寒暄")
    else:
        head = ad("你心里还留着点戒心")
        body = ad("，忍不住先开口要个说法。"
                  "可以冷一点或直接点出你还没完全信他，别拿日常寒暄盖过去")
    return "%s%s，%s。" % (head, cause, body)