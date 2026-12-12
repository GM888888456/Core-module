# -*- coding: utf-8 -*-
"""按「语言模态」认机器人（2026-12-01 重做）。

旧版五特征加权（旁白 / 口癖尾 / 助手腔 / 标点是否规整 / 自称）整块删除：
那些只能算偶然的语言现象，不能当身份判据，也不再继续加正则、不再调权重，
不再有 ``rule_score >= 0.30 => bot`` 这种逻辑。

现在这个模块只做五件事：

1. 收集消息（从调用方给的 rows 里挑出这个账号自己的文本）；
2. 清洗消息（图片 / 表情 / @ / 卡片 / 撤回提示 / 系统提示全部剔除）；
3. 组织匿名样本（只有「账号 A」和编号，没有昵称、QQ 号、群名）；
4. 调用语言模态分类器（botstyle_classifier，独立任务，不加载人格）；
5. 保存分类结果（bot_type / confidence / sample_count / classified_at / last_checked）。

判断对象是「这个账号长期表现出来的语言行为模式更像真人，还是 AI 陪伴/角色
机器人，还是程序自动播报」，不是单条消息。样本不足 20 条不正式分类；
20~29 条只做第一次判断；30 条以上正常判断；最多取最近 40 条纯文本。

人工 whitelist / blacklist 永远优先于模型。
分类器任何失败（429/402/403/5xx/timeout/JSON 解析失败）都降级为 unknown，
绝不「默认机器人」，也不影响 Amo 正常聊天。
"""
from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timedelta, timezone

try:
    from astrbot.api import logger
except Exception:  # pragma: no cover - 单元测试/脱框架运行
    logger = logging.getLogger("amo_terminal")

try:
    from .botstyle_classifier import classify as classify_language
except ImportError:  # 直接按文件加载时
    from botstyle_classifier import classify as classify_language  # type: ignore

try:
    from . import bots as _bots
except ImportError:  # 直接按文件加载时
    import bots as _bots  # type: ignore


# ---------------------------------------------------------------- 规则常量

#: 少于这么多条纯文本：不进行正式分类
MIN_SAMPLES = 20

#: 第二次及以后的判断，至少要这么多条纯文本
NORMAL_SAMPLES = 30

#: 最多取最近这么多条纯文本
MAX_SAMPLES = 40

#: 确认阈值：ai_companion / automated_bot >= 0.90 才进 known_bots
CONFIRM_CONFIDENCE = 0.90

#: 疑似阈值：0.75~0.89 只记疑似，不进 known_bots
SUSPECT_CONFIDENCE = 0.75

#: 疑似账号 24 小时后重新判断
SUSPECT_RECHECK_SECONDS = 24 * 3600

#: 已判断过的账号，再累计这么多条新消息才允许重新评估
RECHECK_NEW_MESSAGES = 30

#: 已记录为真人倾向的账号，攒到 50 条新消息再看（省模型调用，仍可被推翻）
HUMAN_RECHECK_NEW_MESSAGES = 50

#: 同一个账号最多 6 小时取样一次（分类失败也不会被反复重试）
MIN_CHECK_INTERVAL = 6 * 3600

#: 还没凑够样本时，半小时看一次，够 20 条就尽快判
COLLECT_CHECK_INTERVAL = 30 * 60

#: 单条文本太长的截断（保留语言形态，不塞爆上下文）
MAX_TEXT_CHARS = 160

#: 记录时间用北京时间，和人看日志的习惯一致
_TZ = timezone(timedelta(hours=8))

#: 分类结果保存在这里（每个 uid 一条，含 last_checked / next_check）
CLASSIFICATION_KEY = "bot_classifications"


# ---------------------------------------------------------------- 清洗

#: QQ 的 @ 是「@昵称(QQ号)」；先把整段抹掉，匿名样本里不许出现提及
_MENTION = re.compile(r"@[^\s@]{0,40}?\(\d{5,}\)")

