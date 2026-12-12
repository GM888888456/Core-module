# -*- coding: utf-8 -*-
"""动机客户端：桥接数据平台 ``POST /v1/motivation/intend``。

供 ``life_timeline.py`` 用动机驱动的 ``rank_intentions`` 替代随机选点
（Agent10 整合）。**fail-open**：路由不可达 / 未配置 / 返回异常时返回
``None``，调用方回退到 life_timeline 现有本地逻辑，绝不阻断生活模拟。

配置与 ``AmoDataGateway`` 共用同一套环境变量（AMO_DATA_API_URL /
AMO_DATA_API_TOKEN / AMO_DATA_TIMEOUT，及 /AstrBot/data/amo_data.env 白名单
加载），因此部署侧无需新增配置项。本模块只依赖标准库（urllib/json/os/
asyncio），不引入新依赖，也不打开数据库连接。

典型用法（life_timeline 侧）::

    from .motivation_client import fetch_ranked_intentions

    intentions = await fetch_ranked_intentions(
        mood=feel_snapshot(), energy=energy, money=money,
        weather=weather, interests=interests, past=recent_past,
    )
    if intentions:
        top = intentions[0]          # 排序意愿，带 drivers/evidence + evaluation
        reason = (top.get("evaluation") or {}).get("plan_change_reason")
    else:
        ...  # 回退本地随机/规则逻辑（fail-open）
"""

from __future__ import annotations

import asyncio
import json
import os
import urllib.error
import urllib.request
from typing import Any, Callable

#: 与 AmoDataGateway 相同的固定 env 文件位置（AstrBot 容器内挂载）。
_AMO_ENV_FILE = "/AstrBot/data/amo_data.env"

#: 数据平台动机端点路径。
_INTEND_PATH = "/v1/motivation/intend"

#: 允许从 env 文件加载的键前缀（与 AmoDataGateway._load_env_file 一致）。
_ENV_PREFIX = "AMO_DATA_"


