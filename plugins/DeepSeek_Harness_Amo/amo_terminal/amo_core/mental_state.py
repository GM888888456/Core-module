# -*- coding: utf-8 -*-
"""Amo 终端 · 心相状态机（AMSM: Amo Mental State Machine）

为什么要有这个模块
------------------
七情六欲是「十几个裸数字」：每轮对话都要把它们整段塞给模型，让它自己重新
解释一遍"我现在是什么心情"。代价是 token 高、口径不稳、还会自相矛盾。

这里换成「有限状态 + 连续量 + 迁移规则」：

* **离散情绪**：只在 8 个状态之间迁移（平静/愉悦/兴奋/低落/烦躁/紧张/依恋/疏离），
  迁移要过门槛、有最小停留时间（迟滞），一句话不会让她来回跳；
* **连续量**：只保留真正影响说话方式的几层——驱动力、关系、生理、关注点；
* **趋势**：每个连续量带 ↑/→/↓，用快慢两条指数均线比较得出；
* **输出**：给模型的是一两句**结论**，不是内部状态对象；
* **自维护**：状态按 elapsed time 惰性衰减（没有后台线程），只在状态变化
  达到保存条件时落库；模型不需要（也不允许）直接改。

唯一真源
--------
2026-12-04 起：``inner``（九维）是唯一真实状态；``axes`` 只剩辅助轴
（压力/张力/信任/精力/饥饿/疲劳/睡意）与四个旧轴名的镜像。
原先那句「``axes`` 是唯一真实状态；``relation`` 只是从 axes 派生的快照，永远单向
``axes → relation``」仍成立，只是 axes 现在从 inner 派生。
所有修改都必须走 :meth:`_set_inner` / :meth:`_set_axis`。

对外接口
--------
    ms = MentalState(store)      # store 需要 kv_get(key, default) / kv_set(key, value)
    ms.load()
    ms.tick()                    # 按 elapsed 惰性衰减 + 重判（不落库）
    ms.migrate_legacy(feel)      # 只在新库第一次建立时，从七情六欲迁移一次
    ms.observe_legacy(feel)      # 兼容/调试入口，正常 tick 链上不再调用
    ms.apply("被夸", weight=1.8)  # 事件冲击
    ms.bump_axis("stress", 0.05) # 单轴增减（唯一写入口的公开包装）
    ms.set_focus("等他下班", kind="short")
    ms.evaluate_state()          # 唯一状态迁移入口（旧名 refresh 仍可用）
    ms.maybe_save()              # 保存策略：重大变化立即，普通变化 60s 节流
    ms.summary()                 # 给模型的 1~2 行（≤ 110 字）
    ms.snapshot()                # 给面板的完整状态
"""

from __future__ import annotations

import hashlib
import json
import math
import time

try:
    from astrbot.api import logger
except Exception:  # pragma: no cover
    import logging

    logger = logging.getLogger("amo_terminal")


KV_KEY = "mental_state"
#: 2026-12-04：schema 3 起，九维 ``inner`` 是唯一真源；``axes`` 降级为兼容/辅助层。
#: 旧库（v1/v2）加载时自动从 axes 投影出 inner，不用手工迁移。
SCHEMA_VERSION = 3
VERSION = SCHEMA_VERSION  # 兼容旧字段名

# --------------------------------------------------------------------------
# 九维内在状态（V2 唯一真源）
# --------------------------------------------------------------------------
#: 雷达上就是这九根轴。顺序固定，面板按这个顺序画。
INNER_DIMS = (
    "pleasure", "arousal", "security", "certainty", "autonomy",
    "agency", "affiliation", "attachment", "exploration",
)
INNER_CN = {
    "pleasure": "愉悦", "arousal": "激活", "security": "安全",
    "certainty": "确定", "autonomy": "自主", "agency": "掌控",
    "affiliation": "亲密", "attachment": "依恋", "exploration": "探索",
}
#: 初值（安静态附近）
INNER_INIT = {
    "pleasure": 0.58, "arousal": 0.35, "security": 0.60, "certainty": 0.62,
    "autonomy": 0.60, "agency": 0.58, "affiliation": 0.62, "attachment": 0.55,
    "exploration": 0.50,
}
#: 轴名兼容：旧代码读写 axes.valence 等，统一转到 inner 的同一根轴
AXIS_TO_INNER = {
    "valence": "pleasure", "arousal": "arousal",
    "security": "security", "attachment": "attachment",
}
INNER_TO_AXIS = {value: key for key, value in AXIS_TO_INNER.items()}
#: 各自回落的落点
_INNER_REST = {
    "pleasure": 0.55, "arousal": 0.32, "security": 0.60, "certainty": 0.60,
    "autonomy": 0.58, "agency": 0.58, "affiliation": 0.58,
    "attachment": 0.55, "exploration": 0.50,
}
#: 回落半衰期（秒）：愉悦 60min、依恋 120min、其余 30min
_INNER_HALF_LIFE = {
    "pleasure": 3600.0, "attachment": 7200.0,
}

#: 事件评价 / 映射（2026-12-04 新增）。拿不到就退回 IMPACTS 老表，
#: 但生产环境两者都在，真正跑的永远是评价层这一条。
try:  # pragma: no cover - 导入路径取决于加载方式
    from . import inner_state_events as _EVENTS
    from . import inner_state_transition as _TRANSITION
except Exception:  # 独立加载（测试/脚本）时走绝对导入
    try:
        import inner_state_events as _EVENTS  # type: ignore
        import inner_state_transition as _TRANSITION  # type: ignore
    except Exception:  # pragma: no cover
        _EVENTS = None  # type: ignore
        _TRANSITION = None  # type: ignore

# --------------------------------------------------------------------------
# 离散情绪状态
# --------------------------------------------------------------------------
CALM = "平静"
CHEERFUL = "愉悦"
EXCITED = "兴奋"
DOWN = "低落"
IRRITATED = "烦躁"
TENSE = "紧张"
CLINGY = "依恋"
DISTANT = "疏离"

EMOTION_STATES = (CALM, CHEERFUL, EXCITED, DOWN, IRRITATED, TENSE, CLINGY, DISTANT)

#: 休息点的轴值（安静时她大概停在这里）。
_REST_AXES = {"valence": 0.55, "arousal": 0.32, "stress": 0.22, "tension": 0.20,
              "attachment": 0.55, "security": 0.60, "energy": 0.50}


def _raw_scores(a):
    valence, arousal, stress = a["valence"], a["arousal"], a["stress"]
    attachment, energy = a["attachment"], a["energy"]
    tension, security = a["tension"], a["security"]
    positive = max(0.0, valence - 0.5) * 2.0
    negative = max(0.0, 0.5 - valence) * 2.0
    return {
        CALM: 0.55 * (1.0 - abs(valence - 0.5) * 2.0) + 0.45 * (1.0 - stress),
        CHEERFUL: 0.70 * positive + 0.30 * energy,
        EXCITED: 0.55 * arousal + 0.45 * positive,
        DOWN: 0.65 * negative + 0.35 * (1.0 - energy),
        IRRITATED: 0.55 * stress + 0.25 * arousal + 0.20 * tension,
        TENSE: 0.60 * stress + 0.20 * (1.0 - energy) + 0.20 * arousal,
        CLINGY: 0.65 * attachment + 0.20 * (1.0 - security) + 0.15 * (1.0 - energy),
        DISTANT: 0.55 * (1.0 - attachment) + 0.25 * tension + 0.20 * (1.0 - arousal),
    }


