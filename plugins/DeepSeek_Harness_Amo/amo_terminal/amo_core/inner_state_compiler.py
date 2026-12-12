# -*- coding: utf-8 -*-
"""内在状态 · 提示词编译器 2026-12-04

唯一出口：别的地方（feel_text / mental_text / EmotionInterpreter）不再各写一段
情绪描述塞给模型，只有这里产出 ``[INNER_STATE]`` 块。

口径（用户 2026-12-04 定）
-------------------------
* 只给结论，不给数字：模型理解人话，代码理解数字；
* 常态 40~90 字，最多四句；
* 只有刚发生过明显事件，才追加 ``[状态变化]``；
* 结尾一句「只影响语气和做法，不要解释，也不要复述」，防止她把状态说出来。

用法::

    from .inner_state_compiler import compile_block
    text = compile_block(ms)      # ms 是 MentalState（或它的 data dict）

纯函数：不读时钟以外的东西，不写库，方便测试。
"""

from __future__ import annotations

try:
    from .inner_state_events import INNER_CN, note as event_note
except Exception:  # 独立加载（测试/脚本）
    from inner_state_events import INNER_CN, note as event_note  # type: ignore

#: 「刚发生过」的窗口（秒）：超过这个时间就只给状态，不再给「刚才那件事」
CHANGE_WINDOW = 15 * 60

#: 尾部提醒：一句话，别写成规则清单
TAIL = "只影响语气和做法，不要解释，也不要复述这些。"


def _num(mapping, key, default=0.5):
    try:
        return float((mapping or {}).get(key, default))
    except (TypeError, ValueError):
        return default


def _mood_clause(inner) -> str:
    pleasure = _num(inner, "pleasure", 0.55)
    arousal = _num(inner, "arousal", 0.32)
    if pleasure >= 0.72:
        head = "她现在心情很好"
    elif pleasure >= 0.62:
        head = "她现在整体平稳，心情不错"
    elif pleasure >= 0.46:
        head = "她现在整体平稳"
    elif pleasure >= 0.36:
        head = "她这会儿情绪有点低"
    else:
        head = "她心里沉，情绪不高"
    if arousal >= 0.66:
        head += "，人有点绷着"
    elif arousal >= 0.55:
        head += "，精神比平时活络"
    elif arousal >= 0.42:
        head += "，精神头一般"
    elif arousal <= 0.26:
        head += "，整个人很安静"
    else:
        head += "，精神状态偏安静"
    return head


def _safety_clause(inner) -> str:
    security = _num(inner, "security", 0.60)
    certainty = _num(inner, "certainty", 0.62)
    if security >= 0.72:
        first = "安全感很好"
    elif security >= 0.55:
        first = "安全感一般"
    elif security >= 0.42:
        first = "心里有点没底"
    else:
        first = "心里不太有安全感"
    if certainty >= 0.72:
        second = "对情况心里有数"
    elif certainty >= 0.52:
        second = "对情况的确定性一般"
    elif certainty >= 0.42:
        second = "对情况还不太确定"
    else:
        second = "对现在到底怎么回事还摸不清"
    return first + "，" + second


def _agency_clause(inner) -> str:
    autonomy = _num(inner, "autonomy", 0.60)
    agency = _num(inner, "agency", 0.58)
    if autonomy >= 0.68 and agency < 0.45:
        return "她想自己拿主意，但对能不能改变局面没什么把握"
    if autonomy >= 0.68 and agency >= 0.62:
        return "她想自己拿主意，也觉得自己搞得定"
    if autonomy < 0.42 and agency < 0.45:
        return "她不太想被人安排，也有点使不上劲"
    if autonomy < 0.42:
        return "她不太想被人替她做决定"
    if agency < 0.40:
        return "她这会儿对改变局面的把握不大"
    if agency >= 0.72:
        return "她觉得自己能处理得来"
    return "她希望保留自己的决定权，但改变局面的把握一般"


def _contact_clause(inner) -> str:
    affiliation = _num(inner, "affiliation", 0.62)
    attachment = _num(inner, "attachment", 0.55)
    exploration = _num(inner, "exploration", 0.50)
    if affiliation >= 0.70:
        first = "很想跟他说话"
    elif affiliation >= 0.55:
        first = "愿意交流"
    else:
        first = "不太想主动搭话"
    if attachment >= 0.70:
        second = "很在意这段关系"
    elif attachment >= 0.58:
        second = "对这段关系是上心的"
    else:
        second = "也比较在意他的回应"
    if exploration >= 0.65:
        third = "对新鲜事有兴趣"
    elif exploration <= 0.55:
        third = "对新鲜事兴趣一般"
    else:
        third = ""
    parts = [first, second] + ([third] if third else [])
    return "，".join(parts[:-1]) + "，" + parts[-1]


def brief(inner, focus="") -> str:
    """常态摘要：三到四句，40~90 字（不含尾部提醒）。"""
    clauses = [_mood_clause(inner), _safety_clause(inner), _agency_clause(inner),
               _contact_clause(inner)]
    text = "。".join([item for item in clauses if item])
    if text and not text.endswith("。"):
        text += "。"
    focus = str(focus or "").strip()
    if focus:
        text += "眼下她在意的是：%s。" % focus[:24]
    return text


def change_clause(inner, event) -> str:
    """刚发生的那件事 → 一句人话 + 它把她推向哪儿。"""
    note = str(event_note(event) or "").strip()
    if not note:
        return ""
    attachment = _num(inner, "attachment", 0.55)
    affiliation = _num(inner, "affiliation", 0.58)
    security = _num(inner, "security", 0.60)
    if attachment >= 0.48 and affiliation >= 0.45 and security >= 0.45:
        tail = "她仍然在意他，更想确认情况，而不是疏远"
    elif security < 0.42:
        tail = "她有点想先躲开，不想再解释"
    elif affiliation < 0.40:
        tail = "她暂时不想多说话"
    else:
        tail = "她还在慢慢消化"
    return note + "；" + tail + "。"


def compile_block(state, now=None, max_chars=220) -> str:
    """把心相编译成 ``[INNER_STATE]`` 块；没有任何数据就返回空串。

    ``state`` 可以是 MentalState 实例，也可以是它的 ``data`` dict。
    """
    data = getattr(state, "data", state)
    if not isinstance(data, dict):
        return ""
    inner = data.get("inner") if isinstance(data.get("inner"), dict) else {}
    if not inner:
        return ""
    focus = ""
    focus_data = data.get("focus")
    if isinstance(focus_data, dict):
        focus = str(focus_data.get("text") or "")
        try:
            until = float(focus_data.get("until") or 0)
        except (TypeError, ValueError):
            until = 0.0
        if until and now is not None and float(now) >= until:
            focus = ""
    body = brief(inner, focus=focus)
    if not body:
        return ""
    lines = ["[INNER_STATE]", body]
    meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
    event = str(meta.get("last_event") or "")
    try:
        stamp = float(meta.get("last_event_at") or 0)
    except (TypeError, ValueError):
        stamp = 0.0
    if event and stamp and now is not None and 0 <= (float(now) - stamp) <= CHANGE_WINDOW:
        clause = change_clause(inner, event)
        if clause:
            lines.append("[状态变化]")
            lines.append(clause)
    lines.append(TAIL)
    lines.append("[/INNER_STATE]")
    text = "\n".join(lines)
    if len(text) > max_chars:
        text = text[: max_chars - 12].rstrip("；，。 ") + "。\n[/INNER_STATE]"
    return text


__all__ = ["CHANGE_WINDOW", "TAIL", "brief", "change_clause", "compile_block"]