def _load_env_file() -> None:
    """当 environ 未设置 AMO_DATA_API_URL 时，从固定 env 文件补齐白名单键。"""
    if os.environ.get("AMO_DATA_API_URL"):
        return
    try:
        with open(_AMO_ENV_FILE, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, val = line.partition("=")
                key = key.strip()
                if key.startswith(_ENV_PREFIX) and key not in os.environ:
                    os.environ[key] = val.strip()
    except OSError:
        pass


def _clamp_timeout(value: Any, default: float = 6.0) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        parsed = default
    if parsed != parsed or parsed in (float("inf"), float("-inf")):  # NaN/inf
        parsed = default
    return max(1.0, min(30.0, parsed))


def build_intend_payload(
    *,
    mood: dict[str, Any] | None = None,
    energy: float | None = None,
    money: float | None = None,
    weather: str = "",
    interests: list[dict[str, Any]] | None = None,
    past: list[dict[str, Any]] | None = None,
    needs: dict[str, Any] | None = None,
    time_of_day: str = "",
    max_distance_km: float | None = None,
    time_budget_min: float | None = None,
    fallbacks: list[dict[str, Any]] | None = None,
    now: str | None = None,
) -> dict[str, Any]:
    """把 life_timeline 现有的状态片段拼成 /v1/motivation/intend 请求体。

    只映射、不发明：缺少的维度留空，路由侧不会为缺失维度产生驱动因子。
    """
    payload: dict[str, Any] = {}
    if mood:
        payload["mood"] = dict(mood)
    if energy is not None:
        payload["energy"] = energy
    if money is not None:
        payload["money"] = money
    if weather:
        payload["weather"] = weather
    if interests:
        payload["interests"] = list(interests)
    if past:
        payload["past"] = list(past)
    if needs:
        payload["needs"] = dict(needs)
    if time_of_day:
        payload["time_of_day"] = time_of_day
    if max_distance_km is not None:
        payload["max_distance_km"] = max_distance_km
    if time_budget_min is not None:
        payload["time_budget_min"] = time_budget_min
    if fallbacks:
        payload["fallbacks"] = list(fallbacks)
    if now:
        payload["now"] = now
    return payload


class MotivationClient:
    """``/v1/motivation/intend`` 的薄客户端；fail-open，永不抛到调用方。"""

    def __init__(
        self,
        base_url: str = "",
        token: str = "",
        *,
        timeout: float = 6.0,
        transport: Callable[[str, dict[str, Any], float], dict[str, Any]] | None = None,
        logger: Any = None,
    ):
        self.base_url = str(base_url or "").strip().rstrip("/")
        self.token = str(token or "").strip()
        self.timeout = _clamp_timeout(timeout)
        self.transport = transport
        self.logger = logger

    @classmethod
    def from_env(cls, *, logger: Any = None, timeout: Any = None) -> "MotivationClient":
        _load_env_file()
        if timeout is None:
            timeout = os.environ.get("AMO_DATA_TIMEOUT", "6")
        return cls(
            os.environ.get("AMO_DATA_API_URL", ""),
            os.environ.get("AMO_DATA_API_TOKEN", ""),
            timeout=_clamp_timeout(timeout),
            logger=logger,
        )

    @property
    def enabled(self) -> bool:
        """动机端点是只读计算，仅需 base_url + token（不要求 owner_entity_id）。"""
        return bool(self.base_url and self.token)

    # -- transport ---------------------------------------------------------

    def _default_transport(
        self, url: str, payload: dict[str, Any], timeout: float
    ) -> dict[str, Any]:
        """同步 urllib POST；在 ``rank_intentions`` 里经 asyncio.to_thread 调用。"""
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=body,
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Authorization": f"Bearer {self.token}",
            },
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
        if raw[:2] == b"\x1f\x8b":  # gzip（与插件天气请求同款防御）
            import gzip

            raw = gzip.decompress(raw)
        decoded = json.loads(raw.decode("utf-8"))
        if not isinstance(decoded, dict):
            raise ValueError("motivation intend returned a non-object payload")
        return decoded

    async def rank_intentions(
        self, payload: dict[str, Any]
    ) -> list[dict[str, Any]] | None:
        """POST 动机端点，返回排序意愿列表；任何失败都回退 ``None``（fail-open）。

        返回列表元素即路由侧的 ``intentions[]``：每个含 ``intention_id`` /
        ``kind`` / ``label`` / ``score`` / ``drivers``（带 evidence）/
        ``evaluation``（含 ``plan_change_reason``）。
        """
        if not self.enabled:
            self._log("debug", "[amo] motivation 客户端未配置（缺 base_url/token），回退本地逻辑")
            return None
        url = self.base_url + _INTEND_PATH
        transport = self.transport or self._default_transport
        try:
            decoded = await asyncio.to_thread(transport, url, payload, self.timeout)
        except Exception as exc:  # URLError/HTTPError/timeout/JSON/自定义 transport
            self._log("debug", "[amo] motivation intend 调用失败（回退本地逻辑）: %s" % exc)
            return None
        intentions = decoded.get("intentions")
        if not isinstance(intentions, list):
            self._log("debug", "[amo] motivation intend 返回结构异常（回退本地逻辑）")
            return None
        return intentions

    def _log(self, level: str, message: str) -> None:
        logger = self.logger
        if logger is None:
            return
        method = getattr(logger, level, None)
        if callable(method):
            try:
                method(message)
            except Exception:
                pass


async def fetch_ranked_intentions(
    payload: dict[str, Any] | None = None,
    *,
    client: MotivationClient | None = None,
    logger: Any = None,
    **fields: Any,
) -> list[dict[str, Any]] | None:
    """便捷入口：``payload`` 已拼好则直接用，否则由 ``fields`` 拼装。

    返回排序意愿列表，或 ``None``（未配置/不可达/异常 → 调用方回退本地逻辑）。
    """
    if client is None:
        client = MotivationClient.from_env(logger=logger)
    body = payload if payload is not None else build_intend_payload(**fields)
    return await client.rank_intentions(body)