_REST_RAW = _raw_scores(_REST_AXES)

#: 「情绪离休息点多远算顶满」的参考幅度。被凶一次（压力 +0.18、紧张 +0.15、
#: 愉悦 -0.16）换算下来约 0.29 分——刚好够越过平静的门槛，这才像人。
_EMOTION_REF_DELTA = 0.45
#: 平静的分：不做「1 减最强情绪」（那会让任何不到 0.44 的情绪都压不过平静），
#: 只跟最强情绪挂钩。没情绪时 0.50；情绪 0.27 时平静掉到 0.15，情绪就该顶上来；
#: 回落到 0.165 以下才回平静（0.10 的迟滞带）。
#: 实测：休息点 平静 0.50/愉悦 0.00；刚建库的初值（愉悦 0.58、精力 0.6）
#: 平静 0.29、愉悦 0.16 —— 差 0.13，刚好压得住，不会一上来就抖。
_CALM_BASE = 0.50
_CALM_SLOPE = 1.3


def _normalized_scores(a):
    """把原始分换算成「离自己的休息点有多远」，0~1。

    2026-12-01 第一轮的坑：以前直接比原始分，而「平静」在休息点就有 0.90，
    别的状态最高才 1.00，迁入门槛又要求高出 0.12 —— 她从建库起就一直是平静。

    2026-12-01 第二轮的坑（用户：「他的心相是不是太过于平静了」）：第一轮虽然改成
    减基准分，但仍除以 (1-rest)，等于要求轴值飙到 1.0 才算满；一次真实的「被凶」
    （压力 +0.18）只换来 0.05 分，可离开平静要 0.56 —— 一天到晚还是平静。
    现在改成除以一个固定的参考幅度，并把平静的分跟「最强情绪」直接挂钩：
    没情绪时平静 0.50，情绪到 ~0.27 时平静只剩 0.15，情绪一起来就让位；
    回落到 ~0.165 才回平静（0.10 的迟滞带）。
    """
    raw = _raw_scores(a)
    out = {}
    for name, value in raw.items():
        if name == CALM:
            continue
        rest = _REST_RAW.get(name, 0.0)
        out[name] = _clamp((value - rest) / _EMOTION_REF_DELTA)
    strongest = max(list(out.values()) or [0.0])
    out[CALM] = _clamp(_CALM_BASE - _CALM_SLOPE * strongest)
    return out


#: 强度 → 中文（给提示词用的结论，不给数字）
INTENSITY_WORDS = ((0.72, "很"), (0.55, "挺"), (0.38, "有点"), (0.0, ""))

#: 迁入门槛：新状态的分数要高出当前状态这么多才换（迟滞）
SWITCH_MARGIN = 0.12
#: 最小停留时间（秒）：情绪不会一秒一换
MIN_DWELL = 90.0
#: 分数差到这个程度，「停留期」也挡不住（真被惹急了当场翻脸）。
#: 2026-12-01 第二轮：0.35 → 0.55。新刻度下 0.35 太容易穿透停留期，
#: 一句不轻不重的话都会当场换脸，反而不像人。
STRONG_BREAK = 0.55
#: 强度低于它、且该回平静时，直接退场
RELEASE_INTENSITY = 0.34
#: 情绪强度自然回落的目标（不是 0：平静也是一种有强度的状态）
INTENSITY_FLOOR = 0.30
#: 强度回落半衰期（秒）
INTENSITY_HALF_LIFE = 900.0

#: 驱动力基准（安静时的底噪）
DRIVE_BASE = 0.30
#: 驱动力回落半衰期（秒）：想被抱这件事过一小时就淡了，但不会归零
DRIVE_HALF_LIFE = 2400.0

#: 趋势判定的死区：差值小于它就算「平稳」，避免对着噪声抖
TREND_DEADBAND = 0.05
#: 慢线权重（越大越迟钝）
EWMA_SLOW = 0.12
#: 快线权重
EWMA_FAST = 0.45

#: 关系阶段推进表（慢状态：情绪是快状态，别让一次冲突直接把她打回陌生）
RELATION_STAGES = ("陌生", "熟悉", "亲近", "依恋")
#: 关系阶段只看「依恋 + 信任 + 安全感」，三样共同决定
RELATION_WEIGHTS = {"attachment": 0.40, "trust": 0.35, "security": 0.25}
#: 升级门槛（高）/ 降级门槛（低）：中间 0.40~0.65 是迟滞带，不会来回跳
RELATION_UP_SCORE = 0.65
RELATION_DOWN_SCORE = 0.40
#: 升级还要求信任/安全感过线：依恋很高但毫无安全感，不该升到「依恋」
RELATION_TRUST_FLOOR = 0.45
RELATION_SECURITY_FLOOR = 0.45
#: 降级的另一条路：信任和安全感长期都低
RELATION_LOW_FLOOR = 0.30
#: 持续满足条件多久才动（秒）：升级 30 分钟，降级 2 小时
RELATION_UP_HOLD = 1800.0
RELATION_DOWN_HOLD = 7200.0
#: 当前阶段最少待多久（秒）：关系比情绪慢得多
RELATION_MIN_DWELL = 6 * 3600.0

#: 保存节流（秒）：普通变化 60 秒最多写一次库
SAVE_THROTTLE = 60.0

#: 关注点 TTL 档位（秒）：短期事件早点退场，重要事件多留一会儿
FOCUS_TTL = {
    "short": 15 * 60,
    "normal": 60 * 60,
    "important": 3 * 3600,
    "relation": 24 * 3600,
}
#: 关注点 TTL 上限（秒）：再重要的事也不许永久占着「在意」
FOCUS_MAX_TTL = 24 * 3600