#: 剩下没有 QQ 号的 @昵称（欢迎语、通知里常见）
_BARE_AT = re.compile(r"@[^\s@,，。！？!?、:：;；]{1,30}")

#: [图片] / [表情包:xx] / [图注：xx] / 【卡片】 这类占位与图注
_BRACKET = re.compile(r"\[[^\[\]]{0,80}\]|【[^【】]{0,80}】")

#: 整条就是系统提示 / 撤回提示的，不算语言样本
_SYSTEM_LINE = re.compile(
    r"^.{0,30}(?:撤回了一条消息|加入了?群聊?|退出了?群聊?|被移出(?:了)?群聊?"
    r"|修改了群名|设置了?群公告)$"
)

#: 平台发来的账号提示（不是这个人说的话）
_PLATFORM_NOTICE = re.compile(
    r"^(?:你|您)(?:已被|已经被|被|暂时被).{0,20}(?:限制|禁言|移出|踢出|屏蔽).{0,12}$"
)

_WHITESPACE = re.compile(r"\s+")


def clean_text(text):
    """清洗一条消息；洗成空就返回空字符串（= 丢弃）。"""
    value = str(text or "").strip()
    if not value:
        return ""
    value = _MENTION.sub(" ", value)
    value = _BARE_AT.sub(" ", value)
    value = _BRACKET.sub(" ", value)
    value = value.replace("\u200b", " ").replace("\xa0", " ")
    value = _WHITESPACE.sub(" ", value).strip(" @")
    if not value or _SYSTEM_LINE.match(value) or _PLATFORM_NOTICE.match(value):
        return ""
    return value[:MAX_TEXT_CHARS]


def _chronological(rows):
    """把 rows 变成「旧 → 新」；记忆库给的是新 → 旧，本地库给的是旧 → 新。"""
    items = list(rows or [])
    ids = []
    for row in items:
        if isinstance(row, dict):
            try:
                ids.append(int(row.get("id") or 0))
            except Exception:
                ids.append(0)
    if len(ids) >= 2 and ids[0] > ids[-1]:
        items.reverse()
    return items


def collect_texts(rows, uid=""):
    """从消息行里挑出这个账号自己的纯文本，清洗后取最近 MAX_SAMPLES 条。"""
    target = str(uid or "").strip()
    out = []
    for row in _chronological(rows):
        if isinstance(row, dict):
            role = str(row.get("role") or "user").lower()
            if role in ("bot", "assistant"):
                continue
            row_uid = str(row.get("uid") or "").strip()
            if target and row_uid and row_uid != target:
                continue
            text = row.get("content")
        else:
            text = row
        cleaned = clean_text(text)
        if cleaned:
            out.append(cleaned)
    return out[-MAX_SAMPLES:]


def latest_msg_id(rows):
    """这批消息里最大的消息 id；没有 id 就返回 0。"""
    best = 0
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        try:
            best = max(best, int(row.get("id") or 0))
        except Exception:
            pass
    return best


def new_message_count(rows, last_id):
    """上次判断之后又来了多少条（用于「累计 30 条新消息再评估」）。"""
    try:
        last = int(last_id or 0)
    except Exception:
        last = 0
    if last <= 0:
        return 0
    count = 0
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        try:
            if int(row.get("id") or 0) > last:
                count += 1
        except Exception:
            pass
    return count


# ---------------------------------------------------------------- 匿名样本

def sample_block(texts):
    """把纯文本组织成匿名样本：只有「账号 A」和编号。"""
    lines = ["账号 A：", ""]
    for index, text in enumerate(texts or [], 1):
        lines.append("%d. %s" % (index, str(text)))
    return "\n".join(lines)