def rank_intentions_sync(
    payload: dict[str, Any],
    *,
    client: MotivationClient | None = None,
    logger: Any = None,
) -> list[dict[str, Any]] | None:
    """同步便捷入口（会阻塞当前线程；仅在无运行中事件循环的同步路径使用）。"""
    if client is None:
        client = MotivationClient.from_env(logger=logger)
    if not client.enabled:
        client._log("debug", "[amo] motivation 客户端未配置，回退本地逻辑")
        return None
    url = client.base_url + _INTEND_PATH
    transport = client.transport or client._default_transport
    try:
        decoded = transport(url, payload, client.timeout)
    except Exception as exc:
        client._log("debug", "[amo] motivation intend 调用失败（回退本地逻辑）: %s" % exc)
        return None
    intentions = decoded.get("intentions")
    return intentions if isinstance(intentions, list) else None


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _time_of_day_from_hour(hour: Any) -> str:
    """hour(0-23) → 引擎认识的 time_of_day；只有深夜会触发引擎的 REST 驱动。"""
    try:
        h = int(hour)
    except (TypeError, ValueError):
        return ""
    if h >= 22 or h < 6:
        return "night"
    return ""


def _payload_from_life_state(state: dict[str, Any]) -> dict[str, Any]:
    """把 life_timeline._motivation_state 的 dict 翻成 /v1/motivation/intend 载荷。

    字段对齐（lead 口径）：mood/energy/weather/interests/past 直接映射；
    cash_cents(分)→money(元)；hour→time_of_day；hunger/satiety→needs.hunger。
    只翻译、不发明：缺失的维度留空，引擎不会为缺失维度产生驱动因子。

    注意：life_timeline 内部 ``hunger`` 键沿用 FEEL 语义＝饱腹度（HIGH=饱），
    与引擎 needs.hunger（HIGH=饿）相反；这里原样透传，吃饭由 life_timeline
    的饭点硬约束兜底，动机排序主要吃 mood/energy/weather/time 这些无歧义信号。
    """
    payload: dict[str, Any] = {}
    mood = state.get("mood")
    if isinstance(mood, dict):
        cleaned = {k: v for k, v in mood.items() if v is not None}
        if cleaned:
            payload["mood"] = cleaned
    if state.get("energy") is not None:
        payload["energy"] = state["energy"]
    needs: dict[str, Any] = {}
    for key in ("hunger", "satiety"):
        if state.get(key) is not None:
            needs["hunger"] = state[key]
            break
    if needs:
        payload["needs"] = needs
    if state.get("cash_cents") is not None:
        payload["money"] = _as_float(state["cash_cents"], 0.0) / 100.0
    elif state.get("money") is not None:
        payload["money"] = state["money"]
    if state.get("weather"):
        payload["weather"] = str(state["weather"])
    tod = _time_of_day_from_hour(state.get("hour"))
    if tod:
        payload["time_of_day"] = tod
    elif state.get("time_of_day"):
        payload["time_of_day"] = str(state["time_of_day"])
    if isinstance(state.get("interests"), list) and state["interests"]:
        payload["interests"] = state["interests"]
    past = state.get("past") or state.get("past_experiences")
    if isinstance(past, list) and past:
        payload["past"] = past
    unresolved = state.get("yesterday_unresolved") or state.get("unresolved")
    if isinstance(unresolved, list) and unresolved:
        payload["yesterday_unresolved"] = unresolved
    if state.get("now"):
        payload["now"] = state["now"]
    return payload


def _flatten_intentions(intentions: list[Any]) -> list[Any]:
    """把路由的结构化意愿拍平成 life_timeline ``decide_by_motivation`` 期望的顶层字段。

    路由返回 ``drivers[].evidence`` 与 ``evaluation.plan_change_reason``；
    Agent10 的 decide_by_motivation 读的是顶层 ``intent["evidence"]`` /
    ``intent["plan_change_reason"]``。这里在插件边界补上顶层别名（原始结构
    保留），让两边都对齐，且 evidence 仍可追溯到具体 state_key。
    """
    flattened = []
    for intent in intentions:
        if not isinstance(intent, dict):
            flattened.append(intent)
            continue
        out = dict(intent)
        if "evidence" not in out:
            drivers = intent.get("drivers")
            if isinstance(drivers, list) and drivers:
                out["evidence"] = {
                    "sources": [d.get("source") for d in drivers if isinstance(d, dict)],
                    "labels": [d.get("label") for d in drivers if isinstance(d, dict)],
                    "evidence": [d.get("evidence") for d in drivers if isinstance(d, dict)],
                }
        if "plan_change_reason" not in out:
            evaluation = intent.get("evaluation")
            if isinstance(evaluation, dict):
                out["plan_change_reason"] = evaluation.get("plan_change_reason")
        flattened.append(out)
    return flattened


