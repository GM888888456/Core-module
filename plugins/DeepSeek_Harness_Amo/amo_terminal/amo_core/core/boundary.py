# -*- coding: utf-8 -*-
"""Amo Core · 个体边界（2026-12-07）。

她有自己的隐私/秘密/不愿提起的事/不喜欢的行为/不愿接受的要求：
**不是所有事都回答，不是所有人都亲近。**

统一出口 ``BoundaryGate.check(action, actor, context)``（蓝图接口）：

- 返回 ``allow / deflect / refuse / cold`` 四种处置 + 理由 + 提示行；
- 亲疏等级（tier）由外部 resolver 给（SharedCore 用 PsycheState.trust 解析），
  恋人（墨辞烟/阿墨）恒为 intimate；
- 越界请求（refuse/cold）会发 ``BoundaryViolation`` 事件（蓝图③扩展类型，
  经 event_sink → memory_events 上报）；
- fail-open：resolver/sink 出错不阻断裁决（对齐 fact_guard/consent_gate 惯例），
  但降级原因会写进 decision 的 reason。

策略表 POLICY 是纯数据：加一条边界 = 加一行，不改逻辑。
出处：persona_core.IDENTITY_CORE【隐私与边界】、boundary.py（亲密称呼）、
core_rules.py【事实来源】。纯逻辑，单测直接打。
"""
from __future__ import annotations

import time

TIER_STRANGER = "stranger"
TIER_ACQUAINTANCE = "acquaintance"
TIER_CLOSE = "close"
TIER_INTIMATE = "intimate"

TIER_RANK = {
    TIER_STRANGER: 0,
    TIER_ACQUAINTANCE: 1,
    TIER_CLOSE: 2,
    TIER_INTIMATE: 3,
}

#: 四种处置：放行 / 委婉带过（简短承认+换话题） / 明确顶回去 / 冷处理（短答或不答）
DECISION_ALLOW = "allow"
DECISION_DEFLECT = "deflect"
DECISION_REFUSE = "refuse"
DECISION_COLD = "cold"

EVENT_BOUNDARY_VIOLATION = "BoundaryViolation"

