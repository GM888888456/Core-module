# -*- coding: utf-8 -*-
"""记忆去重/合并：跨来源去重、近似重复判定、合并计划、召回强化。

抄功能逻辑（非整插件），来源：
- astrbot_plugin_lmem_backfill 的 `_merge`：(时间桶, 发送人, 文本) 三元组做键，
  多来源（本地库＋平台 API）回填时跨源去重、按时间排序；
- astrbot_plugin_llmemory/memorydata/reflect.py 的合并口径：「两句互相矛盾、
  后一句把前一句改了；或几句合起来能定下一件事」才合并；只是话题相关、只是
  情绪起伏、判不清，都不合并（本模块用规则近似这套口径，LLM 判定留给上层）；
- astrbot_plugin_angel_memory/core/session_memory.py 的 `recall_again`：被再次
  召回的记忆加一次强化（次数+1、时间刷新、重要度小幅上浮封顶）。

与我们已有 memory_guard 的分工：memory_guard 管「同一个人 10 分钟内写了一模一样
的内容」的**精确**窗口去重；本模块管**近似**重复（改了几个字）、跨来源合并和
召回强化，落库由调用方做（我们的库在 data-platform＋插件 kv）。
纯标准库、无 astrbot 依赖，可独立单测。
"""
from __future__ import annotations

import difflib
import hashlib
import re
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

# 近似重复判定阈值：字符二元组 Jaccard 相似度 >= 该值视为同一条。
# 0.82 是「改了几个字/换了个说法但事实相同」的经验起点，调用方可调。
NEAR_DUPLICATE_THRESHOLD = 0.82

# 短于这个字数的文本不做近似判定（「嗯」「好」这类两三个字的全都相似）。
MIN_SIMILARITY_CHARS = 6

# 召回强化的默认参数（angel_memory recall_again 口径的温和版）。
REINFORCE_HIT_BONUS = 0.05
REINFORCE_IMPORTANCE_CAP = 1.0

_PUNCT_RE = re.compile(r"[\s，。！？!?、；;：:「」“”‘’\"'（）()\[\]【】…~·\-_,.!?,;:]+$")
_PUNCT_ANY_RE = re.compile(r"[\s，。！？!?、；;：:「」“”‘’\"'（）()\[\]【】…~·\-_,.!?,;:]")


def normalize_text(text: Any) -> str:
    """归一化：去大小写、去全部标点与空白——近似判定只看事实用字。"""
    raw = str(text or "").lower()
    return _PUNCT_ANY_RE.sub("", raw)


def content_fingerprint(text: Any) -> str:
    """归一化文本的 sha1 指纹（跨来源对账用；与 memory_guard 的窗口指纹独立）。"""
    return hashlib.sha1(normalize_text(text).encode("utf-8")).hexdigest()[:16]


def _bigrams(text: str) -> set:
    """字符二元组集合；不足两字退化为单字集合。"""
    if len(text) < 2:
        return {text} if text else set()
    return {text[i:i + 2] for i in range(len(text) - 1)}


def similarity(text_a: Any, text_b: Any) -> float:
    """两段文本的近似度（0~1）：字符二元组 Jaccard 与序列相似度的较大者。

    二元组 Jaccard 对「加语气词」稳，但对「二月→三月」这种单字改动太苛刻
    （0.67 就掉到阈值下）；difflib 序列比对这个口径更宽，两者取大，既抓得住
    改写也放过了话题相关。
    """
    a = normalize_text(text_a)
    b = normalize_text(text_b)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if min(len(a), len(b)) < MIN_SIMILARITY_CHARS:
        # 太短的文本不做近似判定，只认全等（上面已返回）。
        return 0.0
    grams_a = _bigrams(a)
    grams_b = _bigrams(b)
    jaccard = 0.0
    if grams_a and grams_b:
        inter = len(grams_a & grams_b)
        union = len(grams_a | grams_b)
        jaccard = inter / union if union else 0.0
    try:
        ratio = difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()
    except Exception:  # noqa: BLE001  极长文本兜底
        ratio = 0.0
    return max(jaccard, ratio)


def is_near_duplicate(text_a: Any, text_b: Any,
                      threshold: float = NEAR_DUPLICATE_THRESHOLD) -> bool:
    """是不是「改了几个字但事实相同」的近似重复。"""
    a = normalize_text(text_a)
    b = normalize_text(text_b)
    if not a or not b:
        return False
    if a == b and min(len(a), len(b)) >= 2:
        return True
    return similarity(a, b) >= threshold


# ---------------------------------------------------------------------------
# 跨来源合并去重（lmem_backfill._merge 的移植）
# ---------------------------------------------------------------------------

def message_dedupe_key(row: Dict[str, Any], time_bucket: int = 60) -> Optional[Tuple]:
    """(时间桶, 发送人, 文本) 三元组键；取不到文本返回 None（不收）。

    row 约定：time（epoch 秒）、sender（用户 id 或名字）、text（已摊平的文本）。
    时间按 time_bucket 秒取整：同一条消息在两个来源里差几秒也算同一条。
    """
    try:
        ts = int(float(row.get("time") or 0))
    except (TypeError, ValueError):
        ts = 0
    bucket = ts // max(1, int(time_bucket))
    sender = str(row.get("sender") or row.get("sender_id") or row.get("uid") or "").strip()
    text = normalize_text(row.get("text") or row.get("content") or "")
    if not text:
        return None
    return (bucket, sender, text)