def rank_intentions(
    state: dict[str, Any],
    *,
    client: MotivationClient | None = None,
    logger: Any = None,
) -> list[dict[str, Any]] | None:
    """模块级同步入口：life_timeline 的 ``rank_intentions_safe`` 直接调它。

    接收 ``_motivation_state`` 风格的 dict，翻译成 intend 载荷后同步调路由；
    未配置 / 不可达 / 异常 / 空结果一律 ``None``（fail-open，回退随机加权）。
    返回排序意愿列表（每项含 kind/label/score/drivers/evaluation）。
    """
    if client is None:
        client = MotivationClient.from_env(logger=logger)
    if not client.enabled:
        client._log("debug", "[amo] motivation 客户端未配置，回退本地随机加权")
        return None
    payload = _payload_from_life_state(state if isinstance(state, dict) else {})
    url = client.base_url + _INTEND_PATH
    transport = client.transport or client._default_transport
    try:
        decoded = transport(url, payload, client.timeout)
    except Exception as exc:
        client._log("debug", "[amo] motivation intend 调用失败（回退本地随机加权）: %s" % exc)
        return None
    if not isinstance(decoded, dict):
        return None
    intentions = decoded.get("intentions")
    if not isinstance(intentions, list) or not intentions:
        return None
    return _flatten_intentions(intentions)


#: 动机意愿 kind → 主动发起类型（suggest_proactive_initiative 用）
_SOCIAL_INTENT_KINDS = frozenset({"TALK", "WANT_COMPANY", "COMFORT"})
_OUTING_INTENT_KINDS = frozenset({"GO_OUT", "VISIT", "VISIT_NEW_SHOP", "RETURN_TO"})
_REST_INTENT_KINDS = frozenset({"REST", "STAY_HOME", "COOL_DOWN", "IDLE"})