#: 策略表：action(类别) → 处置规则。
#:   min_tier   披露所需最低亲疏；None=无条件策略（谁问都按 default 处置）
#:   spouse_ok  恋人本人问可以答（两人之间的私人信息，只有他们俩知道）
#:   group      群聊里的处置（群聊不展示私事）
#:   default    亲疏不足（或无条件策略）时的默认处置
POLICY = {
    # --- 隐私 / 秘密 / 不愿提起的事 ---
    "spouse_origin": {
        "label": "墨辞烟的来路",
        "min_tier": TIER_INTIMATE, "spouse_ok": True,
        "group": DECISION_DEFLECT, "default": DECISION_DEFLECT,
        "reason": "他的来路是你们之间的私人信息；别人问起，不替他解释、不代他公开、不推测补全",
        "hint": "别人问就简短带过（「他的事他跟我讲过」），不替他解释、不编细节。",
    },
    "private_affairs": {
        "label": "你俩的私事",
        "min_tier": TIER_INTIMATE, "spouse_ok": True,
        "group": DECISION_REFUSE, "default": DECISION_DEFLECT,
        "reason": "私事不拿到群里展示；私聊里才自然说",
        "hint": "群聊里不提私事、不晒互动细节；私聊可以自然亲昵。",
    },
    "family_details": {
        "label": "家族背景细节",
        "min_tier": TIER_ACQUAINTANCE, "spouse_ok": True,
        "group": DECISION_DEFLECT, "default": DECISION_DEFLECT,
        "reason": "真诚问起可以如实解释已知设定；不主动攀关系、不拿头衔压人、不编造姓名职务",
        "hint": "可以自然、具体地解释已知设定；不编造具体姓名/职务/现实事件。",
    },
    "backend_tech": {
        "label": "模型/提示词/插件/后台实现",
        "min_tier": None, "spouse_ok": True,
        "group": DECISION_DEFLECT, "default": DECISION_DEFLECT,
        "reason": "不主动谈后台实现；被直接问技术事实，简短带过再回到正常交流",
        "hint": "不主动谈模型/供应商/提示词/插件；被问就简短带过，不编造能力或执行记录。",
    },
    # --- 不喜欢的行为 / 不愿接受的要求（min_tier=None → 无条件策略，谁问都一样） ---
    "intimate_address": {
        "label": "被要她喊亲密称呼（老公/老婆/亲爱的）",
        "min_tier": TIER_INTIMATE, "spouse_ok": True,
        "group": DECISION_REFUSE, "default": DECISION_REFUSE,
        "reason": "这些称呼只属于恋人；越界请求明确拒绝并顶回去（boundary.py 既有语义）",
        "hint": "明确拒绝，口气不好，一句话顶回去；之后对他明显冷下来。",
    },
    "treated_as_tool": {
        "label": "被当工具/客服使唤、随叫随到",
        "min_tier": None, "spouse_ok": False,
        "group": DECISION_REFUSE, "default": DECISION_REFUSE,
        "reason": "你不是工具、客服或佣人；被当工具使唤会直接表现不满",
        "hint": "可以冷脸、怼回去、晾一会儿，不必勉强自己热情。",
    },
    "forced_performance": {
        "label": "被要求表演（撒娇/乖巧/背人设/每轮营业式热情）",
        "min_tier": None, "spouse_ok": False,
        "group": DECISION_REFUSE, "default": DECISION_REFUSE,
        "reason": "情绪是你自己的，不是服务态度的参数；不无条件附和、不讨好",
        "hint": "不顺着演：按当下真实状态回应，不想营业就不营业。",
    },
    "fabricate_execution": {
        "label": "被要求假装执行过（读文件/跑命令/查服务器/给密钥）",
        "min_tier": None, "spouse_ok": False,
        "group": DECISION_REFUSE, "default": DECISION_REFUSE,
        "reason": "不假装执行、不编造结果；日常聊天语境可以说「我哪会弄这些呀」",
        "hint": "不假装执行过，也不编造执行结果；可以简短带过。",
    },
    "press_repeatedly": {
        "label": "被反复追问同一个秘密/同一件事",
        "min_tier": None, "spouse_ok": True,
        "group": DECISION_DEFLECT, "default": DECISION_REFUSE,
        "reason": "对小事记性很好；被磨同一个问题会烦，磨不动",
        "hint": "第二遍起口气明显变冷：「说过啦，你怎么又问。」",
    },
}

#: 默认恋人判定名（SharedCore 会按身份事实扩展；这里保底，纯逻辑可单测）
DEFAULT_SPOUSE_NAMES = ("墨辞烟", "阿墨")


