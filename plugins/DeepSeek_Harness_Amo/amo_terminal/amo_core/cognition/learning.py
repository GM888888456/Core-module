# -*- coding: utf-8 -*-
"""Mind Engine · 学习（2026-12-07，蓝图 B1「03 认知与智能」十二子能力）。

学习 = 经验→先验的更新，全部确定性（Beta-Bernoulli 口径 + 速率限制）：

- ``observe(key, outcome)``  记一次结果（success/failure/neutral 或 0~1 数值）；
- ``expectation(key)``       该情境的历史成功率（Beta 先验 α=β=1 起步，
  样本少时拉向 0.5——没经验就说「不知道」，不装懂）；
- ``confidence(key)``        样本数 < ``MIN_SAMPLES`` 时封顶 ``SMALL_N_CAP``；
- ``prediction_error``       期望 vs 实际的偏差；大偏差 → ``needs_attention``
  （「我和现实对不上的地方」是学习的触发器）；
- ``lessons(key)``           可回溯的学习记录（何时/什么结果/评注）。

学习**不直接改判断状态**（那是 correction 的活）：学习只调「她对该
情境的预期」，判断升级仍走元认知证据闸。
"""

from __future__ import annotations

import time

MIN_SAMPLES = 5       # 样本少时可信度封顶
SMALL_N_CAP = 0.5     # 样本 < MIN_SAMPLES 时的 confidence 上限
BIG_ERROR = 0.35      # |期望-实际| 超过此值 → needs_attention
MAX_LESSONS = 50      # 每 key 学习记录上限

OUTCOME_SUCCESS = "success"
OUTCOME_FAILURE = "failure"
OUTCOME_NEUTRAL = "neutral"


def _clamp(x, lo=0.0, hi=1.0):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return lo
    return lo if v < lo else (hi if v > hi else v)


class Learner:
    """经验学习者：observe/expectation/confidence/prediction_error/lessons。"""

    def __init__(self, *, clock=None):
        self.clock = clock or time.time
        self._alpha = {}     # key → 成功计数（含先验 1）
        self._beta = {}      # key → 失败计数（含先验 1）
        self._n = {}         # key → 样本数
        self._lessons = {}   # key → [记录]
        self._attention = set()

    # --- 写入 ----------------------------------------------------------------

    def observe(self, key, outcome, *, note="") -> dict:
        """记一次结果；返回本次更新摘要。"""
        k = str(key or "")
        if not k:
            return {"ok": False, "reason": "empty_key"}
        self._alpha.setdefault(k, 1.0)
        self._beta.setdefault(k, 1.0)
        self._n.setdefault(k, 0)
        now = float(self.clock())
        o = str(outcome or "").strip().lower()
        if o in (OUTCOME_SUCCESS, "1", "true", "yes"):
            self._alpha[k] += 1.0
            val = 1.0
        elif o in (OUTCOME_FAILURE, "0", "false", "no"):
            self._beta[k] += 1.0
            val = 0.0
        elif o in (OUTCOME_NEUTRAL, ""):
            val = _clamp(outcome if isinstance(outcome, (int, float)) else 0.5)
            self._alpha[k] += val
            self._beta[k] += (1.0 - val)
        else:
            val = _clamp(outcome)
            self._alpha[k] += val
            self._beta[k] += (1.0 - val)
        self._n[k] += 1
        rec = {"at": now, "outcome": o or "numeric", "value": val, "note": str(note or "")}
        lessons = self._lessons.setdefault(k, [])
        lessons.append(rec)
        while len(lessons) > MAX_LESSONS:
            lessons.pop(0)
        return {"ok": True, "key": k, "expectation": self.expectation(k),
                "samples": self._n[k]}

    # --- 读取 ----------------------------------------------------------------

    def expectation(self, key) -> float:
        k = str(key or "")
        a, b = self._alpha.get(k, 1.0), self._beta.get(k, 1.0)
        return round(a / max(1e-9, a + b), 4)

    def confidence(self, key) -> float:
        """样本少 → 封顶：没经验不装懂。"""
        k = str(key or "")
        n = self._n.get(k, 0)
        conf = self.expectation(k)
        if n < MIN_SAMPLES:
            conf = min(conf, SMALL_N_CAP)
        # 样本越多越可信，但频率本身封顶 0.9（频率≠因果）
        return round(min(0.9, conf + 0.05 * min(n, 20) / 20.0 * (1 if n >= MIN_SAMPLES else 0)), 3)

    def prediction_error(self, key, actual) -> dict:
        """期望 vs 实际：偏差大 → needs_attention（学习触发器）。"""
        k = str(key or "")
        exp = self.expectation(k)
        act = _clamp(actual)
        err = round(act - exp, 4)
        big = abs(err) >= BIG_ERROR
        if big:
            self._attention.add(k)
        return {"key": k, "expected": exp, "actual": act,
                "error": err, "needs_attention": big}

    def needs_attention(self, key=None) -> list:
        if key is not None:
            return [str(key)] if str(key) in self._attention else []
        return sorted(self._attention)

    def acknowledge(self, key) -> None:
        """学习触发器处理完（复盘过）→ 消旗。"""
        self._attention.discard(str(key or ""))

    def lessons(self, key) -> list:
        return list(self._lessons.get(str(key or ""), []))

    def stats(self) -> dict:
        return {"keys": len(self._n), "samples": sum(self._n.values()),
                "attention_flags": len(self._attention)}


__all__ = ["Learner", "MIN_SAMPLES", "SMALL_N_CAP", "BIG_ERROR",
           "OUTCOME_SUCCESS", "OUTCOME_FAILURE", "OUTCOME_NEUTRAL"]