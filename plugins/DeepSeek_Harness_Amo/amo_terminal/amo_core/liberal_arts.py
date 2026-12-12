# -*- coding: utf-8 -*-
"""Amo 终端 · 文科知识画像（LiberalArtsMixin）

persona_traits 的 knowledge_<subject>（history/geography/biology/chinese/japanese，
由数据仓库 tools/seed_liberal_arts.py 从 seed/life_history/shen_xinmo_liberal_arts.json
播种，GROWTH/SLOW_DRIFT，contexts=["KNOWLEDGE_QA"]）→ 提示词上下文行。

value 携带她自己的理解（「不是答复机器」的内容本体）：
  level / grounded / her_view（观点）/ associations（联想）/ feeling（感受），
  日语另有 ability（识别/偶尔用/有理解）与 phrases（口头禅例句）。

数据源三级，全部 fail-open（任一级失败逐级降级，全失败返回 []，绝不阻塞提示词）：
  1. 数据平台记忆接口 persona_traits（_data_mem().persona_traits(bot_id)，
     与 person_context 同口径；数据侧未暴露该方法时静默跳过）；
  2. 插件根目录快照 liberal_arts_snapshot.json
     （数据仓库 tools/seed_liberal_arts.py --export 导出）；
  3. 环境变量 LIBERAL_ARTS_CANON 指向的 canon seed 文件（开发/调试兜底）。

只在 KNOWLEDGE_QA 注入：问题命中科目关键词才生成上下文行（与 trait 的
contexts=["KNOWLEDGE_QA"] 一致），日常闲聊不塞画像，保持提示词精简。
"""
from __future__ import annotations

try:  # pragma: no cover - 宿主环境差异
    from astrbot.api import logger
except Exception:  # pragma: no cover
    import logging
    logger = logging.getLogger("amo")

import asyncio
import json
import os
import time

# 科目固定顺序（与 seed 脚本 SUBJECT_ORDER 一致）。
LA_SUBJECT_ORDER = ("history", "geography", "biology", "chinese", "japanese")
LA_SUBJECT_NAMES = {
    "history": "历史", "geography": "地理", "biology": "生物",
    "chinese": "语文", "japanese": "日语",
}
# 问题关键词 → 科目（KNOWLEDGE_QA 门控；只放有区分度的多字词）。
LA_SUBJECT_KEYWORDS = {
    "history": ("历史", "朝代", "王朝", "古代", "近代史", "现代史", "三国", "战国",
                "春秋", "秦汉", "唐朝", "唐代", "宋朝", "宋代", "明朝", "明朝", "清朝",
                "皇帝", "帝王", "条约", "战争", "起义", "革命", "考古", "文物", "史记",
                "通鉴", "孔子", "孟子", "诸子", "玄武门", "安史之乱"),
    "geography": ("地理", "地图", "气候", "地形", "地貌", "纬度", "经度", "等高线",
                  "喀斯特", "省份", "城市", "国家", "高原", "盆地", "平原", "河流",
                  "湖泊", "海洋", "岛屿", "沙漠", "瀑布", "时区", "梵净山", "乌江",
                  "珠江", "长江", "黄河"),
    "biology": ("生物", "细胞", "基因", "遗传", "神经", "多巴胺", "血清素", "进化",
                "免疫", "病毒", "细菌", "植物", "动物", "器官", "心跳", "睡眠",
                "发育", "蛋白质", "激素", "代谢", "光合作用", "呼吸作用", "染色体"),
    "chinese": ("语文", "诗词", "唐诗", "宋词", "古诗", "古文", "文言文", "文言",
                "作文", "修辞", "成语", "典故", "散文", "小说", "李白", "杜甫",
                "白居易", "苏轼", "李清照", "鲁迅", "拼音", "汉字", "歇后语",
                "谚语", "文学", "诗人", "词牌", "对联", "写细", "才有人信",
                "流水账", "好词好句", "读书笔记", "课文", "范文", "批注",
                "波浪线", "议论文", "记叙文", "说明文", "采分点", "立意",
                "点题", "状物", "借景抒情", "托物言志", "以小见大", "象征"),
    "japanese": ("日语", "日文", "五十音", "敬语", "平假名", "片假名", "动漫",
                 "日本", "东京", "御茶水", "声优", "动画", "漫画", "日语歌"),
}
LA_MAX_SUBJECTS = 3          # 单条问题最多注入的科目数
LA_TRAITS_TTL_SECONDS = 300  # 画像缓存时长（避免每回合打数据平台）
LA_FIELD_CLIP = {"level": 24, "her_view": 96, "association": 44, "feeling": 44,
                 "meaning": 12}


