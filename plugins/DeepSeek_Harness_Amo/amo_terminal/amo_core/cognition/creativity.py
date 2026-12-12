# -*- coding: utf-8 -*-
"""Mind Engine · 创造（2026-12-07，蓝图 B1「03 认知与智能」十二子能力）。

创造 = **受控重组**：把已有的元素（联想召回、抽象模式、工作记忆项）
按确定性模板重组出新组合——不是随机噪声（蓝图：不得用随机性破坏
事实一致性）：

- ``recombine(elements)``  元素两两重组：类比映射（「把 A 当作 B 来看」）
  + 属性移植（「如果 A 有 B 的性质」）；
- 每个产物带 ``origin``（哪两个元素、哪种模板）与 ``status=
  "creative_hypothesis"``——创造物是**假设/灵感**，不是事实，
  也不得直接进判断（要进判断必须过元认知证据闸）；
- 排序确定性：同一组元素任何进程跑出的顺序一致（用字符串排序，
  不用 hash()——str hash 有进程内随机化）。

纯标准库，无模型、无随机。
"""

from __future__ import annotations

MAX_IDEAS = 8

_TEMPLATES = (
    ("analogy", "把{a}当作{b}来看"),
    ("transfer", "如果{a}有{b}的性质"),
    ("contrast", "{a}和{b}不像的地方是什么"),
    ("merge", "把{a}和{b}合起来会怎样"),
)


def recombine(elements, *, templates=None, max_ideas=MAX_IDEAS) -> list:
    """元素重组 → 创意假设列表（确定性排序）。

    elements: 字符串列表（联想对象/抽象模式/记忆项均可）。
    返回 [{"idea", "template", "origin": (a, b), "status"}]，
    status 恒为 ``creative_hypothesis``（创造物是假设不是事实）。
    """
    els = sorted({str(e).strip() for e in (elements or ()) if str(e or "").strip()})
    if len(els) < 2:
        return []
    tpls = templates or _TEMPLATES
    ideas = []
    for i in range(len(els)):
        for j in range(i + 1, len(els)):
            a, b = els[i], els[j]
            for name, tmpl in tpls:
                ideas.append({
                    "idea": tmpl.format(a=a, b=b),
                    "template": name,
                    "origin": [a, b],
                    "status": "creative_hypothesis",
                })
    # 确定性排序：按 (template, idea) 字典序，再截取
    ideas.sort(key=lambda d: (d["template"], d["idea"]))
    return ideas[:max(1, int(max_ideas))]


def explore(association_graph, item, *, top_k=3, max_ideas=MAX_IDEAS) -> list:
    """从联想图取一个元素的联想对象 → 重组（她「顺藤摸瓜」地想）。"""
    links = association_graph.associates(item, top_k=top_k) if association_graph else []
    elements = [item] + [name for name, _ in links]
    return recombine(elements, max_ideas=max_ideas)


__all__ = ["recombine", "explore", "MAX_IDEAS"]