# --------------------------------------------------------------------------
# 事件冲击表
# --------------------------------------------------------------------------
#: 【兜底表】每个事件 → 受影响的量以及推多少（0~1 刻度上的增量）。
#: 2026-12-04 起正常路径走 inner_state_events/appraisal + transition；
#: 这张表只在 helper 模块缺失时启用，保留是为了不让旧库/旧脚本直接炸掉。
#: 只写「说得清、可复现」的事件；含糊的场景让上层用 weight 缩放即可。
IMPACTS = {
    # 关系/亲近
    "被夸": {"valence": 0.10, "joy": 0.10, "attachment": 0.05, "trust": 0.03, "drive.proximity": 0.06},
    "被关心": {"valence": 0.09, "attachment": 0.09, "stress": -0.06, "security": 0.05, "drive.proximity": 0.10},
    "被想念": {"valence": 0.10, "attachment": 0.12, "security": 0.04, "drive.proximity": 0.12},
    "撒娇": {"valence": 0.06, "attachment": 0.07, "drive.proximity": 0.10, "drive.expression": 0.08},
    "陪聊": {"valence": 0.05, "attachment": 0.06, "security": 0.03, "drive.proximity": 0.08},
    # 冲突/受伤
    "被凶": {"valence": -0.16, "stress": 0.18, "tension": 0.15, "security": -0.10, "trust": -0.05, "drive.avoidance": 0.12},
    "被忽视": {"valence": -0.10, "stress": 0.10, "tension": 0.12, "attachment": -0.05, "security": -0.08, "drive.avoidance": 0.06},
    "被冷落": {"valence": -0.13, "stress": 0.12, "tension": 0.16, "attachment": -0.08, "security": -0.10, "drive.avoidance": 0.08},
    "争执": {"valence": -0.15, "stress": 0.20, "arousal": 0.12, "tension": 0.18, "security": -0.06, "trust": -0.04},
    "道歉": {"valence": 0.08, "stress": -0.12, "tension": -0.15, "security": 0.06, "trust": 0.05},
    # 生理/日常
    "吃到好吃的": {"valence": 0.10, "hunger": -0.30, "drive.acquisition": 0.05},
    "饿了": {"hunger": 0.18, "stress": 0.06, "valence": -0.04},
    "累了": {"fatigue": 0.20, "energy": -0.18, "stress": 0.08},
    "休息好": {"fatigue": -0.22, "energy": 0.20, "stress": -0.10},
    # 认知
    "新鲜事": {"valence": 0.05, "arousal": 0.10, "drive.curiosity": 0.15},
    "被理解": {"valence": 0.11, "stress": -0.10, "attachment": 0.10, "trust": 0.06, "drive.expression": 0.12},
    "被误会": {"valence": -0.09, "stress": 0.12, "trust": -0.06, "drive.expression": 0.10},
}

#: 连续量的初始值
_AXES_INIT = {
    "valence": 0.58,      # 愉悦（0=很糟，1=很好）
    "arousal": 0.35,      # 激活（0=懒散，1=亢奋）
    "attachment": 0.55,   # 依恋
    "stress": 0.25,       # 压力
    "energy": 0.60,       # 精力
    "tension": 0.20,      # 关系张力
    "trust": 0.55,        # 信任
    "security": 0.60,     # 安全感
    "hunger": 0.35,       # 饥饿
    "fatigue": 0.30,      # 疲劳
    "sleepiness": 0.25,   # 睡意
}

DRIVES = ("curiosity", "proximity", "security", "acquisition", "avoidance", "expression")

#: 驱动力中文（摘要用；只取最强的那一个说，不然提示词又变长）
DRIVE_WORDS = {
    "curiosity": "想找点新鲜事",
    "proximity": "想离你近一点",
    "security": "想确认你还在",
    "acquisition": "想买点什么",
    "avoidance": "想躲一会儿",
    "expression": "想被听进去",
}


def _clamp(value, low=0.0, high=1.0):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return low
    if math.isnan(value) or math.isinf(value):
        return low
    return max(low, min(high, value))


def _half_life_toward(current, target, elapsed, half_life):
    """按半衰期把 current 拉向 target。"""
    if elapsed <= 0 or half_life <= 0:
        return current
    factor = 0.5 ** (elapsed / float(half_life))
    return target + (current - target) * factor


def _arrow(trend):
    return {1: "↑", -1: "↓"}.get(int(trend), "→")


def _intensity_word(value):
    for threshold, word in INTENSITY_WORDS:
        if value >= threshold:
            return word
    return ""


