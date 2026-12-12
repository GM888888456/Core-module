# -*- coding: utf-8 -*-
"""规则层：判断「这是不是可长期复用的知识」，并给出分类/主题/置信度。

P3 的第一道闸门，也是最重要的一道。之所以**不先问模型**：

- 每条消息都调一次模型 = 输入 token 直接翻倍，违背「不把知识库变成新的长提示词系统」；
- 人物事实（他的生日、他的工作、他的猫）本来就不该进 AKC，用规则拦比让模型"自觉"可靠；
- 规则能给出**可解释的拒绝理由**（person_fact / too_short / question），
  这些理由会写进 learning_events，排查"为什么没学到"时直接看得到。

模型只在 P5 之后作为「规则拿不准时」的可选补充，且默认关。
"""

from __future__ import annotations

import re

__all__ = [
    "classify",
    "infer_topic",
    "is_person_fact",
    "is_question",
    "looks_like_knowledge",
    "reject_reason",
]

# ── 人称与「他的私事」领域词 ──────────────────────────────────────
_SELF = ("我", "你", "他", "她", "咱", "俺", "自己", "人家")
_PERSON_DOMAIN = (
    "脸", "头疼", "胃", "牙", "腰", "腿", "脚", "嗓子", "病", "疼", "痛", "发烧", "感冒",
    "工作", "上班", "下班", "加班", "公司", "学校", "大学", "家", "住", "搬", "生日",
    "年龄", "岁", "电话", "手机", "地址", "爸爸", "妈妈", "爸", "妈", "老公", "老婆",
    "妻子", "丈夫", "孩子", "儿子", "女儿", "猫", "狗", "宠物", "工资", "收入", "存款",
    "贷款", "体重", "身高", "衣服", "鞋", "面试", "入职", "离职", "请假", "出差",
    "旅游", "心情", "生气", "难过", "开心", "喜欢", "讨厌", "爱吃", "想吃", "睡不着",
    "失眠", "吃药", "看病", "挂号", "住院",
)
_PERSON_RE = re.compile("|".join(re.escape(word) for word in _PERSON_DOMAIN))

#: 这些来源是「资料」而不是「聊天」，人物闸门放宽（其余仍然拦）
MATERIAL_SOURCES = ("tool", "document", "web", "code_repository", "external_api",
                    "task_result", "user_confirmed")
#: 2026-12-04：聊天原文入口。它只收「看起来像知识」的句子，所以人物闸门按资料
#: 来源处理（人称 + 私事领域词同时出现才拦），否则「我觉得 SQLite 的 WAL…」
#: 这类句子永远进不了知识库——两天只学到两条餐饮记录就是这么来的。
CHAT_KNOWLEDGE_SOURCES = ("chat_message",)
#: 放宽来源（人物闸门 = has_self and has_domain）
RELAXED_SOURCES = MATERIAL_SOURCES + CHAT_KNOWLEDGE_SOURCES

_QUESTION_RE = re.compile(r"(吗|呢|么|？|\?)\s*$")
_FILLER_RE = re.compile(r"^(哈+|嘿+|嗯+|哦+|在吗|在不在|早|早安|晚安|午安|好家伙|草|笑死)+[。！!…]*$")
_TECH_HINT = re.compile(
    r"(数据库|索引|缓存|并发|线程|进程|内存|磁盘|网络|协议|接口|框架|插件|版本|编译|部署"
    r"|容器|镜像|日志|配置|算法|代码|脚本|函数|变量|异常|系统|服务器|端口|域名|证书"
    r"|加密|哈希|查询|事务|字段|模式|原理|定义|公式|步骤|原因|区别|作用|表示|意味着"
    r"|[A-Za-z]{2,}\d*|\d+\.\d+(\.\d+)?|\d+\s*(GB|MB|KB|ms|秒|分钟|小时|年|月|日|元|%))")

_CATEGORY_RULES = (
    ("technical", (
        "数据库", "索引", "缓存", "并发", "线程", "进程", "内存", "磁盘", "网络", "协议",
        "接口", "框架", "插件", "编译", "部署", "容器", "镜像", "日志", "配置", "算法",
        "代码", "脚本", "函数", "变量", "异常", "服务器", "端口", "域名", "证书", "加密",
        "哈希", "查询", "事务", "字段", "系统", "Linux", "Python", "SQLite", "HTTP", "API",
        "JSON", "WAL", "FTS", "Git", "Docker",
    )),
    ("science", (
        "物理", "化学", "生物", "数学", "公式", "实验", "粒子", "细胞", "基因", "细菌",
        "病毒", "原子", "分子", "能量", "重力", "光速", "临床试验", "剂量", "药物",
        "骨密度", "维生素",
    )),
    ("history", ("朝代", "皇帝", "战争", "条约", "世纪", "历史", "公元前", "革命", "帝国", "王朝")),
    ("culture", ("习俗", "节日", "方言", "成语", "诗", "小说", "电影", "音乐", "绘画",
                 "宗教", "礼仪", "传说")),
    ("world", ("集团", "公司", "组织", "城市", "国家", "总部", "部门", "编制", "族谱", "家族")),
    ("language", ("语法", "词性", "读音", "发音", "英文", "中文", "日语", "翻译", "单词", "句法")),
    ("skill", ("步骤", "方法", "流程", "技巧", "操作", "教程", "怎么做")),
)