def _la_clip(value, limit):
    value = str(value or "").strip()
    if len(value) <= limit:
        return value
    return value[:limit] + "…"


def _la_subject_hits(query):
    """问题命中的科目（按固定顺序，最多 LA_MAX_SUBJECTS 个）。"""
    if not query:
        return []
    hits = []
    for subj in LA_SUBJECT_ORDER:
        if any(word in query for word in LA_SUBJECT_KEYWORDS.get(subj, ())):
            hits.append(subj)
        if len(hits) >= LA_MAX_SUBJECTS:
            break
    return hits


def _la_norm_subject_value(entry):
    """canon 单科条目 → 渲染用 value（保留 seed 脚本同款字段）。"""
    if not isinstance(entry, dict):
        return None
    value = {field: entry[field] for field in
             ("name", "level", "grounded", "her_view", "associations", "feeling")
             if entry.get(field) is not None}
    for field in ("ability", "phrases"):
        if entry.get(field) is not None:
            value[field] = entry[field]
    return value or None


def _la_norm_traits(raw):
    """数据行/canon/快照 → {subject_key: value}。

    兼容三种形态：
      * trait 行列表：[{"key": "knowledge_history", "value": {...}}, ...]
        （persona_traits 接口返回行，或 TraitRecord 序列化）；
      * canon/快照 dict：{"subjects": {"history": {...}, ...}}；
      * 直接以科目为键的 dict：{"history": {...}, ...}。
    """
    out = {}
    if isinstance(raw, list):
        for row in raw:
            if not isinstance(row, dict):
                continue
            key = str(row.get("key") or row.get("trait_key") or "")
            value = row.get("value")
            if key.startswith("knowledge_") and isinstance(value, dict):
                subj = key.removeprefix("knowledge_")
                if subj in LA_SUBJECT_NAMES:
                    normed = _la_norm_subject_value(value)
                    if normed:
                        out[subj] = normed
        return out
    if isinstance(raw, dict):
        subjects = raw.get("subjects")
        if isinstance(subjects, dict):
            for subj, entry in subjects.items():
                if subj in LA_SUBJECT_NAMES:
                    normed = _la_norm_subject_value(entry)
                    if normed:
                        out[subj] = normed
            return out
        for subj, entry in raw.items():
            if subj in LA_SUBJECT_NAMES:
                normed = _la_norm_subject_value(entry)
                if normed:
                    out[subj] = normed
    return out


def _la_render_subject(subject_key, value):
    """单科 → 一行提示词上下文（她的看法/联想/感受进 prompt）。"""
    if not isinstance(value, dict):
        return ""
    bits = []
    level = str(value.get("level") or "").strip()
    if level:
        bits.append("程度：" + _la_clip(level, LA_FIELD_CLIP["level"]))
    her_view = str(value.get("her_view") or "").strip()
    if her_view:
        bits.append("她的看法：" + _la_clip(her_view, LA_FIELD_CLIP["her_view"]))
    associations = value.get("associations")
    if isinstance(associations, list) and associations:
        bits.append("联想：" + "；".join(
            _la_clip(item, LA_FIELD_CLIP["association"]) for item in associations[:3]
            if str(item or "").strip()))
    feeling = str(value.get("feeling") or "").strip()
    if feeling:
        bits.append("感受：" + _la_clip(feeling, LA_FIELD_CLIP["feeling"]))
    if subject_key == "japanese":
        ability = value.get("ability")
        if isinstance(ability, dict) and ability:
            marks = [label for key, label in (
                ("recognize", "识别"), ("speak_occasionally", "偶尔用"),
                ("understand", "有理解")) if ability.get(key)]
            if marks:
                bits.append("能力：" + "/".join(marks))
        phrases = value.get("phrases")
        if isinstance(phrases, list) and phrases:
            sample = []
            for phrase in phrases[:3]:
                if isinstance(phrase, dict) and phrase.get("jp"):
                    sample.append("%s（%s）" % (
                        phrase["jp"],
                        _la_clip(phrase.get("meaning"), LA_FIELD_CLIP["meaning"])))
            if sample:
                bits.append("口头禅：" + "、".join(sample))
    if not bits:
        return ""
    return "【文科·%s】%s。" % (LA_SUBJECT_NAMES.get(subject_key, subject_key),
                                "；".join(bits))


