# -*- coding: utf-8 -*-
"""Amo 终端 · 文科生语音（knowledge_voice：答知识题带她自己的理解，不是百科复读）。

2026-12-06 用户设定（rsync 灾害后重建，原实现无备份）：她（文科生）对
历史/地理/生物/语文/日语有底子，且每科带她自己的理解——her_view（观点）/
associations（联想）/ feeling（感受），日语另带 ability/phrases。答知识题时
内化成自己的话：先给结论，再带观点/联想/感受（行为规则在 core_rules
「knowledge_qa」一条里只写一份，这里只管科目内容注入）。

数据源（按序 fail-open，任一级失败逐级降级，全失败返回 []，绝不阻塞）：
  1. 数据平台 persona_traits（trait_key=knowledge_<subject>；由数据仓库
     tools/seed_liberal_arts.py 从 seed/life_history/shen_xinmo_liberal_arts.json
     播种，GROWTH/SLOW_DRIFT；经 persona_client GET /v1/persona/state 取回）；
  2. 画像快照 JSON（LIBERAL_ARTS_KNOWLEDGE_PROFILE 格式）：env
     AMO_LIBERAL_ARTS_SEED / LIBERAL_ARTS_CANON → 插件 data/liberal_arts_profile.json
     → 插件根 liberal_arts_snapshot.json → repo canon 路径。

只在知识题注入：问题命中科目关键词才生成上下文行（与 trait 的
contexts=["KNOWLEDGE_QA"] 一致），日常闲聊不塞画像，保持提示词精简。

供 context.py / reply.py 使用::

    from . import knowledge_voice
    lines = await knowledge_voice.context_lines(text)   # [] 表示非知识题/无画像
"""
from __future__ import annotations

try:  # pragma: no cover - 宿主环境差异
    from astrbot.api import logger
except Exception:  # pragma: no cover
    import logging
    logger = logging.getLogger("amo_terminal")

import json
import os
import re

# 科目固定顺序（与 seed_liberal_arts.py SUBJECT_ORDER / 画像 trait_key 一致）。
SUBJECT_ORDER = ("history", "geography", "biology", "chinese", "japanese")
TRAIT_KEY_PREFIX = "knowledge_"

# 每条消息最多注入两科，避免把提示词撑肥。
MAX_SUBJECTS = 2

# 日语假名（平假名/片假名）：出现即认为与日语相关（她需能识别）。
JP_TEXT_RE = re.compile(r"[\u3040-\u30ff]+")

# 科目识别（顺序即优先级：日语先判，含假名的消息不再误伤其他科）。
SUBJECT_PATTERNS = [
    ("japanese", re.compile(
        r"(日语|日文|五十音|平假名|片假名|训读|音读|敬语|御茶水|动漫台词)|[\u3040-\u30ff]"
    )),
    ("history", re.compile(
        r"(历史|朝代|王朝|皇帝|帝王|唐朝|宋朝|元朝|明朝|清朝|秦朝|汉朝|隋朝"
        r"|古代史|近代史|现代史|二战|世界大战|鸦片战争|辛亥革命|戊戌变法|安史之乱|贞观|康乾)"
    )),
    ("geography", re.compile(
        r"(地理|地形|地貌|气候|地图|等高线|纬度|经度|山脉|河流|洋流|板块|地震|喀斯特"
        r"|盘山路|回南天|省份|哪个省|贵州)"
    )),
    ("biology", re.compile(
        r"(生物|细胞|基因|遗传|DNA|神经递质|多巴胺|血清素|肾上腺素|激素|进化"
        r"|光合作用|呼吸作用|消化|免疫|蛋白质|酶|脑电波|睡眠周期)"
    )),
    ("chinese", re.compile(
        r"(语文|诗词|古诗|古文|文言文|散文|修辞|成语|造句|阅读理解|词牌"
        r"|李白|杜甫|白居易|苏轼|辛弃疾|李清照|陆游|王维|鲁迅|朱自清|老舍|巴金)"
    )),
]

# 画像缺失时的内置日语口头禅默认（canon/画像在时以画像 phrases 为准）。
DEFAULT_JP_PHRASES = (
    ("そだね", "可不是嘛"),
    ("まじで", "真的假的"),
    ("なるほど", "原来如此"),
)

_PLUGIN_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# 本地画像候选路径（平台 trait 不可用时的 fail-open 兜底）。
_SNAPSHOT_PATHS = (
    os.path.join(_PLUGIN_DIR, "data", "liberal_arts_profile.json"),
    os.path.join(_PLUGIN_DIR, "liberal_arts_snapshot.json"),
)
_REPO_CANON = (
    "/root/Documents/deepseek-harness/default-workspace/amo/"
    "DeepSeek_Harness_Amo_data/seed/life_history/shen_xinmo_liberal_arts.json"
)


# ---------------------------------------------------------------------------
# 纯函数：科目识别
# ---------------------------------------------------------------------------
def detect_subjects(text):
    """从消息文本识别涉及的知识科目（去重、保序、最多 MAX_SUBJECTS 科）。"""
    text = text or ""
    if not text.strip():
        return []
    found = []
    for key, pattern in SUBJECT_PATTERNS:
        if pattern.search(text):
            found.append(key)
    return found[:MAX_SUBJECTS]


def has_japanese_text(text):
    """消息里是否出现日语假名（她需要能识别）。"""
    return bool(JP_TEXT_RE.search(text or ""))


# ---------------------------------------------------------------------------
# 画像解析：平台 traits / 本地 JSON → {subject_key: value}
# ---------------------------------------------------------------------------
def _valid_subject_value(value):
    return isinstance(value, dict) and bool(str(value.get("her_view") or "").strip())