_STOP_PREFIX = ("他说", "她说", "我觉得", "你知道", "其实", "然后", "所以", "但是", "而且")
_TOPIC_CUT = re.compile("(可以|能够|保证|支持|允许|需要|使用|分为|包括|意味着|会|能|是|的|了|在|于|与|和|或)")


def is_question(text: str) -> bool:
    return bool(_QUESTION_RE.search(str(text or "").strip()))


def is_person_fact(text: str, source_type: str = "") -> bool:
    """判断是不是「关于某个人的事实」。

    聊天来源：只要出现人称 + 私事领域词（或直接以人称开头）就算人物事实。
    资料类来源（工具/文档/网页/代码）：只有同时出现人称和私事词才拦——
    否则「临床剂量」这种带「病/药」字的知识会被误杀。
    """
    body = str(text or "").strip()
    if not body:
        return False
    has_self = any(word in body for word in _SELF)
    has_domain = bool(_PERSON_RE.search(body))
    if str(source_type or "") in RELAXED_SOURCES:
        return has_self and has_domain
    if has_self and has_domain:
        return True
    return body[0] in _SELF


def looks_like_knowledge(text: str) -> bool:
    """除了人称/长短之外，还得有一点「可复用」的样子。"""
    body = str(text or "").strip()
    if not body:
        return False
    if _FILLER_RE.match(body):
        return False
    if _TECH_HINT.search(body):
        return True
    # 没有术语也应允许「陈述句」：字数够、有判断词、不像寒暄
    if len(body) >= 16 and re.search(r"(是|指|属于|包括|分为|意味着|叫做|简称|原理|原因)", body):
        return True
    return False


def reject_reason(text: str, source_type: str = "", min_chars: int = 8) -> str:
    """返回拒绝原因（空串 = 可以入库）。reason 会写进 learning_events。"""
    body = str(text or "").strip()
    if not body:
        return "empty"
    if body.startswith("【照片】") or body.startswith("【"):
        return "marker"
    if len(body) < int(min_chars):
        return "too_short"
    if is_question(body):
        return "question"
    if str(source_type or "") == "world_reference":
        # 世界观词条是权威数据，AKC 只引用、不复制正文（边界约束 3）
        return "world_reference"
    if is_person_fact(body, source_type):
        return "person_fact"
    if not looks_like_knowledge(body):
        return "low_value"
    return ""


def infer_topic(text: str) -> str:
    """主题：优先英文术语（SQLite / WAL），否则取最长的中文片段。"""
    body = str(text or "")
    # 英文术语至少 3 个字符：SQLite / WAL / FTS5 要，"IU""D" 这种单位不要
    latin = [token for token in re.findall(r"[A-Za-z][A-Za-z0-9_.+#-]{2,30}", body)]
    if latin:
        return latin[0].lower()[:32]
    for prefix in _STOP_PREFIX:
        if body.startswith(prefix):
            body = body[len(prefix):]
    cjk = re.findall(r"[\u4e00-\u9fff]{2,}", body)
    if not cjk:
        return ""
    longest = max(cjk, key=len)
    # 在动词/助词处截断：「数据库事务可以保证…」→「数据库事务」
    longest = re.split(_TOPIC_CUT, longest)[0] or longest
    return longest[:10]


def classify(text: str) -> dict:
    """规则分类：返回 category/topic/title/summary/confidence/reason。"""
    body = str(text or "").strip()
    category = "general"
    hits = []
    for name, words in _CATEGORY_RULES:
        matched = [word for word in words if word in body]
        if matched:
            category = name
            hits = matched
            break
    topic = infer_topic(body)
    title = body[:40]
    summary = body[:120]

    confidence = 0.30
    if hits:
        confidence += 0.15
    if topic:
        confidence += 0.10
    if _TECH_HINT.search(body):
        confidence += 0.10
    if re.search(r"\d", body):
        confidence += 0.05
    if len(body) >= 60:
        confidence += 0.05
    return {
        "category": category,
        "topic": topic,
        "title": title,
        "summary": summary,
        "confidence": round(min(0.75, confidence), 2),
        "reason": "rule:" + (",".join(hits[:3]) if hits else "statement"),
    }