def low_information(texts):
    """样本是不是「嗯 / 好的 / 哈哈」这种低信息量。

    这种账号即使攒到 20 条也不该硬判：重复率高、句子极短，
    模型很容易把「机械重复」误读成自动播报。直接返回 unknown，
    不浪费一次模型调用，也不会误伤真人。
    """
    items = list(texts or [])
    if len(items) < MIN_SAMPLES:
        return False
    total = float(len(items))
    unique = len(set(items)) / total
    short = sum(1 for item in items if len(item) <= 4) / total
    return unique <= 0.50 and short >= 0.85


# ---------------------------------------------------------------- 判定与状态

def verdict(result):
    """把分类器结果落到四种处理：confirmed / suspected / human / unknown。"""
    kind = str((result or {}).get("type") or "unknown")
    try:
        confidence = float((result or {}).get("confidence") or 0)
    except Exception:
        confidence = 0.0
    if kind in ("ai_companion", "automated_bot"):
        if confidence >= CONFIRM_CONFIDENCE:
            return "confirmed"
        if confidence >= SUSPECT_CONFIDENCE:
            return "suspected"
        return "unconfirmed"
    if kind == "human":
        return "human" if confidence >= CONFIRM_CONFIDENCE else "unknown"
    return "unknown"


def recently_checked(store, uid, now=None):
    """便宜版节流：只读一条 kv，决定要不要去拉这个账号的消息。

    放在拉消息之前调用；否则群里每来一条消息都要查一次记忆库。
    """
    current = float(now if now is not None else time.time())
    uid = str(uid or "").strip()
    if not uid or store is None:
        return False
    registered = _kv(store, CLASSIFICATION_KEY, {})
    record = registered.get(uid) if isinstance(registered, dict) else None
    if not isinstance(record, dict):
        return False
    status = str(record.get("status") or "")
    if status == "confirmed":
        known = _kv(store, _bots.KNOWN_KEY, {})
        return isinstance(known, dict) and uid in known
    try:
        last_checked = float(record.get("last_checked_ts") or 0)
    except Exception:
        last_checked = 0.0
    interval = COLLECT_CHECK_INTERVAL if status == "collecting" else MIN_CHECK_INTERVAL
    if last_checked and current - last_checked < interval:
        return True
    if status == "suspected":
        try:
            next_check = float(record.get("next_check_ts") or 0)
        except Exception:
            next_check = 0.0
        if current < next_check:
            return True
    return False


def should_check(record, sample_count, new_count, now):
    """这时候该不该调分类器。返回 (bool, 原因)。"""
    if record:
        try:
            last_checked = float(record.get("last_checked_ts") or 0)
        except Exception:
            last_checked = 0.0
        status = str(record.get("status") or "")
        interval = COLLECT_CHECK_INTERVAL if status == "collecting" else MIN_CHECK_INTERVAL
        if last_checked and now - last_checked < interval:
            return False, "throttled"
        if status == "confirmed":
            return False, "confirmed"
        if status == "suspected":
            try:
                next_check = float(record.get("next_check_ts") or 0)
            except Exception:
                next_check = 0.0
            if now < next_check:
                return False, "wait_suspect"
    if sample_count < MIN_SAMPLES:
        return False, "too_few"
    if not record:
        return True, "first"
    status = str(record.get("status") or "")
    if status == "collecting":
        return True, "enough"          # 20~29 条也允许第一次判断
    if status == "suspected":
        return True, "recheck_suspect"  # 24 小时到了就重看，不卡 30 条
    if sample_count < NORMAL_SAMPLES:
        return False, "too_few_recheck"
    if status == "human" and new_count >= HUMAN_RECHECK_NEW_MESSAGES:
        return True, "recheck_human"
    if new_count >= RECHECK_NEW_MESSAGES:
        return True, "recheck_new"
    return False, "wait_new"


def _iso(ts):
    try:
        return datetime.fromtimestamp(float(ts), _TZ).isoformat(timespec="seconds")
    except Exception:
        return ""


def _kv(store, key, default=None):
    try:
        return store.kv_get(key, default)
    except Exception:
        return default


def _save_kv(store, key, value):
    try:
        store.kv_set(key, value)
        return True
    except Exception as exc:
        logger.debug("[amo] 保存 %s 失败: %s" % (key, exc))
        return False