def profile_from_traits(traits):
    """persona.traits（to_dict 形状或行形状）→ {subject_key: value}；不认识 → {}。"""
    subjects = {}
    if not isinstance(traits, list):
        return subjects
    for item in traits:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or item.get("trait_key") or "")
        if not key.startswith(TRAIT_KEY_PREFIX):
            continue
        subj_key = key[len(TRAIT_KEY_PREFIX):]
        if subj_key not in SUBJECT_ORDER:
            continue
        value = item.get("value")
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except Exception:
                continue
        if _valid_subject_value(value):
            subjects[subj_key] = value
    return subjects


def profile_from_file(path):
    """读 LIBERAL_ARTS_KNOWLEDGE_PROFILE JSON；缺失/坏格式 → {}（fail-open）。"""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    subjects = data.get("subjects")
    if not isinstance(subjects, dict):
        return {}
    clean = {}
    for subj_key, value in subjects.items():
        if subj_key in SUBJECT_ORDER and _valid_subject_value(value):
            clean[subj_key] = value
    return clean


def find_profile_file():
    """按 env → 插件快照 → repo canon 的顺序找第一个存在的画像文件。"""
    candidates = [
        str(os.environ.get("AMO_LIBERAL_ARTS_SEED", "") or "").strip(),
        str(os.environ.get("LIBERAL_ARTS_CANON", "") or "").strip(),
    ]
    candidates.extend(_SNAPSHOT_PATHS)
    candidates.append(_REPO_CANON)
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return ""


async def _platform_profile():
    """数据平台 persona traits（persona_client fail-open 链）；失败 → {}。"""
    _pc = None
    try:
        from . import persona_client as _pc
    except Exception:
        try:
            import persona_client as _pc  # type: ignore
        except Exception:
            _pc = None
    if _pc is None:
        return {}
    try:
        state = await _pc.get_persona_state()
        if isinstance(state, dict):
            persona = state.get("persona") or {}
            return profile_from_traits(persona.get("traits"))
    except Exception as exc:
        logger.debug("[amo-kvoice] persona traits 不可达（正常答）: %s" % exc)
    return {}


async def get_profile():
    """画像解析总入口：平台 traits 优先，本地 JSON 兜底；都无 → {}（fail-open）。"""
    subjects = await _platform_profile()
    if subjects:
        return subjects
    path = find_profile_file()
    if path:
        return profile_from_file(path)
    return {}


# ---------------------------------------------------------------------------
# 提示词行组装（行为规则在 core_rules「knowledge_qa」，这里只给科目内容）
# ---------------------------------------------------------------------------
def subject_line(subj_key, value):
    """一科一行：底子＋her_view（观点）＋associations（联想）＋feeling（感受）。"""
    if not _valid_subject_value(value):
        return ""
    names = {"history": "历史", "geography": "地理", "biology": "生物",
             "chinese": "语文", "japanese": "日语"}
    name = str(value.get("name") or "").strip() or names.get(subj_key, subj_key)
    level = str(value.get("level") or "").strip()
    her_view = str(value.get("her_view") or "").strip()
    associations = [str(a).strip() for a in (value.get("associations") or []) if str(a).strip()]
    feeling = str(value.get("feeling") or "").strip()
    bits = ["【你对%s的理解】" % name]
    if level:
        bits.append("底子：" + level + "。")
    if her_view:
        bits.append(her_view)
    if associations:
        bits.append("你的联想：" + "；".join(associations) + "。")
    if feeling:
        bits.append(feeling + "。")
    return "".join(bits)


def _japanese_phrases(value):
    phrases = value.get("phrases") if isinstance(value, dict) else None
    items = []
    if isinstance(phrases, list):
        for p in phrases:
            if isinstance(p, dict) and p.get("jp"):
                jp = str(p["jp"]).strip()
                meaning = str(p.get("meaning") or "").strip()
                items.append(jp + ("=" + meaning if meaning else ""))
    if not items:
        items = [jp + "=" + meaning for jp, meaning in DEFAULT_JP_PHRASES]
    return "、".join(items[:3])


def japanese_note(profile_subjects):
    """日语输入/日语题：她懂日语，可偶尔带一两个熟悉的词（一句以内，不卖弄）。"""
    value = (profile_subjects or {}).get("japanese") or {}
    return (
        "【日语】你懂日语（留学御茶水女子大学期间日常使用），听得懂也读得懂；"
        "回应可偶尔顺口带一两个熟悉的词（" + _japanese_phrases(value) + "），"
        "一句以内，不整段卖弄、不刻意表演。"
    )


async def context_lines(text):
    """知识题 → 她的理解/联想/感受提示行；非知识题或无画像 → []（fail-open）。"""
    try:
        text = text or ""
        subjects = detect_subjects(text)
        jp_input = has_japanese_text(text)
        if not subjects and not jp_input:
            return []
        profile_subjects = await get_profile()
        if not profile_subjects:
            return []  # 画像缺失 → 正常答（core_rules 知识题规则仍在）
        lines = []
        for subj_key in subjects:  # detect_subjects 已保序去重
            line = subject_line(subj_key, profile_subjects.get(subj_key))
            if line:
                lines.append(line)
        if jp_input or "japanese" in subjects:
            lines.append(japanese_note(profile_subjects))
        return lines
    except Exception as exc:  # 兜底 fail-open：绝不因画像问题阻断回复
        logger.debug("[amo-kvoice] 知识画像注入异常（正常答）: %s" % exc)
        return []