class MentalState:
    """她此刻的心相：离散情绪 + 连续量 + 趋势，全部自己维护。"""

    def __init__(self, store=None, now=None):
        self.store = store
        self._now = now or time.time
        self.data = self._blank(self._now())
        self._loaded = False
        self._fresh = True
        self._dirty = False
        self._major = False
        self._last_save = 0.0

    # ------------------------------------------------------------------
    # 基础结构
    # ------------------------------------------------------------------
    @staticmethod
    def _blank(now=None):
        # 时间必须走注入的时钟：否则「最小停留时间」会用系统时间减注入时间，
        # 算成负数，情绪永远切不出去（自测踩过）。
        now = int(now if now is not None else time.time())
        return {
            "version": SCHEMA_VERSION,
            "schema_version": SCHEMA_VERSION,
            "emotion": {"state": CALM, "intensity": 0.32, "since": now, "trend": 0},
            "axes": dict(_AXES_INIT),
            "inner": dict(INNER_INIT),
            "ewma": dict(_AXES_INIT),
            "drives": {name: DRIVE_BASE for name in DRIVES},
            "relation": {
                "stage": "亲近",
                "stage_since": now,
                "pending": {},
                "trust": _AXES_INIT["trust"],
                "attachment": _AXES_INIT["attachment"],
                "security": _AXES_INIT["security"],
                "tension": _AXES_INIT["tension"],
                "trend": 0,
            },
            "physiology": {
                "energy": _AXES_INIT["energy"],
                "fatigue": _AXES_INIT["fatigue"],
                "hunger": _AXES_INIT["hunger"],
                "sleepiness": _AXES_INIT["sleepiness"],
                "pain": 0.0,
            },
            "focus": {"text": "", "until": 0, "kind": ""},
            "meta": {
                "updated_at": now,
                "updated_by": "init",
                "migrated_from_legacy": "",
            },
        }

    # ------------------------------------------------------------------
    # 存取
    # ------------------------------------------------------------------
    def load(self):
        if self._loaded:
            return self
        raw = None
        if self.store is not None:
            try:
                raw = self.store.kv_get(KV_KEY, None)
            except Exception as exc:  # pragma: no cover
                logger.debug("[amo_ms] 读取心相失败: %s" % exc)
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except Exception:
                raw = None
        if isinstance(raw, dict) and raw.get("emotion"):
            if not isinstance(raw.get("inner"), dict):
                # v1/v2 老库没有九维：先按 axes 投影一份，再走正常合并，
                # 否则 _blank 的默认 inner 会把老数据盖掉（pleasure 永远 0.58）。
                axes = raw.get("axes") if isinstance(raw.get("axes"), dict) else {}
                raw["inner"] = {}
                for axis_name, inner_name in AXIS_TO_INNER.items():
                    try:
                        raw["inner"][inner_name] = _clamp(
                            axes.get(axis_name, INNER_INIT[inner_name])
                        )
                    except (TypeError, ValueError):
                        raw["inner"][inner_name] = INNER_INIT[inner_name]
            self.data = self._merge(self._blank(self._now()), raw)
            self._fresh = False
            # v1 数据没有 schema_version：升级时只标一次，不反复迁移
            try:
                stored_version = int(raw.get("schema_version") or raw.get("version") or 1)
            except (TypeError, ValueError):
                stored_version = 1
            if stored_version < 2:
                meta = self.data.setdefault("meta", {})
                if not meta.get("migrated_from_legacy"):
                    meta["migrated_from_legacy"] = "stored"
                self._dirty = True
            elif stored_version < SCHEMA_VERSION:
                # 结构升级（v2 → v3）本身也要落库，否则每次启动都重新投影一遍
                self._dirty = True
        self._sanitize()
        meta = self.data.get("meta") or {}
        try:
            self._last_save = float(meta.get("saved_at") or 0)
        except (TypeError, ValueError):
            self._last_save = 0.0
        self._loaded = True
        return self

    def save(self):
        now = float(self._now())
        meta = self.data.setdefault("meta", {})
        meta["updated_at"] = int(now)
        meta["saved_at"] = now
        self.data["version"] = SCHEMA_VERSION
        self.data["schema_version"] = SCHEMA_VERSION
        if self.store is not None:
            try:
                self.store.kv_set(KV_KEY, self.data)
            except Exception as exc:  # pragma: no cover
                # 2026-12-02（P002）：写失败还敢清 dirty，等于内存认定「已落库」，
                # 之后不再重试，重启就丢心相。失败只记时间（防热循环），dirty 留着。
                logger.debug("[amo_ms] 保存心相失败（保留 dirty，稍后重试）: %s" % exc)
                self._last_save = now
                return False
        self._dirty = False
        self._major = False
        self._last_save = now
        return True

    def maybe_save(self, now=None, force=False):
        """保存策略：重大变化立即落库；普通变化 60 秒最多一次。

        状态页轮询会调用 tick()，绝不能变成「每次轮询写一次 sqlite」。
        """
        now = float(now if now is not None else self._now())
        if not (force or self._dirty or self._major):
            return False
        if not (force or self._major or (now - self._last_save) >= SAVE_THROTTLE):
            return False
        return bool(self.save())

    @staticmethod
    def _merge(base, patch):
        """浅合并：缺字段补默认值，多字段保留（前向兼容）。"""
        if not isinstance(patch, dict):
            return base
        for key, value in patch.items():
            if isinstance(value, dict) and isinstance(base.get(key), dict):
                base[key] = MentalState._merge(base[key], value)
            else:
                base[key] = value
        return base

    def _sanitize(self):
        """老数据/损坏数据兜底：缺字段补默认，越界值拉回 0~1。"""
        data = self.data
        if not isinstance(data.get("axes"), dict):
            data["axes"] = dict(_AXES_INIT)
        for name, default in _AXES_INIT.items():
            data["axes"][name] = _clamp(data["axes"].get(name, default))

        # 九维：缺字段就从 axes 投影（老库 v1/v2 的 valence→pleasure 等）
        if not isinstance(data.get("inner"), dict):
            data["inner"] = {}
        for name, default in INNER_INIT.items():
            fallback = default
            axis_name = INNER_TO_AXIS.get(name)
            if axis_name:
                try:
                    fallback = float(data["axes"].get(axis_name, default))
                except (TypeError, ValueError):
                    fallback = default
            data["inner"][name] = _clamp(data["inner"].get(name, fallback))

        if not isinstance(data.get("physiology"), dict):
            data["physiology"] = {}
        for name in ("energy", "fatigue", "hunger", "sleepiness"):
            data["physiology"][name] = _clamp(
                data["physiology"].get(name, data["axes"].get(name, _AXES_INIT[name]))
            )
        data["physiology"]["pain"] = _clamp(data["physiology"].get("pain", 0.0))

        if not isinstance(data.get("drives"), dict):
            data["drives"] = {}
        for name in DRIVES:
            data["drives"][name] = _clamp(data["drives"].get(name, DRIVE_BASE))

        emotion = data.get("emotion")
        if not isinstance(emotion, dict):
            emotion = {}
            data["emotion"] = emotion
        if emotion.get("state") not in EMOTION_STATES:
            emotion["state"] = CALM
        emotion["intensity"] = _clamp(emotion.get("intensity", 0.32))
        try:
            emotion["since"] = int(emotion.get("since") or self._now())
        except (TypeError, ValueError):
            emotion["since"] = int(self._now())
        emotion["trend"] = int(emotion.get("trend") or 0)

        rel = data.get("relation")
        if not isinstance(rel, dict):
            rel = {}
            data["relation"] = rel
        if rel.get("stage") not in RELATION_STAGES:
            rel["stage"] = "亲近"
        try:
            rel["stage_since"] = int(rel.get("stage_since") or self._now())
        except (TypeError, ValueError):
            rel["stage_since"] = int(self._now())
        if not isinstance(rel.get("pending"), dict):
            rel["pending"] = {}
        # relation 只是快照：永远从 axes 派生，禁止反向同步
        for name in ("trust", "attachment", "security", "tension"):
            rel[name] = _clamp(data["axes"].get(name, _AXES_INIT[name]))
        rel["trend"] = int(rel.get("trend") or 0)

        if not isinstance(data.get("ewma"), dict):
            data["ewma"] = dict(data["axes"])
        for name, value in data["axes"].items():
            data["ewma"][name] = _clamp(data["ewma"].get(name, value))

        focus = data.get("focus")
        if not isinstance(focus, dict):
            data["focus"] = {"text": "", "until": 0, "kind": ""}
        else:
            focus["text"] = str(focus.get("text") or "")[:24]
            try:
                focus["until"] = int(focus.get("until") or 0)
            except (TypeError, ValueError):
                focus["until"] = 0
            focus.setdefault("kind", "")

        data.setdefault("meta", {})
        data["version"] = SCHEMA_VERSION
        data["schema_version"] = SCHEMA_VERSION
        # axes 是派生视图：永远从 inner / 生理层同步过来，禁止反向当真相
        for axis_name, inner_name in AXIS_TO_INNER.items():
            data["axes"][axis_name] = _clamp(
                data["inner"].get(inner_name, data["axes"].get(axis_name, 0.5))
            )

    @property
    def fresh(self):
        """True = 库里还没有可用的心相数据（本次新建）。"""
        return self._fresh

    # ------------------------------------------------------------------
    # 读数
    # ------------------------------------------------------------------
    @property
    def axes(self):
        return self.data["axes"]

    def get(self, path, default=None):
        """``get("drives.proximity")`` 这种点路径读取。"""
        node = self.data
        for part in str(path).split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    # ------------------------------------------------------------------
    # 写入口：所有轴/驱动力修改都只能走这里
    # ------------------------------------------------------------------
    def _set_axis(self, name, value, epsilon=1e-4):
        # 九维是唯一真源：valence/arousal/security/attachment 这四个旧轴名
        # 现在只是 inner 的别名，写进来统一落到 inner，再镜像回 axes。
        inner_name = AXIS_TO_INNER.get(str(name))
        if inner_name:
            return self._set_inner(inner_name, value, epsilon)
        if name not in self.data["axes"]:
            return False
        old = self.data["axes"].get(name, 0.5)
        new = _clamp(value)
        try:
            changed = abs(new - float(old)) >= epsilon
        except (TypeError, ValueError):
            changed = True
        if not changed:
            return False
        self.data["axes"][name] = new
        if name in self.data["physiology"]:
            self.data["physiology"][name] = new
        self._dirty = True
        return True

    def _set_inner(self, name, value, epsilon=1e-4):
        """九维唯一写入口：写入 inner，并镜像到同名旧轴。"""
        inner = self.data.setdefault("inner", dict(INNER_INIT))
        if name not in INNER_INIT:
            return False
        old = inner.get(name, INNER_INIT[name])
        new = _clamp(value)
        try:
            changed = abs(new - float(old)) >= epsilon
        except (TypeError, ValueError):
            changed = True
        if not changed:
            return False
        inner[name] = new
        axis_name = INNER_TO_AXIS.get(name)
        if axis_name:
            self.data["axes"][axis_name] = new
        self._dirty = True
        return True

    def bump_inner(self, name, delta):
        """单轴增减（九维）。"""
        try:
            delta = float(delta)
        except (TypeError, ValueError):
            return False
        if not delta:
            return False
        current = (self.data.get("inner") or {}).get(name, INNER_INIT.get(name, 0.5))
        return self._set_inner(name, current + delta)

    def _sync_axes(self):
        """inner（+生理层）→ axes 的单向镜像。"""
        inner = self.data.get("inner") or {}
        axes = self.data.setdefault("axes", {})
        for axis_name, inner_name in AXIS_TO_INNER.items():
            if inner_name in inner:
                axes[axis_name] = _clamp(inner[inner_name])
        return axes

    def _set_drive(self, name, value, epsilon=1e-4):
        if name not in self.data["drives"]:
            return False
        old = self.data["drives"].get(name, DRIVE_BASE)
        new = _clamp(value)
        try:
            changed = abs(new - float(old)) >= epsilon
        except (TypeError, ValueError):
            changed = True
        if not changed:
            return False
        self.data["drives"][name] = new
        self._dirty = True
        return True

    def bump_axis(self, name, delta):
        """单轴增减：给兼容层/事件层用的公开包装（内部走 _set_axis）。"""
        try:
            delta = float(delta)
        except (TypeError, ValueError):
            return False
        if not delta:
            return False
        return self._set_axis(name, self.data["axes"].get(name, 0.5) + delta)

    def bump_drive(self, name, delta):
        try:
            delta = float(delta)
        except (TypeError, ValueError):
            return False
        if not delta:
            return False
        return self._set_drive(name, self.data["drives"].get(name, DRIVE_BASE) + delta)

    def _sync_relation_snapshot(self):
        """axes → relation 单向镜像；relation 永远不是真源。"""
        rel = self.data.setdefault("relation", {})
        for name in ("trust", "attachment", "security", "tension"):
            rel[name] = _clamp(self.data["axes"].get(name, _AXES_INIT[name]))
        return rel

    # ------------------------------------------------------------------
    # 时间推进：惰性衰减 + 趋势
    # ------------------------------------------------------------------
    def tick(self, now=None):
        """按 elapsed time 衰减。不启动任何后台线程，也不在这里落库。"""
        now = float(now if now is not None else self._now())
        meta = self.data.setdefault("meta", {})
        try:
            last = float(meta.get("ticked_at") or meta.get("updated_at") or now)
        except (TypeError, ValueError):
            last = now
        if last > now + 1:
            # 时间被回拨：别让停留时间/半衰期算成负数
            last = now
            meta["ticked_at"] = now
        elapsed = max(0.0, now - last)
        if elapsed > 0:
            axes = self.data["axes"]
            # 连续量回落到各自的「安静值」
            rest = {
                "stress": 0.22, "tension": 0.20, "hunger": 0.38,
                "fatigue": 0.30, "sleepiness": 0.25,
            }
            for name, target in rest.items():
                if name in axes:
                    self._set_axis(name, _half_life_toward(axes[name], target, elapsed, 1800.0))
            # 九维是唯一真源：各自按半衰期回落到安静值
            # （愉悦 60min、依恋 120min、其余 30min——好心情会过去，依恋慢得多）
            inner = self.data.setdefault("inner", dict(INNER_INIT))
            for name, target in _INNER_REST.items():
                half = _INNER_HALF_LIFE.get(name, 1800.0)
                self._set_inner(
                    name,
                    _half_life_toward(inner.get(name, target), target, elapsed, half),
                )

            # 驱动力回落
            for name in DRIVES:
                self._set_drive(
                    name,
                    _half_life_toward(self.data["drives"].get(name, DRIVE_BASE),
                                      DRIVE_BASE, elapsed, DRIVE_HALF_LIFE),
                )

            # 情绪强度回落
            emotion = self.data["emotion"]
            old_intensity = float(emotion.get("intensity", 0.35))
            new_intensity = _clamp(
                _half_life_toward(old_intensity, INTENSITY_FLOOR, elapsed, INTENSITY_HALF_LIFE)
            )
            if abs(new_intensity - old_intensity) >= 0.01:
                emotion["intensity"] = new_intensity
                self._dirty = True

            # 生理同步到 axes（能量/饥饿等由适配器写 physiology）
            for name in ("energy", "fatigue", "hunger", "sleepiness"):
                if name in self.data["physiology"]:
                    self._set_axis(name, self.data["physiology"][name])

        self._expire_focus(now)
        self.evaluate_state(now=now, decayed=True)
        meta["ticked_at"] = now
        meta["updated_at"] = int(now)
        return self

    def _expire_focus(self, now=None):
        """关注点必须真正过期，不能几个小时后还占着「在意」。"""
        now = float(now if now is not None else self._now())
        focus = self.data.get("focus") or {}
        if focus.get("until") and now >= float(focus["until"]):
            self.data["focus"] = {"text": "", "until": 0, "kind": ""}
            self._dirty = True
            return True
        return False

    def _focus_text(self, now=None):
        now = float(now if now is not None else self._now())
        focus = self.data.get("focus") or {}
        text = str(focus.get("text") or "")
        if not text:
            return ""
        if focus.get("until") and now >= float(focus["until"]):
            self._expire_focus(now)
            return ""
        return text

    def _update_trend(self):
        axes = self.data["axes"]
        meta = self.data.setdefault("meta", {})
        # 同一次消息里 refresh/evaluate 可能被调用好几次：axes 没变就别重复推 EWMA，
        # 否则快线会被同一条状态反复“喂”到立刻收敛，趋势箭头永远指向 →。
        src = json.dumps(axes, sort_keys=True)
        if src != meta.get("trend_src"):
            ewma = self.data.setdefault("ewma", dict(axes))
            for name, value in axes.items():
                fast = ewma.get(name, value)
                ewma[name] = fast + (value - fast) * EWMA_FAST
            meta["trend_src"] = src
        # 情绪趋势：用愉悦 + 激活的合成比较
        emotion = self.data["emotion"]
        composite = axes["valence"] * 0.7 + axes["arousal"] * 0.3
        slow = (
            self.data.get("ewma", {}).get("valence", axes["valence"]) * 0.7
            + self.data.get("ewma", {}).get("arousal", axes["arousal"]) * 0.3
        )
        delta = composite - slow
        emotion["trend"] = 1 if delta > TREND_DEADBAND else (-1 if delta < -TREND_DEADBAND else 0)
        rel = self.data["relation"]
        rel_delta = axes["attachment"] - self.data.get("ewma", {}).get(
            "attachment", axes["attachment"]
        )
        rel["trend"] = 1 if rel_delta > TREND_DEADBAND else (-1 if rel_delta < -TREND_DEADBAND else 0)

    # ------------------------------------------------------------------
    # 关系阶段（慢状态，多维度 + 迟滞）
    # ------------------------------------------------------------------
    def relation_score(self):
        """关系阶段分数：依恋 40% + 信任 35% + 安全感 25%。"""
        axes = self.data["axes"]
        return sum(axes.get(name, _AXES_INIT[name]) * weight
                   for name, weight in RELATION_WEIGHTS.items())

    def _update_relation_stage(self, now):
        rel = self._sync_relation_snapshot()
        axes = self.data["axes"]
        score = self.relation_score()
        rel["score"] = round(score, 3)
        current = rel.get("stage") or "亲近"
        if current not in RELATION_STAGES:
            current = "亲近"
            rel["stage"] = current
            rel["stage_since"] = int(now)
        index = RELATION_STAGES.index(current)
        try:
            stage_since = float(rel.get("stage_since") or now)
        except (TypeError, ValueError):
            stage_since = now
        if stage_since > now + 1:  # 时间回拨
            stage_since = now
            rel["stage_since"] = int(now)

        target = index
        if (
            index < len(RELATION_STAGES) - 1
            and score >= RELATION_UP_SCORE
            and axes.get("trust", 0.0) >= RELATION_TRUST_FLOOR
            and axes.get("security", 0.0) >= RELATION_SECURITY_FLOOR
        ):
            target = index + 1
        elif index > 0 and (
            score <= RELATION_DOWN_SCORE
            or (
                axes.get("trust", 1.0) <= RELATION_LOW_FLOOR
                and axes.get("security", 1.0) <= RELATION_LOW_FLOOR
            )
        ):
            target = index - 1

        if target == index:
            rel["pending"] = {}
            return False

        pending = rel.get("pending") or {}
        try:
            pending_since = float(pending.get("since") or 0)
        except (TypeError, ValueError):
            pending_since = 0.0
        if pending.get("to") != target or pending_since > now + 1:
            rel["pending"] = {"to": target, "since": int(now)}
            return False

        hold = RELATION_UP_HOLD if target > index else RELATION_DOWN_HOLD
        if (now - pending_since) < hold:
            return False
        if (now - stage_since) < RELATION_MIN_DWELL:
            return False

        rel["stage"] = RELATION_STAGES[target]
        rel["stage_since"] = int(now)
        rel["stage_reason"] = "up" if target > index else "down"
        rel["pending"] = {}
        return True

    # ------------------------------------------------------------------
    # 事件冲击
    # ------------------------------------------------------------------
    def _absorb(self, result, drives=None, physiology=None):
        """把 transition() 的结果写进状态（inner / 辅助轴 / 驱动力 / 生理）。"""
        changed = False
        for name, delta in ((result or {}).get("inner") or {}).items():
            if self.bump_inner(name, delta):
                changed = True
        for name, delta in ((result or {}).get("aux") or {}).items():
            if self.bump_axis(name, delta):
                changed = True
        for name, delta in (drives or {}).items():
            if self.bump_drive(name, delta):
                changed = True
        for name, delta in (physiology or {}).items():
            if name not in (self.data.get("physiology") or {}):
                continue
            try:
                current = float(self.data["physiology"].get(name, 0.0))
                value = max(0.0, min(1.0, current + float(delta)))
                self.set_physiology(**{name: value})
                changed = True
            except (TypeError, ValueError):
                continue
        self._sync_axes()
        return changed

    def apply(self, event, weight=1.0, now=None):
        """把一件事写进心相：事件 → 评价 → 九维。

        ``weight`` 是关系权重（越亲近/越对立越大）。helper 模块缺失时才退回
        旧的 IMPACTS 表（那张表只影响当前进程，不影响落库结构）。
        """
        name = str(event)
        now = float(now if now is not None else self._now())
        factor = _clamp(weight, 0.0, 2.5) if weight else 1.0
        applied = False
        if _EVENTS is not None and _TRANSITION is not None and _EVENTS.known(name):
            result = _TRANSITION.transition(_EVENTS.appraise(name, 1.0), factor)
            self._absorb(result, _EVENTS.drives_for(name), _EVENTS.physiology_for(name))
            applied = True
        if not applied:
            table = IMPACTS.get(name)
            if not table:
                return self
            for path, delta in table.items():
                change = delta * factor
                if path.startswith("drive."):
                    self.bump_drive(path.split(".", 1)[1], change)
                    continue
                if path == "joy":
                    self.bump_axis("valence", change)
                    continue
                self.bump_axis(path, change)
        meta = self.data.setdefault("meta", {})
        meta["updated_at"] = int(now)
        meta["last_event"] = name
        meta["last_event_at"] = now
        self.evaluate_state(now=now)
        self.maybe_save(now=now)
        return self

    def apply_legacy(self, steps, weight=1.0, now=None):
        """七情六欲的增量 → 评价 → 九维（``feel_bump`` 的唯一落点）。

        2026-12-04：这条链以前是 human_state._mental_bump 自己写的映射，
        和评价层各算一遍；现在只有这里一处，旧引擎只是对外读数。
        """
        if not steps:
            return self
        now = float(now if now is not None else self._now())
        applied = False
        if _TRANSITION is not None:
            appraisal = _TRANSITION.appraise_legacy(steps)
            result = _TRANSITION.transition(appraisal, weight)
            self._absorb(result, _TRANSITION.legacy_drives(steps),
                         _TRANSITION.legacy_physiology(steps))
            applied = True
        if not applied:
            self._legacy_bump(steps)
        self.data.setdefault("meta", {})["updated_at"] = int(now)
        self.evaluate_state(now=now)
        self.maybe_save(now=now)
        return self

    def _legacy_bump(self, steps):
        """helper 缺失时的兜底：旧 _mental_bump 的同一张映射。"""
        def get(key):
            try:
                return float((steps or {}).get(key, 0.0) or 0.0)
            except (TypeError, ValueError):
                return 0.0

        k = 1.0 / 55.0

        def push(name, delta):
            if delta:
                self.bump_axis(name, max(-0.30, min(0.30, delta * k)))

        push("valence",
             get("joy") + get("surprise") * 0.3
             - get("sadness") * 0.9 - get("anger") * 0.7 - get("fear") * 0.6)
        push("stress", get("anger") * 0.8 + get("fear") * 0.7 + get("sadness") * 0.4)
        push("arousal", get("surprise") * 0.5 + get("anger") * 0.3)
        push("attachment",
             get("love") * 0.7 + get("desire_body") * 0.4
             + get("desire_mind") * 0.35 + get("desire_ear") * 0.3)
        push("hunger", get("hunger") * 0.6)
        push("energy", get("energy") * 0.6)

    def apply_heartflow(self, name, severity=None, now=None):
        """心流事件（medical/period/trip/tease…）→ 评价 → 九维。

        ``misc.emit_event`` / ``misc.feel`` 是五插件唯一的事件入口，
        在那里接一次就够了；不要再让七情六欲自己算一套。
        """
        if _EVENTS is None:
            return self
        event, appraisal = _EVENTS.heartflow_event(name, severity)
        if not event or not appraisal:
            return self
        now = float(now if now is not None else self._now())
        if _TRANSITION is not None:
            self._absorb(_TRANSITION.transition(appraisal, 1.0),
                         _EVENTS.drives_for(event), _EVENTS.physiology_for(event))
        meta = self.data.setdefault("meta", {})
        meta["updated_at"] = int(now)
        meta["last_event"] = event
        meta["last_event_at"] = now
        self.evaluate_state(now=now)
        self.maybe_save(now=now)
        return self

    # ------------------------------------------------------------------
    # 旧七情六欲：只做兼容 / 迁移，不在正常运行期重复灌入
    # ------------------------------------------------------------------
    def _legacy_axes(self, feel):
        """把旧七情六欲读数投影成心相连续量（只做一次坐标换算）。"""
        if not isinstance(feel, dict) or not feel:
            return {}

        def num(key, default=50.0):
            try:
                return float(feel.get(key, default))
            except (TypeError, ValueError):
                return default

        base = num("base", 34.0)

        def rel(key, default=0.0):
            # 旧刻度：base=常态；离常态越远情绪越强
            return _clamp(0.5 + (num(key, base) - base) / 120.0 + default)

        joy = rel("joy")
        sadness = rel("sadness")
        anger = rel("anger")
        fear = rel("fear")
        love = rel("love", 0.1)
        surprise = rel("surprise")
        valence = _clamp(
            0.5 + (joy * 0.8 + love * 0.3 + surprise * 0.1)
            - (sadness * 0.7 + anger * 0.6 + fear * 0.5)
        )
        arousal = _clamp(0.30 + anger * 0.30 + fear * 0.25 + surprise * 0.30 + joy * 0.15)
        stress = _clamp(0.18 + anger * 0.45 + fear * 0.40 + sadness * 0.30)
        attachment = _clamp(0.40 + love * 0.55)
        return {
            "valence": valence,
            "arousal": arousal,
            "stress": stress,
            "attachment": attachment,
            # 生理是事实，旧读数 0~100
            "energy": _clamp(num("energy", 60.0) / 100.0),
            "hunger": _clamp(num("hunger", 50.0) / 100.0),
        }

    def observe_legacy(self, feel, now=None):
        """兼容/调试：用旧读数校准连续量。

        正常运行期**不再**从 mental_tick 调用它；迁移只走 migrate_legacy 一次。
        """
        values = self._legacy_axes(feel)
        if not values:
            return self
        axes = self.data["axes"]
        for name in ("valence", "arousal", "stress"):
            self._set_axis(name, axes[name] * 0.6 + values[name] * 0.4)
        self._set_axis("attachment", axes["attachment"] * 0.7 + values["attachment"] * 0.3)
        self._set_axis("energy", values["energy"])
        self._set_axis("hunger", values["hunger"])
        self.evaluate_state(now=now)
        return self

    def migrate_legacy(self, feel, now=None):
        """新库第一次建立时，从旧七情六欲迁移一次；之后永不重复。"""
        meta = self.data.setdefault("meta", {})
        if meta.get("migrated_from_legacy"):
            return False
        now = float(now if now is not None else self._now())
        values = self._legacy_axes(feel)
        for name, value in values.items():
            self._set_axis(name, value)
        meta["migrated_from_legacy"] = "legacy" if values else "none"
        meta["migrated_at"] = int(now)
        self.evaluate_state(now=now)
        self.maybe_save(now=now, force=True)
        return bool(values)

    def set_physiology(self, **values):
        """生理适配器写入（能量/疲劳/饥饿/睡意/疼痛，0~1 或 0~100）。"""
        for name, value in values.items():
            if name not in self.data["physiology"]:
                continue
            try:
                number = float(value)
            except (TypeError, ValueError):
                continue
            if number > 1.0:
                number /= 100.0
            if name in self.data["axes"]:
                self._set_axis(name, number)
            else:
                # pain 这类只在 physiology 里的量：没有轴可镜像，直接写生理层
                number = _clamp(number)
                if abs(number - float(self.data["physiology"].get(name, -1))) >= 1e-4:
                    self.data["physiology"][name] = number
                    self._dirty = True
        return self

    def set_focus(self, text, ttl=None, kind="normal", now=None):
        """她现在在意什么（等他下班/在改代码/刚吵完架）。到点自动过期。

        ``kind`` 取 short(15 分钟)/normal(1 小时)/important(3 小时)/relation(24 小时)；
        显式给 ``ttl`` 时以 ttl 为准，但一律不超过 FOCUS_MAX_TTL。
        """
        text = str(text or "").strip()
        now = float(now if now is not None else self._now())
        if not text:
            if (self.data.get("focus") or {}).get("text"):
                self.data["focus"] = {"text": "", "until": 0, "kind": ""}
                self._dirty = True
            return self
        if ttl is None:
            ttl = FOCUS_TTL.get(str(kind or "normal"), FOCUS_TTL["normal"])
        try:
            ttl = int(ttl)
        except (TypeError, ValueError):
            ttl = FOCUS_TTL["normal"]
        ttl = max(60, min(FOCUS_MAX_TTL, ttl))
        self.data["focus"] = {"text": text[:24], "until": int(now + ttl), "kind": str(kind or "")}
        self._dirty = True
        return self

    # ------------------------------------------------------------------
    # 状态判定（唯一迁移入口，迟滞）
    # ------------------------------------------------------------------
    def _scores(self):
        """各状态得分 0~1：0 = 休息点，1 = 该状态顶满（换算见 _normalized_scores）。"""
        return _normalized_scores(self.data["axes"])

    def _scores_raw(self):
        a = self.data["axes"]
        valence, arousal, stress = a["valence"], a["arousal"], a["stress"]
        attachment, energy = a["attachment"], a["energy"]
        tension, security = a["tension"], a["security"]
        positive = max(0.0, valence - 0.5) * 2.0
        negative = max(0.0, 0.5 - valence) * 2.0
        return {
            CALM: 0.55 * (1.0 - abs(valence - 0.5) * 2.0) + 0.45 * (1.0 - stress),
            CHEERFUL: 0.70 * positive + 0.30 * energy,
            EXCITED: 0.55 * arousal + 0.45 * positive,
            DOWN: 0.65 * negative + 0.35 * (1.0 - energy),
            IRRITATED: 0.55 * stress + 0.25 * arousal + 0.20 * tension,
            TENSE: 0.60 * stress + 0.20 * (1.0 - energy) + 0.20 * arousal,
            CLINGY: 0.65 * attachment + 0.20 * (1.0 - security) + 0.15 * (1.0 - energy),
            DISTANT: 0.55 * (1.0 - attachment) + 0.25 * tension + 0.20 * (1.0 - arousal),
        }

    def _intensity(self):
        """强度 = 连续量整体偏离「安静态」的幅度（不是状态分数）。

        这样「平静」天然是低强度（不会出现「很平静」），而「烦躁/依恋」被推起来
        时强度自然变大；也就不用为每个状态单独标定强度。
        """
        a = self.data["axes"]
        rest = {"valence": 0.55, "arousal": 0.32, "stress": 0.22, "tension": 0.20, "attachment": 0.55}
        devs = [abs(a.get(name, 0.5) - base) for name, base in rest.items()]
        dev = sum(devs) / max(1, len(devs))
        return _clamp(0.16 + dev * 2.4)

    def evaluate_state(self, now=None, decayed=False):
        """唯一状态迁移入口：当前状态 → 候选 → 门槛 → 停留 → 是否迁移。

        ``decayed=True`` 表示这次是时间推进触发的重判（不是新事件），
        只有「明显该换了」才动，避免光靠衰减把状态甩来甩去。
        强刺激（分数差 ≥ STRONG_BREAK）仍然可以穿透停留期。
        """
        now = float(now if now is not None else self._now())
        scores = self._scores()
        emotion = self.data["emotion"]
        current = emotion.get("state") or CALM
        current_score = scores.get(current, 0.0)
        ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
        best_state, best_score = ranked[0]
        second_score = ranked[1][1] if len(ranked) > 1 else 0.0
        try:
            since = float(emotion.get("since") or 0)
        except (TypeError, ValueError):
            since = 0.0
        if since > now + 1:  # 时间回拨
            since = now
            emotion["since"] = int(now)
        dwell = now - since if since else 1e9
        margin = SWITCH_MARGIN if not decayed else SWITCH_MARGIN * 1.6
        # 强刺激可以穿透最小停留时间（一句狠话确实能当场翻脸）；
        # 反过来，强度已经落到底、又该回平静时，也允许立刻退场。
        strong = (best_score - current_score) >= STRONG_BREAK
        release = (
            current != CALM and best_state == CALM and self._intensity() <= RELEASE_INTENSITY
        )
        can_switch = best_state != current and (
            (best_score >= current_score + margin and dwell >= MIN_DWELL) or strong or release
        )
        if can_switch:
            emotion["state"] = best_state
            emotion["since"] = int(now)
            emotion["switch_reason"] = "decay" if decayed else "event"
            self._dirty = True
            self._major = True
        target_intensity = self._intensity()
        # 平滑一下，别让强度跟着单次事件跳
        blend = 0.55 if decayed else 0.45
        old_intensity = float(emotion.get("intensity", 0.3))
        new_intensity = _clamp(old_intensity * blend + target_intensity * (1.0 - blend))
        if abs(new_intensity - old_intensity) >= 0.02:
            self._dirty = True
        emotion["intensity"] = new_intensity
        emotion["score"] = round(scores.get(emotion["state"], best_score), 3)
        emotion["margin"] = round(best_score - second_score, 3)
        self._sync_relation_snapshot()
        if self._update_relation_stage(now):
            self._dirty = True
            self._major = True
        self._update_trend()
        return self

    #: 旧名字：外部/测试还在用 refresh()
    def refresh(self, now=None, decayed=False):
        return self.evaluate_state(now=now, decayed=decayed)

    # ------------------------------------------------------------------
    # 对外结论
    # ------------------------------------------------------------------
    def summary(self, with_focus=True, max_chars=110):
        """给模型的一两行结论。**只有结论，没有内部数值**。"""
        emotion = self.data["emotion"]
        state = emotion.get("state") or CALM
        # 平静不加程度副词：「有点平静」「很平静」都不像人说出来的话
        word = "" if state == CALM else _intensity_word(emotion.get("intensity", 0.35))
        head = "心情：%s%s%s" % (word, state, _arrow(emotion.get("trend", 0)))
        parts = [head]

        energy = self.data["axes"]["energy"]
        if energy >= 0.70:
            parts.append("精力足")
        elif energy <= 0.32:
            parts.append("有点撑不住")
        elif energy <= 0.45:
            parts.append("有点累")

        hunger = self.data["axes"]["hunger"]
        if hunger >= 0.75:
            parts.append("很饿")
        elif hunger >= 0.62:
            parts.append("想吃东西")

        stress = self.data["axes"]["stress"]
        if stress >= 0.72:
            parts.append("心里堵")

        drives = self.data.get("drives") or {}
        top = max(drives.items(), key=lambda kv: kv[1]) if drives else None
        if top and top[1] >= 0.55:
            words = DRIVE_WORDS.get(top[0])
            if words:
                parts.append(words)

        if with_focus:
            focus = self._focus_text()
            if focus:
                parts.append("在意：%s" % focus)

        text = "；".join(parts) + "。"
        if len(text) > max_chars:
            text = text[: max_chars - 1] + "。"
        return text

    def one_liner(self):
        """日志/面板一行。"""
        emotion = self.data["emotion"]
        return "%s%.2f%s / 精力%.2f 饿%.2f 压%.2f" % (
            emotion.get("state"), emotion.get("intensity", 0.0),
            _arrow(emotion.get("trend", 0)),
            self.data["axes"]["energy"], self.data["axes"]["hunger"],
            self.data["axes"]["stress"],
        )

    def snapshot(self):
        """给面板的完整状态（不影响提示词）。"""
        data = json.loads(json.dumps(self.data, ensure_ascii=False))
        data["summary"] = self.summary()
        data["inner_cn"] = dict(INNER_CN)
        data["scores"] = {name: round(score, 3) for name, score in self._scores().items()}
        data["schema_version"] = SCHEMA_VERSION
        return data

    def signature(self):
        """状态指纹：面板/增量注入用来判断「有没有变」。"""
        emotion = self.data["emotion"]
        inner = self.data.get("inner") or {}
        fingerprint = ",".join("%s=%.2f" % (name, float(inner.get(name, 0.0)))
                               for name in INNER_DIMS)
        raw = "%s|%.2f|%d|%s|%s" % (
            emotion.get("state"), emotion.get("intensity", 0.0),
            emotion.get("trend", 0), self.summary(with_focus=False), fingerprint,
        )
        return hashlib.md5(raw.encode("utf-8")).hexdigest()[:12]

    # ------------------------------------------------------------------
    # 与旧系统对齐（只读旧值，写完立刻回写新值）
    # ------------------------------------------------------------------
    def legacy_values(self):
        """按七情六欲的形状给一份读数（对外只读镜像，不是状态源）。

        2026-12-04：以前这张表把 axes 线性映射到 0~100，安静时 joy 就已经 47，
        ``feel_rel`` 再乘 1.2 就顶到 66——明明什么都没发生也像在高兴。
        现在以「每根轴自己的安静值」为 50 分锚点：安静时全部回到 base（34），
        ``feel_rel`` 出来正好 50（平常）。
        """
        a = self.data["axes"]
        inner = self.data.get("inner") or {}
        base = 34.0
        scale = 60.0

        def out(value, rest):
            return round(base + (float(value) - float(rest)) * scale, 1)

        pleasure = inner.get("pleasure", a.get("valence", 0.55))
        arousal = inner.get("arousal", a.get("arousal", 0.32))
        security = inner.get("security", a.get("security", 0.60))
        attachment = inner.get("attachment", a.get("attachment", 0.55))
        affiliation = inner.get("affiliation", 0.58)
        exploration = inner.get("exploration", 0.50)
        return {
            "joy": out(pleasure, _INNER_REST["pleasure"]),
            "anger": out(a.get("stress", 0.22), 0.22),
            "sadness": out(1.0 - pleasure, 1.0 - _INNER_REST["pleasure"]),
            "fear": out(1.0 - security, 1.0 - _INNER_REST["security"]),
            "love": out(attachment, _INNER_REST["attachment"]),
            "disgust": out(a.get("tension", 0.20), 0.20),
            "surprise": out(arousal, _INNER_REST["arousal"]),
            "desire_eye": out(exploration, _INNER_REST["exploration"]),
            "desire_ear": out(affiliation, _INNER_REST["affiliation"]),
            "desire_nose": out(a.get("hunger", 0.38), 0.38),
            "desire_tongue": out(a.get("hunger", 0.38), 0.38),
            "desire_body": out(attachment, _INNER_REST["attachment"]),
            "desire_mind": out(affiliation, _INNER_REST["affiliation"]),
            "hunger": round(float(a.get("hunger", 0.38)) * 100.0, 1),
            "energy": round(float(a.get("energy", 0.60)) * 100.0, 1),
            "base": base,
        }


def axis_default(axes, name, fallback=0.5):
    try:
        return float(axes.get(name, fallback))
    except (TypeError, ValueError):
        return fallback