class LiberalArtsMixin:
    """文科知识画像 → 提示词上下文行（KNOWLEDGE_QA 门控，三级 fail-open）。"""

    def _liberal_arts_snapshot_path(self):
        plugin_dir = getattr(self, "plugin_dir", "") or ""
        return os.path.join(plugin_dir, "liberal_arts_snapshot.json") if plugin_dir else ""

    def _liberal_arts_canon_path(self):
        env_path = os.environ.get("LIBERAL_ARTS_CANON", "").strip()
        if env_path:
            return env_path
        plugin_dir = getattr(self, "plugin_dir", "") or ""
        if not plugin_dir:
            return ""
        candidates = (
            os.path.join(plugin_dir, "..", "DeepSeek_Harness_Amo_data", "seed",
                         "life_history", "shen_xinmo_liberal_arts.json"),
            os.path.join(plugin_dir, os.pardir, os.pardir, "DeepSeek_Harness_Amo_data",
                         "seed", "life_history", "shen_xinmo_liberal_arts.json"),
        )
        for candidate in candidates:
            if os.path.isfile(candidate):
                return candidate
        return ""

    def _liberal_arts_load_local(self):
        """tier 2/3：快照 → canon；都失败返回 {}。"""
        for path in (self._liberal_arts_snapshot_path(), self._liberal_arts_canon_path()):
            if not path or not os.path.isfile(path):
                continue
            try:
                with open(path, encoding="utf-8") as stream:
                    raw = json.load(stream)
                normed = _la_norm_traits(raw)
                if normed:
                    return normed
            except Exception as exc:  # pragma: no cover - 兜底路径
                logger.debug("[amo] 文科画像本地源读取失败 %s: %s" % (path, exc))
        return {}

    async def _liberal_arts_traits(self):
        """取画像：数据平台 → 快照 → canon；300s 缓存；全失败返回 {}。"""
        cache = getattr(self, "_liberal_arts_cache", None)
        now = time.time()
        if isinstance(cache, tuple) and cache[0] and now - cache[1] < LA_TRAITS_TTL_SECONDS:
            return cache[2]
        # tier 1：数据平台 persona_traits 接口（未暴露则静默跳过）。
        try:
            mem = self._data_mem() if hasattr(self, "_data_mem") else None
            func = getattr(mem, "persona_traits", None) if mem is not None else None
            if callable(func):
                bot_id = self._data_bot_id() if hasattr(self, "_data_bot_id") else ""
                timeout = 5.0
                if hasattr(self, "cfg_float"):
                    try:
                        timeout = max(1.0, self.cfg_float("data_call_timeout_seconds", 15.0))
                    except Exception:
                        pass
                rows = await asyncio.wait_for(func(bot_id), timeout=timeout)
                normed = _la_norm_traits(rows)
                if normed:
                    self._liberal_arts_cache = (now, now, normed)
                    return normed
        except Exception as exc:
            logger.debug("[amo] 文科画像数据平台读取失败: %s" % exc)
        # tier 2/3：本地快照 / canon。
        normed = self._liberal_arts_load_local()
        if normed:
            self._liberal_arts_cache = (now, now, normed)
        return normed

    async def _liberal_arts_context_lines(self, query=""):
        """问文科题时注入她的理解/联想/感受；非知识题或全失败返回 []。"""
        try:
            hits = _la_subject_hits(query or "")
            if not hits:
                return []
            traits = await self._liberal_arts_traits()
            if not traits:
                return []
            lines = []
            for subj in hits:
                line = _la_render_subject(subj, traits.get(subj))
                if line:
                    lines.append(line)
            return lines[:LA_MAX_SUBJECTS]
        except Exception as exc:
            logger.debug("[amo] 文科画像上下文生成失败: %s" % exc)
            return []