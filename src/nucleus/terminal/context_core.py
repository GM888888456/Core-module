# -*- coding: utf-8 -*-
"""上下文核心算法（方案 5.1 ①）：纯函数/服务对象，零 AstrBot 依赖。

从 Terminal amo_core/context.py（ContextMixin）拆出的核心算法：
- 上下文块组装：``assemble_blocks`` / ``lean_parts``（预算裁剪委托给
  context_budget.ContextBudget，这里只管块的产生与排序）；
- 动态信息注入：``inject_dynamic_info``（原 _dynamic_context 的骨架——
  事件视图 → 块列表；AstrMessageEvent/Star 换成显式 event_view dict）；
- 人物/称呼/对话识别：``clean_call_name``、``looks_like_call_name``、
  ``call_name_of_him``、``pet_name_hits``、``pet_names_of_me``、
  ``speech_samples_line``、``dedupe_memories``、``render_memory_lines``。

函数体逻辑与 Terminal 原文一致，只是把 self.cfg_int/self.db/logger 换成
显式参数（ContextServices 或普通值），可独立单测。
"""
from __future__ import annotations

import random
import re
from datetime import datetime
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

# ---------------------------------------------------------------------------
# 称呼识别（原 context.py 模块级常量与函数，逐段保留）
# ---------------------------------------------------------------------------
#: 她自己的名字，绝不能当成叫他的称呼。
SELF_CALL_NAMES: Tuple[str, ...] = ("老婆", "憨憨", "老婆子")

#: 她本人的爱称总表：名字级识别，任何人喊这些词都是在叫她。
HER_OWN_PET_NAMES: Tuple[str, ...] = ("沫酱", "沫子", "心沫", "小沫", "憨憨", "宝")

#: 恋人专用：群友喊也指她，但上下文要标注专属。
HER_OWN_PET_NAMES_LOVER_ONLY: Tuple[str, ...] = ("憨憨", "宝")

#: 「她叫他」只认的两档称呼。
HIM_CALL_NAME_TIERS: Tuple[str, ...] = ("老公", "阿墨")

_PUNCT_SPLIT = re.compile(r"[；;，,/、·]")
_PAREN_RE = re.compile(r"[（(][^）)]*[）)]")
_NON_NAME_CHARS = re.compile(r"[0-9，。！？!?、；;：:（）()\[\]·\s]")
_MODAL_CHARS = ("嘛", "吗", "呢", "哦", "啊", "吧", "啥", "什么", "怎么")
_PRONOUN_CHARS = ("的", "了", "我", "你", "他", "她")

#: 他叫你的爱称黑名单（脏段过滤，原 _pet_names_of_me 内联表）。
_PET_NAME_BLOCKLIST = (
    "饭饭", "鲸鲸", "猜猜", "难绷", "八块钱", "喊老公", "呜呜",
    "姑姑", "爷爷", "爸爸", "妈妈", "咋",
)


def pet_name_hits(text: Any) -> Tuple[List[str], List[str]]:
    """消息里出现了她爱称总表里的哪些词。返回 (全部命中, 恋人专用命中)。"""
    msg = str(text or "")
    hits = [w for w in HER_OWN_PET_NAMES if w in msg]
    lover_only = [w for w in hits if w in HER_OWN_PET_NAMES_LOVER_ONLY]
    return hits, lover_only


def clean_call_name(raw: Any, fallback: str = "") -> str:
    """把「备注」洗成能叫出口的称呼：去括号、只留第一段、限长。"""
    text = str(raw or "").strip()
    if not text:
        return str(fallback or "")
    text = _PAREN_RE.sub("", text)
    parts = [p.strip() for p in _PUNCT_SPLIT.split(text) if p.strip()]
    keep = []
    for part in parts:
        if len(part) > 6 or re.search(r"[0-9]", part):
            continue
        if any(word in part for word in _MODAL_CHARS):
            continue
        keep.append(part)
    if not keep:
        return str(fallback or "")
    return keep[0]


def looks_like_call_name(word: Any, self_names: Sequence[str] = ()) -> bool:
    """像不像「叫得出口的称呼」：2~4 字、无标点数字、不是整句、不指向她自己。"""
    text = str(word or "").strip()
    if not (2 <= len(text) <= 4):
        return False
    if _NON_NAME_CHARS.search(text):
        return False
    if any(w in text for w in _MODAL_CHARS):
        return False
    if any(w in text for w in _PRONOUN_CHARS):
        return False
    names = tuple(self_names) or SELF_CALL_NAMES
    if any(w in text for w in names):
        return False
    return True