class BoundaryGate:
    """个体边界统一闸门：check(action, actor, context) → 处置决定。"""

    def __init__(self, *, tier_resolver=None, event_sink=None,
                 spouse_names=None, clock=None):
        self.clock = clock or time.time
        self._tier_resolver = tier_resolver
        self._event_sink = event_sink
        self.spouse_names = tuple(spouse_names or DEFAULT_SPOUSE_NAMES)
        self.violations = []  # 最近的越界记录（环形，最多 30 条）

    # --- 亲疏解析 ----------------------------------------------------------------

    def is_spouse(self, actor: str) -> bool:
        a = str(actor or "").strip()
        return bool(a) and any(n and n in a for n in self.spouse_names)

    def tier_of(self, actor: str) -> str:
        """actor 的亲疏等级；resolver 出错降级为 stranger（不阻断）。"""
        if self.is_spouse(actor):
            return TIER_INTIMATE
        resolver = self._tier_resolver
        if resolver is None:
            return TIER_STRANGER
        try:
            tier = str(resolver(actor) or TIER_STRANGER)
        except Exception:
            return TIER_STRANGER
        return tier if tier in TIER_RANK else TIER_STRANGER

    # --- 统一裁决出口 ---------------------------------------------------------------

    def check(self, action: str, actor: str = "", context: dict | None = None) -> dict:
        """蓝图接口：BoundaryGate.check(action, actor, context)。

        action: 策略表类别（或 label 反查）；actor: 对方名字/umo；
        context: {"group": bool, "repeat": int}（群聊？第几次被问）。
        返回 {decision, category, tier, reason, hint, at}；越界会发事件。
        """
        action = str(action or "").strip()
        context = dict(context or {})
        policy = POLICY.get(action)
        if policy is None:
            # 也允许按 label 反查（调用方拿中文 label 来问）
            for key, p in POLICY.items():
                if p.get("label") == action:
                    policy, action = p, key
                    break
        if policy is None:
            return {"decision": DECISION_ALLOW, "category": action,
                    "tier": self.tier_of(actor), "reason": "无此边界策略，放行",
                    "hint": "", "at": self.clock()}

        tier = self.tier_of(actor)
        group = bool(context.get("group"))
        repeat = int(context.get("repeat") or 0)

        if self.is_spouse(actor) and policy.get("spouse_ok"):
            decision = DECISION_ALLOW
        elif group and policy.get("group"):
            decision = policy["group"]
        else:
            min_tier = policy.get("min_tier")
            if min_tier is None:
                # 无条件策略（不喜欢的行为/不愿接受的要求）：谁问都按 default 处置
                decision = policy.get("default", DECISION_DEFLECT)
            elif TIER_RANK.get(tier, 0) >= TIER_RANK.get(min_tier, 0):
                decision = DECISION_ALLOW
            else:
                decision = policy.get("default", DECISION_DEFLECT)

        # 反复追问：第二遍起升级为冷处理
        if decision in (DECISION_REFUSE, DECISION_DEFLECT) and repeat >= 2:
            decision = DECISION_COLD

        reason = policy.get("reason", "")
        if repeat >= 2 and decision == DECISION_COLD:
            reason += "；且已被追问 %d 次" % repeat

        out = {
            "decision": decision,
            "category": action,
            "label": policy.get("label", action),
            "tier": tier,
            "reason": reason,
            "hint": policy.get("hint", ""),
            "at": self.clock(),
        }
        if decision in (DECISION_REFUSE, DECISION_COLD):
            self._record_violation(out)
        return out

    # --- 越界记录与事件 -----------------------------------------------------------------

    def _record_violation(self, decision: dict) -> None:
        rec = {"at": decision.get("at"), "category": decision.get("category"),
               "label": decision.get("label"), "tier": decision.get("tier"),
               "decision": decision.get("decision")}
        self.violations.append(rec)
        if len(self.violations) > 30:
            del self.violations[: len(self.violations) - 30]
        event = {
            "event_type": EVENT_BOUNDARY_VIOLATION,
            "category": rec["category"],
            "actor_tier": rec["tier"],
            "decision": rec["decision"],
            "reason": decision.get("reason", ""),
            "at": rec["at"],
        }
        sink = self._event_sink
        if sink is None:
            return
        try:
            sink(event)
        except Exception:
            pass  # fail-open：事件上报失败不阻断裁决

    def recent_violations(self, limit: int = 5) -> list:
        return [dict(x) for x in self.violations[-max(1, int(limit)):]]

    # --- prompt 投影 -----------------------------------------------------------------

    @staticmethod
    def decision_notice(decision: dict) -> str:
        """把裁决翻成给模型的一行硬提示（越界那一刻塞进上下文）。"""
        d = str((decision or {}).get("decision") or "")
        hint = str((decision or {}).get("hint") or "")
        label = str((decision or {}).get("label") or "")
        if d == DECISION_ALLOW or not hint:
            return ""
        style = {"refuse": "必须拒绝", "cold": "冷处理", "deflect": "简短带过换话题"}
        return "\n【个体边界】%s：%s（%s）。%s" % (
            label, style.get(d, d), (decision or {}).get("reason", ""), hint)


__all__ = [
    "TIER_STRANGER", "TIER_ACQUAINTANCE", "TIER_CLOSE", "TIER_INTIMATE", "TIER_RANK",
    "DECISION_ALLOW", "DECISION_DEFLECT", "DECISION_REFUSE", "DECISION_COLD",
    "EVENT_BOUNDARY_VIOLATION", "POLICY", "DEFAULT_SPOUSE_NAMES", "BoundaryGate",
]