async def observe(store, llm, uid, name, rows, umo="", now=None):
    """一次完整的语言模态观察：收集 → 清洗 → 匿名 → 分类 → 保存。

    ``store`` 需要 kv_get / kv_set；``llm`` 需要 async chat_raw(...)。
    返回 {"uid","status","type","confidence","sample_count","reason"}。
    任何异常都不外抛（调用方在消息链路里，不能影响聊天）。
    """
    current = float(now if now is not None else time.time())
    uid = str(uid or "").strip()
    base = {"uid": uid, "status": "skipped", "type": "unknown",
            "confidence": 0.0, "sample_count": 0, "reason": ""}
    if not uid or store is None or llm is None:
        return dict(base, reason="缺少账号或模型")

    # 人工结果永远优先：whitelist 连 BOT_IDS 都能盖掉
    whitelist = _kv(store, _bots.WHITELIST_KEY, {})
    if isinstance(whitelist, dict) and uid in whitelist:
        return dict(base, status="whitelisted")
    blacklist = _kv(store, _bots.BLACKLIST_KEY, {})
    if isinstance(blacklist, dict) and uid in blacklist:
        return dict(base, status="blacklisted")

    # 已经确认的机器人不用再看
    known = _kv(store, _bots.KNOWN_KEY, {})
    if isinstance(known, dict) and uid in known:
        record = known.get(uid)
        if not isinstance(record, dict) or str(record.get("type") or "") != "human":
            return dict(base, status="known")

    registered = _kv(store, CLASSIFICATION_KEY, {})
    if not isinstance(registered, dict):
        registered = {}
    record = registered.get(uid)
    if not isinstance(record, dict):
        record = None
    # 手动从 known_bots 里删掉 = 撤销确认；别被旧的 confirmed 状态卡死
    if (record and str(record.get("status") or "") == "confirmed"
            and not (isinstance(known, dict) and uid in known)):
        record = dict(record)
        record["status"] = "collecting"

    texts = collect_texts(rows, uid)
    sample_count = len(texts)
    base["sample_count"] = sample_count
    new_count = new_message_count(rows, (record or {}).get("last_msg_id"))

    ok, reason = should_check(record, sample_count, new_count, current)
    if not ok:
        # 样本不够 / 等新消息时，把「这次看过」记下来，
        # 收集期 30 分钟、已判断过的 6 小时内不再查库。
        # 只更新 last_checked，不动 last_msg_id，免得把「新消息」计数冲掉。
        if reason in ("too_few", "wait_new"):
            saved = dict(record or {})
            status = str(saved.get("status") or "collecting")
            saved.update({
                "name": str(name or "").strip(),
                "type": str(saved.get("type") or "unknown"),
                "bot_type": str(saved.get("bot_type") or "unknown"),
                "confidence": float(saved.get("confidence") or 0),
                "reason": str(saved.get("reason") or ""),
                "sample_count": sample_count,
                "last_checked": _iso(current),
                "last_checked_ts": current,
                "status": status,
            })
            if status == "collecting":
                saved["last_msg_id"] = latest_msg_id(rows)
            registered[uid] = saved
            _save_kv(store, CLASSIFICATION_KEY, registered)
        return dict(base, status="skipped", reason=reason)

    # 低信息量：允许 unknown，不许因为「重复得像机器」就判机器人
    if low_information(texts):
        updated = {
            "name": str(name or "").strip(),
            "type": "unknown",
            "bot_type": "unknown",
            "confidence": 0.0,
            "reason": "只有「嗯/好的/哈哈」这类低信息量发言，无法判断",
            "sample_count": sample_count,
            "classified_at": _iso(current),
            "classified_ts": current,
            "last_checked": _iso(current),
            "last_checked_ts": current,
            "last_msg_id": latest_msg_id(rows),
            "status": "unknown",
            "next_check_ts": 0,
        }
        registered[uid] = updated
        _save_kv(store, CLASSIFICATION_KEY, registered)
        logger.debug("[amo] 语言模态低信息量，先不判：%s（%s）n=%d"
                     % (name or uid, uid, sample_count))
        return dict(base, status="unknown", reason=updated["reason"])

    try:
        result = await classify_language(llm, umo, texts)
    except Exception as exc:
        # 分类器再稳也可能出意外；这里兜底，绝不影响聊天
        logger.debug("[amo] 语言模态分类异常: %s" % exc)
        result = {"type": "unknown", "confidence": 0.0,
                  "reason": "分类器异常：%s" % type(exc).__name__}
    kind = str(result.get("type") or "unknown")
    try:
        confidence = float(result.get("confidence") or 0)
    except Exception:
        confidence = 0.0
    decision = verdict(result)
    brief = str(result.get("reason") or "")[:160]

    updated = {
        "name": str(name or "").strip(),
        "type": kind,
        "bot_type": kind,
        "confidence": confidence,
        "reason": brief,
        "sample_count": sample_count,
        "classified_at": _iso(current),
        "classified_ts": current,
        "last_checked": _iso(current),
        "last_checked_ts": current,
        "last_msg_id": latest_msg_id(rows),
        "status": decision,
        "next_check_ts": (current + SUSPECT_RECHECK_SECONDS
                          if decision == "suspected" else 0),
    }
    # 模型调用有 await，期间别的号可能也写了 kv；落盘前重读，避免互相覆盖
    registered = _kv(store, CLASSIFICATION_KEY, {})
    if not isinstance(registered, dict):
        registered = {}
    registered[uid] = updated
    _save_kv(store, CLASSIFICATION_KEY, registered)

    if decision == "confirmed":
        known = _kv(store, _bots.KNOWN_KEY, {})
        known = known if isinstance(known, dict) else {}
        known[uid] = {
            "name": str(name or "").strip() or uid,
            "why": "语言模态 %s %.2f：%s" % (kind, confidence, brief),
            "ts": int(current),
            "type": kind,
            "bot_type": kind,
            "confidence": confidence,
            "sample_count": sample_count,
            "classified_at": updated["classified_at"],
            "last_checked": updated["last_checked"],
            "source": "language_model",
        }
        _save_kv(store, _bots.KNOWN_KEY, known)
        logger.info("[amo] 语言模态确认机器人：%s（%s）type=%s conf=%.2f n=%d %s"
                    % (name or uid, uid, kind, confidence, sample_count, brief))
    elif decision == "suspected":
        logger.info("[amo] 语言模态疑似机器人：%s（%s）type=%s conf=%.2f n=%d %s"
                    % (name or uid, uid, kind, confidence, sample_count, brief))
    elif decision == "human":
        logger.info("[amo] 语言模态偏真人：%s（%s）conf=%.2f n=%d"
                    % (name or uid, uid, confidence, sample_count))
    else:
        logger.debug("[amo] 语言模态未确认：%s（%s）status=%s type=%s conf=%.2f n=%d %s"
                     % (name or uid, uid, decision, kind, confidence,
                        sample_count, brief))

    return {"uid": uid, "status": decision, "type": kind,
            "confidence": confidence, "sample_count": sample_count,
            "reason": brief}


__all__ = [
    "MIN_SAMPLES", "NORMAL_SAMPLES", "MAX_SAMPLES",
    "CONFIRM_CONFIDENCE", "SUSPECT_CONFIDENCE",
    "SUSPECT_RECHECK_SECONDS", "RECHECK_NEW_MESSAGES",
    "HUMAN_RECHECK_NEW_MESSAGES", "MIN_CHECK_INTERVAL",
    "COLLECT_CHECK_INTERVAL",
    "CLASSIFICATION_KEY", "clean_text", "collect_texts", "sample_block",
    "low_information", "recently_checked", "should_check", "verdict", "observe",
]