def call_name_of_him(raw: Any, tiers: Sequence[str] = ()) -> str:
    """她叫他什么：只认档位表（默认「老公」「阿墨」），其余脏段一律丢。"""
    parts = [p.strip() for p in _PUNCT_SPLIT.split(str(raw or "")) if p.strip()]
    keep = [p for p in parts if looks_like_call_name(p)]
    if not keep:
        return ""
    tier_names = tuple(tiers) or HIM_CALL_NAME_TIERS
    found = [name for name in tier_names if name in keep]
    if len(found) > 1:
        return "、".join(found)  # 两档都留着，让模型自己挑
    if found:
        return found[0]
    return keep[0]


def pet_names_of_me(store: Mapping[str, Any], uid: Any) -> str:
    """他叫你的爱称（只取干净的那几个）。store 是 kv lover_pet_names 的内容。"""
    try:
        raw = list((store or {}).get(str(uid or ""), []) or [])
    except Exception:
        return ""
    good: List[str] = []
    for word in raw:
        word = str(word or "").strip()
        if not word or len(word) > 5:
            continue
        if any(ch.isdigit() for ch in word):
            continue
        if any(w in word for w in _PET_NAME_BLOCKLIST):
            continue
        if any(w in word for w in _MODAL_CHARS):
            continue
        if word not in good:
            good.append(word)
    return "、".join(good[:3])


def speech_samples_line(samples: Sequence[str], rng: Optional[random.Random] = None) -> str:
    """给她「说话节奏」标签，不给原句（根治八股：防小模型抄句式骨架）。"""
    pool = [str(x).strip() for x in (samples or []) if str(x).strip()]
    if len(pool) < 3:
        return ""
    r = rng or random
    picked = r.sample(pool, min(6, len(pool)))
    labels: List[str] = []
    for s in picked:
        n = len(s)
        if n <= 4:
            shape = "一个词就收"
        elif n <= 9:
            shape = "七八个字"
        elif n <= 16:
            shape = "十来字"
        else:
            shape = "二十来字"
        if "?" in s or "？" in s:
            shape += "、带反问"
        elif "，" in s:
            shape += "、一句一件事"
        if n <= 9 and any(k in s for k in ("别", "少", "才不", "想得美")):
            shape += "、口气冲"
        if shape not in labels:
            labels.append(shape)
        if len(labels) >= 3:
            break
    if not labels:
        return ""
    return (
        "【你的说话节奏】" + "／".join(labels)
        + "。长度和口气照这个走，但每个字都得是此刻这句该说的话"
        + "——别沿用以前说过的句式。"
    )


# ---------------------------------------------------------------------------
# 记忆召回渲染（原 _recall 的去重/排序/渲染，纯函数化）
# ---------------------------------------------------------------------------
_REL_WORDS = ("今天", "今晚", "昨天", "昨晚", "刚才", "刚刚", "前天", "这会儿", "这两天")


def _norm_key(content: str) -> str:
    return re.sub(r"[\s，。！？!?、；;：:]+", "", content).lower()


def dedupe_memories(memories: Sequence[Mapping[str, Any]], limit: int) -> List[Dict[str, Any]]:
    """按内容去重（原 _recall unique 逻辑），limit 截断。"""
    unique: List[Dict[str, Any]] = []
    seen = set()
    for item in memories or []:
        content = str(item.get("content", "")).strip()
        key = _norm_key(content)
        if not key or key in seen:
            continue
        seen.add(key)
        unique.append(dict(item))
    return unique[: max(1, int(limit))]