def dedupe_messages(rows: Iterable[Dict[str, Any]], *, time_bucket: int = 60) -> List[Dict[str, Any]]:
    """多来源消息合并去重：同键只留第一条，按时间升序（lmem_backfill._merge）。"""
    merged: Dict[Tuple, Dict[str, Any]] = {}
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        key = message_dedupe_key(row, time_bucket=time_bucket)
        if key is None:
            continue
        merged.setdefault(key, row)
    items = list(merged.values())
    try:
        items.sort(key=lambda m: float(m.get("time") or 0))
    except (TypeError, ValueError):
        pass
    return items


# ---------------------------------------------------------------------------
# 合并计划（reflect.py 口径的规则版）
# ---------------------------------------------------------------------------

DUPLICATE = "duplicate"    # 同一条：强化旧条目，不新写
SUPERSEDE = "supersede"    # 后一句改了前一句：新条目取代旧条目
KEEP = "keep"              # 只是话题相关：各留各的


def merge_action(existing: Dict[str, Any], incoming: Dict[str, Any], *,
                 near_threshold: float = NEAR_DUPLICATE_THRESHOLD,
                 min_chars: int = MIN_SIMILARITY_CHARS) -> str:
    """已有条目 vs 新条目该怎么处理：duplicate / supersede / keep。

    口径（reflect.py 的规则近似）：
    - 归一化后全等（且够长）→ duplicate：同一件事又说了一遍，强化不新写；
    - 近似重复且新的更晚 → supersede：后一句把前一句改了/补全了，新的取代旧的；
    - 近似重复但新的不更晚 → keep：判不清谁新谁旧，不合并（reflect 的
      「判不清不写」）；
    - 其余（只是话题相关、情绪起伏）→ keep。
    """
    old_text = str((existing or {}).get("content") or (existing or {}).get("text") or "")
    new_text = str((incoming or {}).get("content") or (incoming or {}).get("text") or "")
    a = normalize_text(old_text)
    b = normalize_text(new_text)
    if not a or not b:
        return KEEP
    if min(len(a), len(b)) < max(2, min_chars // 3):
        # 超短文本不做近似合并，只认全等。
        return DUPLICATE if a == b else KEEP
    if a == b:
        return DUPLICATE
    if similarity(a, b) < near_threshold:
        return KEEP
    old_ts = _entry_ts(existing)
    new_ts = _entry_ts(incoming)
    if new_ts is not None and old_ts is not None:
        if new_ts > old_ts:
            return SUPERSEDE
        return KEEP
    # 有一方没时间戳：近似重复但不确定新旧，保守不合并。
    return KEEP


def _entry_ts(entry: Dict[str, Any]) -> Optional[float]:
    for key in ("created_at", "time", "ts", "updated_at", "last_hit_at"):
        value = (entry or {}).get(key)
        if value in (None, ""):
            continue
        try:
            ts = float(value)
        except (TypeError, ValueError):
            continue
        if ts > 0:
            return ts
    return None


def reinforce(entry: Dict[str, Any], *, now: Optional[float] = None,
              hit_bonus: float = REINFORCE_HIT_BONUS,
              importance_cap: float = REINFORCE_IMPORTANCE_CAP) -> Dict[str, Any]:
    """召回强化（angel_memory recall_again 口径）：返回**新 dict**，不改原条目。

    hits+1、last_hit_at 刷到当前、importance 小幅上浮封顶——被反复想起的记忆
    更不该被遗忘曲线磨掉。
    """
    out = dict(entry or {})
    try:
        hits = int(out.get("hits") or out.get("hit_count") or 0)
    except (TypeError, ValueError):
        hits = 0
    out["hits"] = hits + 1
    out["hit_count"] = out["hits"]
    out["last_hit_at"] = float(now) if now is not None else time.time()
    try:
        importance = float(out.get("importance") or 0.0)
    except (TypeError, ValueError):
        importance = 0.0
    out["importance"] = round(min(importance_cap, importance + hit_bonus), 6)
    return out


def dedupe_entries(entries: Iterable[Dict[str, Any]], *,
                   near_threshold: float = NEAR_DUPLICATE_THRESHOLD) -> List[Dict[str, Any]]:
    """对一批记忆条目做近似去重：重复的并入先出现的那条（强化），保留顺序。

    维护任务/回填收尾用；O(n²) 但带指纹桶预筛，几百条量级无压力。
    """
    out: List[Dict[str, Any]] = []
    buckets: Dict[str, List[int]] = {}
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        text = str(entry.get("content") or entry.get("text") or "")
        norm = normalize_text(text)
        if not norm:
            continue
        merged_into = None
        # 先用前 4 字分桶粗筛，再算相似度（避免全量两两比较）。
        prefix = norm[:4]
        for idx in buckets.get(prefix, ()):
            other = out[idx]
            other_text = str(other.get("content") or other.get("text") or "")
            if is_near_duplicate(text, other_text, threshold=near_threshold) \
                    or normalize_text(other_text) == norm:
                merged_into = idx
                break
        if merged_into is None:
            buckets.setdefault(prefix, []).append(len(out))
            out.append(dict(entry))
        else:
            out[merged_into] = reinforce(out[merged_into])
    return out


__all__ = [
    "NEAR_DUPLICATE_THRESHOLD",
    "MIN_SIMILARITY_CHARS",
    "REINFORCE_HIT_BONUS",
    "DUPLICATE",
    "SUPERSEDE",
    "KEEP",
    "normalize_text",
    "content_fingerprint",
    "similarity",
    "is_near_duplicate",
    "message_dedupe_key",
    "dedupe_messages",
    "merge_action",
    "reinforce",
    "dedupe_entries",
]