def suggest_proactive_initiative(
    state: dict[str, Any],
    *,
    intentions: list[dict[str, Any]] | None = None,
    logger: Any = None,
) -> dict[str, Any] | None:
    """基于内部状态自主决定「主动发起什么」：关心/陪伴/分享/提醒休息。

    数字生命基础感：不是只应答，而是内部状态（情绪/精力/健康/动机意愿）
    驱动她主动开口。纯函数、可追溯：每个决定带 ``evidence`` 说明是哪条信号
    触发的，不随机。信号不足返回 ``None``（不主动插话）。

    ``state`` 接受 proactive snap 风格（feel_rel/health/period）或动机状态
    风格（mood/energy）；``intentions`` 为 rank_intentions 的排序意愿（可选），
    让「主动发起」与「她当下的意愿」一致。
    """
    state = state if isinstance(state, dict) else {}
    feel: dict[str, Any] = {}
    for key in ("feel", "mood", "emotion"):
        value = state.get(key)
        if isinstance(value, dict):
            feel = dict(value)
            break
    # feel_rel 是关系修正后的读数（含 sadness/fatigue），叠加优先
    feel_rel = state.get("feel_rel")
    if isinstance(feel_rel, dict):
        feel.update(feel_rel)
    health = state.get("health") if isinstance(state.get("health"), dict) else {}
    period = state.get("period") if isinstance(state.get("period"), dict) else {}

    sadness = _as_float(feel.get("sadness"), 50.0)
    joy = _as_float(feel.get("joy"), 50.0)
    fatigue = _as_float(feel.get("fatigue"), -1.0)
    energy = state.get("energy")
    if energy is None:
        energy = feel.get("energy")
    energy = _as_float(energy, 60.0)
    sick = bool(health.get("sick"))
    pain = _as_float(period.get("pain"), 0.0)

    # 动机意愿（如有）：让她主动发起的事和她当下的意愿一致
    top_kind = ""
    top_label = ""
    if isinstance(intentions, list) and intentions and isinstance(intentions[0], dict):
        top_kind = str(intentions[0].get("kind") or "")
        top_label = str(intentions[0].get("label") or "")

    # 1) 身体/情绪难受 → 主动关心（最高优先）
    if sick or pain >= 6 or sadness >= 62 or (fatigue >= 0 and fatigue >= 72):
        signals = []
        if sick:
            signals.append("health.sick")
        if pain >= 6:
            signals.append("period.pain=%.0f" % pain)
        if sadness >= 62:
            signals.append("sadness=%.0f" % sadness)
        if fatigue >= 0 and fatigue >= 72:
            signals.append("fatigue=%.0f" % fatigue)
        return {
            "kind": "comfort",
            "topic_hint": "主动问问他/她今天累不累、要不要陪陪",
            "reason": "内部状态难受（%s），主动关心" % "、".join(signals),
            "evidence": signals,
        }

    # 2) 意愿驱动：想聊天/想人陪 → 主动发起陪伴
    if top_kind in _SOCIAL_INTENT_KINDS:
        return {
            "kind": "company",
            "topic_hint": top_label or "想跟他说说话",
            "reason": "当下意愿是「%s」，主动发起" % (top_label or top_kind),
            "evidence": ["intention.kind=%s" % top_kind],
        }

    # 3) 精力很低 → 主动说想休息（生活节奏：不硬撑）
    if top_kind in _REST_INTENT_KINDS and energy <= 40:
        return {
            "kind": "rest_care",
            "topic_hint": top_label or "想歇一会儿",
            "reason": "精力低（%.0f）且意愿是想休息，主动说一声" % energy,
            "evidence": ["energy=%.0f" % energy, "intention.kind=%s" % top_kind],
        }
    if energy <= 30:
        return {
            "kind": "rest_care",
            "topic_hint": "有点累，想歇会儿",
            "reason": "精力低（%.0f），主动说想休息" % energy,
            "evidence": ["energy=%.0f" % energy],
        }

    # 4) 想出门/看到新东西 → 主动分享
    if top_kind in _OUTING_INTENT_KINDS:
        return {
            "kind": "share",
            "topic_hint": top_label or "想出去走走",
            "reason": "当下意愿是「%s」，主动分享" % (top_label or top_kind),
            "evidence": ["intention.kind=%s" % top_kind],
        }

    # 5) 心情好 → 主动分享开心事
    if joy >= 70:
        return {
            "kind": "share",
            "topic_hint": "心情不错，想跟他说说",
            "reason": "心情好（joy=%.0f），主动分享" % joy,
            "evidence": ["joy=%.0f" % joy],
        }

    # 6) 昨日未竟意愿 → 主动安排/提议接着做（生活节奏：昨天→今天承接）
    unresolved = state.get("yesterday_unresolved") or state.get("unresolved")
    if isinstance(unresolved, list) and unresolved:
        first = unresolved[0] if isinstance(unresolved[0], dict) else {}
        label = str(first.get("label") or "").strip()
        if label:
            return {
                "kind": "arrange",
                "topic_hint": "主动提议：接着昨天没做成「%s」" % label,
                "reason": "昨日未竟意愿承接，主动安排",
                "evidence": ["yesterday_unresolved[0].label=%s" % label],
            }

    # 7) 近期正面经历 → 主动分享经历
    past = state.get("past_experiences") or state.get("past")
    if isinstance(past, list) and past:
        recent = next(
            (p for p in past
             if isinstance(p, dict) and _as_float(p.get("valence"), 0.0) > 0.2),
            None,
        )
        if recent is not None:
            place = str(recent.get("place") or "").strip()
            return {
                "kind": "share_experience",
                "topic_hint": ("主动分享最近去了「%s」的经历" % place) if place
                else "主动分享最近的一件开心事",
                "reason": "近期有正面经历，主动分享",
                "evidence": ["past_experiences.valence>0.2"],
            }

    # 8) 兴趣 → 主动话题
    interests = state.get("interests")
    if isinstance(interests, list) and interests:
        item = interests[0]
        name = str((item.get("item") if isinstance(item, dict) else item) or "").strip()
        if name:
            return {
                "kind": "topic",
                "topic_hint": "主动聊起「%s」" % name,
                "reason": "有可聊的兴趣，主动发起话题",
                "evidence": ["interests[0].item=%s" % name],
            }

    # 9) 作息节奏：深夜主动劝睡/晚安，清晨主动早安（生活节奏，非纯应答）
    hour = _hour_from_state(state)
    if hour is not None:
        if hour >= 23 or hour < 6:
            return {
                "kind": "goodnight",
                "topic_hint": "这么晚了，主动道晚安/劝他早点睡",
                "reason": "作息节奏：深夜（%d 点）主动晚安" % hour,
                "evidence": ["hour=%d" % hour],
            }
        if 6 <= hour < 9:
            return {
                "kind": "morning",
                "topic_hint": "主动道早安/问醒没",
                "reason": "作息节奏：清晨（%d 点）主动早安" % hour,
                "evidence": ["hour=%d" % hour],
            }

    # 10) 天气不好 + 有天气信息 → 主动关心（带伞/添衣/在家）
    weather = _weather_text(state)
    if any(word in weather for word in ("雨", "雪", "storm", "rain", "snow", "雷")):
        return {
            "kind": "care_weather",
            "topic_hint": "主动提醒天气不好/带伞添衣",
            "reason": "天气不好（%s），主动关心" % weather,
            "evidence": ["weather=%s" % weather],
        }

    # 信号不足：不主动插话（交给调用方默认逻辑）
    return None