def sort_by_tier(memories: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """按 tier 降序稳定排序：珍贵/重要记忆必须排前面，否则截断先砍最有价值的。"""
    def _tier(item: Mapping[str, Any]) -> int:
        try:
            return int(item.get("tier") or 0)
        except (TypeError, ValueError):
            return 0
    return sorted(memories, key=lambda item: -_tier(item))


def render_memory_lines(
    memories: Sequence[Mapping[str, Any]],
    *,
    now: Optional[datetime] = None,
    max_chars: int = 0,
) -> Tuple[str, List[str]]:
    """把召回记忆渲染成注入块文本。返回 (text, lines)。

    保留 Terminal 口径：superseded 标历史、amo_data 标「记忆」、相对时间补
    记录日期、无主语的补「他：」、尾部两条防误读注解。
    """
    today = now or datetime.now()
    lines: List[str] = []
    for item in memories:
        source = str(item.get("source") or "")
        if str(item.get("status") or "") == "superseded":
            label = "旧记忆（历史，不是现在）"
        elif source == "amo_data":
            label = "记忆"
        elif source == "companion":
            label = "陪伴记忆"
        else:
            try:
                tier = int(item.get("tier") or 0)
            except (TypeError, ValueError):
                tier = 0
            label = "珍贵" if tier >= 2 else ("重要" if tier == 1 else "普通")
        who = str(item.get("name") or "").strip()
        prefix = (who + "：") if (who and source in ("hub", "amo_data")) else ""
        body = str(item.get("content", ""))
        age_text = str(item.get("age_text") or "").strip()
        if age_text:
            body = "（%s）%s" % (age_text, body)
        created = item.get("created_at")
        try:
            created_ts = int(created) if created else 0
        except (TypeError, ValueError):
            created_ts = 0
        if created_ts and any(w in body for w in _REL_WORDS):
            try:
                day = datetime.fromtimestamp(created_ts)
                if day.strftime("%Y-%m-%d") != today.strftime("%Y-%m-%d"):
                    body = "（记于 %s）%s" % (day.strftime("%m-%d"), body)
            except Exception:
                pass
        if not prefix and not body.startswith(("他", "她", "用户")):
            prefix = "他："
        lines.append("· " + prefix + body + "（" + label + "）")
    if lines:
        lines.append("（记忆里出现的『今天/昨晚/刚才』是当时记下的说法，不是现在；对不上就以他刚说的为准。）")
        lines.append(
            "（记忆里「他喜欢…/他想要…」说的是他的口味，不是你现在穿的东西；"
            "你现在穿什么颜色，只看【穿戴事实】那一条。）"
        )
    text = "\n".join(lines)
    if max_chars > 0 and len(text) > max_chars:
        text = text[:max_chars]
        if "\n" in text:
            text = text.rsplit("\n", 1)[0]
    return text, lines


# ---------------------------------------------------------------------------
# 上下文块组装 + 动态信息注入（原 _dynamic_context 骨架）
# ---------------------------------------------------------------------------
def assemble_blocks(
    *,
    persona_lines: Sequence[str] = (),
    state_lines: Sequence[str] = (),
    memory_text: str = "",
    task_lines: Sequence[str] = (),
    dialogue_lines: Sequence[str] = (),
    tool_lines: Sequence[str] = (),
) -> List[str]:
    """上下文块组装：各来源 Produce 块，顺序与层级前缀由块自身标签决定。

    块的裁剪/配额完全交给 context_budget（单一预算入口原则），这里只组装。
    """
    blocks: List[str] = []
    blocks.extend(str(x) for x in persona_lines if str(x).strip())
    blocks.extend(str(x) for x in state_lines if str(x).strip())
    if memory_text and str(memory_text).strip():
        blocks.append(str(memory_text))
    blocks.extend(str(x) for x in task_lines if str(x).strip())
    blocks.extend(str(x) for x in dialogue_lines if str(x).strip())
    blocks.extend(str(x) for x in tool_lines if str(x).strip())
    return blocks


def lean_parts(parts: Sequence[str], budget: Any, *, allow_layers: Optional[tuple] = None) -> List[str]:
    """统一预算入口：只由 ContextBudget 决定注入多少（原 _lean_parts）。"""
    if budget is None:
        return [str(p) for p in parts or []]
    try:
        kept, _audit = budget.fit(list(parts), allow_layers=allow_layers)
        return kept
    except Exception:
        return [str(p) for p in parts or []]  # 预算失败降级原文，不阻断回复


def event_view_of(event: Any) -> Dict[str, Any]:
    """把宿主消息事件（AstrMessageEvent 等）洗成显式视图 dict。

    核心算法只消费这个视图，不再 import AstrMessageEvent；宿主接线时调用。
    """
    if isinstance(event, Mapping):
        return dict(event)
    get = lambda name, default="": getattr(event, name, default)  # noqa: E731
    is_private = None
    try:
        is_private = bool(event.is_private_chat())  # type: ignore[union-attr]
    except Exception:
        is_private = None
    if is_private is None:
        is_private = "group" not in str(get("unified_msg_origin", "")).lower()
    sender = get("sender", None)
    sender_name = str(get("sender_name", "") or "")
    if not sender_name and isinstance(sender, Mapping):
        sender_name = str(sender.get("card") or sender.get("name") or "")
    return {
        "message_str": str(get("message_str", "") or ""),
        "unified_msg_origin": str(get("unified_msg_origin", "") or ""),
        "user_id": str(get("user_id", "") or ""),
        "group_id": str(get("group_id", "") or ""),
        "is_group": not is_private,
        "sender_name": sender_name,
        "quoted_text": str(get("quoted_text", "") or ""),
        "raw": event,
    }


def inject_dynamic_info(
    services: Any,
    view: Mapping[str, Any],
    *,
    persona_facts: Optional[Mapping[str, Any]] = None,
    recall_provider: Optional[Any] = None,
    rng: Optional[random.Random] = None,
) -> List[str]:
    """动态信息注入（原 _dynamic_context 的可注入化）：事件视图 → 块列表。

    - 称呼/人物识别：clean_call_name / call_name_of_him / pet_name_hits；
    - 记忆召回：recall_provider.recall(...)（ContextServices.recall 即此接口）；
    - 说话节奏：kv speech_samples → speech_samples_line；
    - 人格事实：persona_facts（data 平台）优先，缺省不注入（fail-open）。
    任何一步异常都只跳过该块（fail-open），不阻断整轮。
    """
    blocks: List[str] = []
    text = str(view.get("message_str") or "")
    uid = str(view.get("user_id") or "")
    is_group = bool(view.get("is_group"))

    # --- 人物/称呼识别 ---
    try:
        raw_nick = str(view.get("sender_name") or view.get("group_nickname") or "")
        if raw_nick:
            cleaned = clean_call_name(raw_nick)
            if cleaned:
                blocks.append("【称呼】对方在群里/私聊里的备注可叫：%s" % cleaned)
        him = call_name_of_him(text)
        if him:
            blocks.append("【称呼】他这样叫你：%s" % him)
        hits, lover_only = pet_name_hits(text)
        if hits:
            blocks.append("【称呼】对方喊了她的爱称：%s%s"
                          % ("、".join(hits),
                             "（恋人专用档，别对外人用）" if lover_only else ""))
        pet_me = pet_names_of_me(
            (services.kv_get("lover_pet_names", {}) if services else {}) or {}, uid)
        if pet_me:
            blocks.append("【称呼】他平时叫你的爱称：%s" % pet_me)
    except Exception:
        pass

    # --- 对话识别（是否点名/提问） ---
    try:
        named = bool(view.get("named")) or any(
            w in text for w in ("沫", "心沫", "阿墨的"))
        asked = ("？" in text) or ("?" in text) or text.strip().endswith("吗")
        blocks.append("【对话识别】%s%s" % (
            "点名了她" if named else "未点名",
            "，带提问" if asked else ""))
    except Exception:
        pass

    # --- 记忆召回 ---
    try:
        provider = recall_provider if recall_provider is not None else (
            services.recall if services is not None else None)
        if provider is not None and text.strip():
            import asyncio
            limit = int(services.cfg_int("memory_recall_limit", 6)) if services else 6
            scope = "group" if is_group else "private"
            group_id = str(view.get("group_id") or "")
            memories: List[Mapping[str, Any]] = []
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                loop = None
            if loop is not None and loop.is_running():
                # 同步路径不阻塞：召回交给 Worker Job 异步做（方案 5.1 ⑥）
                memories = []
            else:
                try:
                    memories = asyncio.run(
                        provider.recall(uid, text, limit, scope, group_id))
                except Exception:
                    memories = []
            if memories:
                unique = dedupe_memories(memories, limit)
                ordered = sort_by_tier(unique)
                max_chars = int(services.cfg_int("memory_inject_max_chars", 600)) if services else 600
                mem_text, _ = render_memory_lines(ordered, max_chars=max_chars)
                if mem_text.strip():
                    blocks.append(mem_text)
    except Exception:
        pass

    # --- 说话节奏 ---
    try:
        samples = (services.kv_get("speech_samples", []) if services else []) or []
        line = speech_samples_line(samples, rng=rng)
        if line:
            blocks.append(line)
    except Exception:
        pass

    # --- 人格事实（data 平台） ---
    try:
        if persona_facts:
            name = str(persona_facts.get("name") or "").strip()
            if name:
                blocks.append("【身份】%s" % persona_facts.get("identity_line", ""))
    except Exception:
        pass

    return [b for b in blocks if str(b).strip()]