def _hour_from_state(state: dict[str, Any]) -> int | None:
    """从 state 取当前小时（snap["time"]="HH:MM" 或显式 hour）；取不到返回 None。"""
    hour = state.get("hour")
    if hour is not None:
        try:
            return int(hour) % 24
        except (TypeError, ValueError):
            pass
    time_text = str(state.get("time") or "").strip()
    if ":" in time_text:
        try:
            return int(time_text.split(":", 1)[0]) % 24
        except (TypeError, ValueError):
            return None
    return None


def _weather_text(state: dict[str, Any]) -> str:
    """从 state 取天气文本（snap["weather"] 可能是 dict 或字符串）。"""
    weather = state.get("weather")
    if isinstance(weather, dict):
        return str(weather.get("text") or weather.get("tag") or "")
    return str(state.get("weather_text") or weather or "")


#: snap["feel"] 里的六欲维度（引擎据此产生 TALK/WANT_COMPANY 等社交意愿）
_SNAP_DESIRE_KEYS = ("desire_eye", "desire_ear", "desire_nose",
                     "desire_tongue", "desire_body", "desire_mind")
#: snap["feel_rel"] 里的七情维度（50=平常，与引擎情绪阈值同刻度）
_SNAP_MOOD_KEYS = ("joy", "anger", "sadness", "fear", "love", "surprise")


def state_from_snap(snap: dict[str, Any]) -> dict[str, Any]:
    """把 human_state.snapshot() 的 snap 翻成动机引擎 state（与 _motivation_state 同构）。

    供主动消息路径（proactive）拉取意愿用：snap 的 feel_rel(七情,50=平常)→mood、
    feel(六欲)→mood、feel.energy/hunger→energy/hunger、weather→weather、time→hour。
    只映射不发明；缺的维度留空，引擎不会为缺失维度产生驱动因子。
    """
    snap = snap if isinstance(snap, dict) else {}
    feel_rel = snap.get("feel_rel")
    feel = snap.get("feel")
    state: dict[str, Any] = {}
    mood: dict[str, Any] = {}
    if isinstance(feel_rel, dict):
        for key in _SNAP_MOOD_KEYS:
            if feel_rel.get(key) is not None:
                mood[key] = feel_rel[key]
    if isinstance(feel, dict):
        for key in _SNAP_DESIRE_KEYS:
            if feel.get(key) is not None:
                mood[key] = feel[key]
    if mood:
        state["mood"] = mood
    if isinstance(feel, dict):
        if feel.get("energy") is not None:
            state["energy"] = feel["energy"]
        if feel.get("hunger") is not None:
            state["hunger"] = feel["hunger"]
    weather = snap.get("weather")
    if isinstance(weather, dict):
        state["weather"] = str(weather.get("tag") or weather.get("text") or "")
    elif snap.get("weather_text"):
        state["weather"] = str(snap["weather_text"])
    elif weather:
        state["weather"] = str(weather)
    hour = _hour_from_state(snap)
    if hour is not None:
        state["hour"] = hour
    return state


__all__ = [
    "MotivationClient",
    "build_intend_payload",
    "fetch_ranked_intentions",
    "rank_intentions",
    "rank_intentions_sync",
    "state_from_snap",
    "suggest_proactive_initiative",
]