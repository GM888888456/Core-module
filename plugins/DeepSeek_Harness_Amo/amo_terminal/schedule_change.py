"""从用户说的话里识别「今天要改的日程」，交给 Amo 去改那一段。

只认明确改变当天行程的说法（去接她 / 提前回家 / 不去了 / 出去吃），
不认泛泛的闲聊。改完会写回 schedule 表，生图和状态都会跟着变。
"""
from __future__ import annotations

import datetime

# (触发词, 新的活动, 分类, 需要的时间推断方式)
#: 每条规则的 kind 决定它在工作日上班时段能不能落地：
#: home（回家）/ pickup（来接我）/ off（不去了、请假）/ sleep（睡觉）算明确改行程，
#: outing（去吃、去超市）/ visit（过来吧）只是聊天，上班时段不挪地点。
_RULES = [
    {
        "keys": ("回来吧", "快回来", "回家吧", "回来呀", "别逛了", "别玩了", "别转了",
                 "回酒店", "回酒店吧", "别在外面", "早点回来"),
        "activity": "收拾一下往回走，回家",
        "place": "家",
        "category": "rest",
        "after": "now",
        "kind": "home",
    },
    {
        "keys": ("过来吧", "过来", "来我这儿", "来陪我", "来找我", "来我这里"),
        "activity": "往他那儿去",
        "place": "他那儿",
        "category": "rest",
        "after": "now",
        "kind": "visit",
    },
    {
        "keys": ("去超市", "去趟超市", "去商场", "去咖啡店", "去公园", "去买点"),
        "activity": "按他说的换个地方",
        "place": "外面",
        "category": "rest",
        "after": "now",
        "kind": "outing",
    },
    {
        "keys": ("来接我", "来接下我", "接我一下", "过来接我", "开车来接", "来接一下",
                 "来接你", "去接你", "接你下班", "接你回去"),
        "activity": "他开车来接我，一起回家",
        "place": "路上",
        "category": "commute",
        "after": "下班",     # 从下班那段开始改
        "kind": "pickup",
    },
    {
        "keys": ("早点回家", "提前回家", "先回去了", "想回家"),
        "activity": "提前收拾东西回家",
        "place": "家",
        "category": "rest",
        "after": "now",
        "kind": "home",
    },
    {
        "keys": ("不去了", "不去了吧", "不加班了", "别加班了"),
        "activity": "不去了，改回家待着",
        "place": "家",
        "category": "rest",
        "after": "now",
        "kind": "off",
    },
    {
        "keys": ("一起吃", "去吃", "出来吃", "出去吃", "请你吃饭"),
        "activity": "和他一起出去吃饭",
        "place": "外面",
        "category": "meal",
        "after": "now",
        "kind": "outing",
    },
    {
        "keys": ("一起睡", "早点睡", "睡吧", "该睡了", "去睡觉"),
        "activity": "上床睡觉",
        "place": "家",
        "category": "sleep",
        "after": "now",
        "kind": "sleep",
    },
]


def detect_schedule_change(text: str) -> dict | None:
    """返回 {activity, place, category, from_now: bool} 或者 None。"""
    raw = str(text or "")
    if not raw:
        return None
    for rule in _RULES:
        if any(k in raw for k in rule["keys"]):
            return {
                "activity": rule["activity"],
                "place": rule["place"],
                "category": rule["category"],
                "from_now": rule.get("after") == "now",
                "kind": rule.get("kind") or "",
            }
    return None


def sender_scope_ok(event) -> bool:
    """谁的话算数：主人/恋人能改她的日程；群里无关人的话只当聊天。

    2026-12-06 agency-consent（与 11-22 上班纠偏事故同根）：群里无关人说
    「明天去 xx」就把她的日程改了会出乱子。只认：私聊（主人）/恋人/管理；
    会话类型判不出时 fail-open（按旧行为放行，不误伤主链路）。
    """
    try:
        if event is None:
            return False
        try:
            if event.is_private_chat():
                return True
        except Exception:
            return True  # 判不出会话类型：按旧行为放行
        try:
            if bool(getattr(event, "amo_sender_is_lover", False)):
                return True
        except Exception:
            pass
        try:
            if bool(event.is_admin()):
                return True
        except Exception:
            pass
        return False
    except Exception:
        return False


def _hhmm_to_min(value) -> int:
    try:
        hour, minute = str(value).split(":")[:2]
        return int(hour) * 60 + int(minute)
    except Exception:
        return -1


def _min_to_hhmm(value: int) -> str:
    value = max(0, min(24 * 60, int(value)))
    return "%02d:%02d" % (value // 60, value % 60)


def _sleep_until(change: dict, cur: int) -> int:
    """睡觉要睡到几点：优先用 change["until"]（醒来时间），默认凌晨睡到 07:00、晚上睡到当天结束。"""
    raw = str(change.get("until") or change.get("sleep_until") or "").strip()
    minutes = _hhmm_to_min(raw) if raw else -1
    if minutes < 0:
        minutes = 7 * 60 if cur < 7 * 60 else 24 * 60
    if minutes <= cur:
        # 23:00 说去睡，醒来时间是次日 07:00：今天剩下的时间都睡
        minutes = 24 * 60
    return max(cur, min(24 * 60, minutes))


#: 家的样子：日程里的 home 名可能只是「观山湖三居室」这种，不含「家」字，
#: 2026-11-23 才发现 _is_home("观山湖三居室") 是 False，到达后 zone 空着。
HOME_WORDS = ("家", "回家", "家里", "小窝", "房间", "宿舍", "居室", "公寓", "住处")


def _is_home(place: str) -> bool:
    text = str(place or "")
    return any(word in text for word in HOME_WORDS)


#: 这些词就是「人在街面上」，别给空 zone 让生图按字符串去猜
STREET_WORDS = ("外面", "街上", "街边", "楼下", "路边", "门口")


def _zone_for(place: str) -> str:
    """到达之后的环境：家给 home，街面给 street，其它地点交给生图按地点名匹配。

    以前到达那格直接继承出发地的 zone（从景区回家，到家那格还是 scenic；
    从家出门，到超市那格还是 home），照片的环境就会和她嘴上说的地点打架。
    2026-11-23 的坑：place 写「外面」却给了空 zone，生图只能按字符串 hash 兜底，
    猜成城市街道，于是 94 秒内从办公室跳到街上。
    """
    text = str(place or "").strip()
    if _is_home(text):
        return "home"
    if any(word in text for word in STREET_WORDS):
        return "street"
    return ""


def _arrive(place: str, hour: int):
    """到达之后干什么：同一处地点轮着写，别每个小时都一句话。"""
    place = str(place or "").strip() or "家"
    if _is_home(place):
        options = ("到家歇一会儿，换身舒服的衣服", "窝着刷手机", "收拾一下屋子")
        return options[hour % len(options)], place, "rest"
    options = ("在%s慢慢逛" % place, "在%s待着看看" % place, "在%s坐一会儿" % place)
    return options[hour % len(options)], place, "play"


#: 工作日上班时段只认这些明确改行程的说法；别的（去吃/去超市/过来吧）只当聊天
WORK_HOURS_KINDS = ("home", "pickup", "off", "sleep")

#: 算「在上班」的 zone / category
WORK_ZONES = ("work", "office")
WORK_CATEGORIES = ("work",)


def _as_minutes(value) -> int:
    """接受 datetime 或已算好的分钟数。"""
    if isinstance(value, bool):
        return -1
    if isinstance(value, int):
        return value
    try:
        return int(value.hour) * 60 + int(value.minute)
    except Exception:
        return -1


def cell_at(items, now):
    """now 落在哪一格（认不出就 None）。"""
    cur = _as_minutes(now)
    if cur < 0:
        return None
    for item in items or []:
        if not isinstance(item, dict):
            continue
        start = _hhmm_to_min(item.get("start"))
        end = _hhmm_to_min(item.get("end"))
        if start >= 0 and end > start and start <= cur < end:
            return item
    return None


def at_work(items, now) -> bool:
    """此刻她是不是正坐在公司的上班格里（日历说的上班时间）。"""
    cell = cell_at(items, now)
    if not cell:
        return False
    zone = str(cell.get("zone") or "").strip()
    category = str(cell.get("category") or "").strip()
    return zone in WORK_ZONES or category in WORK_CATEGORIES


def hold_change(change, items, now):
    """上班时段闲聊不许挪地点：返回 (是否允许, 原因)。

    2026-11-23 13:29：他一句「待会去吃」命中「去吃」规则，把正在上班的她拆成
    「办公室 → 路上 → 外面 → 办公室」，两张照片 94 秒内从办公室跳到街上。
    日历说了今天上班，闲聊就不该把她从工位上搬走。
    """
    if not change:
        return False, ""
    kind = str(change.get("kind") or "")
    if kind in WORK_HOURS_KINDS:
        return True, ""
    if not at_work(items, now):
        return True, ""
    return False, "上班时段不挪地点（%s）" % (kind or "outing")


def apply_change(items: list[dict], change: dict, now: datetime.datetime,
                 transition_minutes: int = 30, hold_hours: int = 3) -> list[dict]:
    """按他的话改日程，但**先让她走过去**：不能上一秒市场、下一秒到家。

    做法：当前这一格拆成三段——
    1. 原活动（到此刻为止）；
    2. 路上一段（默认 30 分钟，可配）；
    3. 到达后的新活动（本格剩下的时间，以及之后 hold_hours 小时内的格子）。
    睡觉、吃饭这两类格子不覆盖，免得把她一天该有的节奏抹平。
    """
    if not items or not change:
        return items
    target_place = str(change.get("place") or "").strip()
    if not target_place:
        return items
    category = str(change.get("category") or "rest")
    cur = now.hour * 60 + now.minute
    try:
        travel = max(5, int(transition_minutes or 30))
    except (TypeError, ValueError):
        travel = 30
    try:
        hold = max(1, int(hold_hours or 3)) * 60
    except (TypeError, ValueError):
        hold = 180
    # 目标本来就是路上（例如「来接我」）就不用再加一段过渡
    if target_place in ("路上", "路上骑车", "车里"):
        travel = 0
    if category == "sleep":
        travel = 0
    arrive = min(cur + travel, 24 * 60)
    sleeping = category == "sleep"
    sleep_end = _sleep_until(change, cur) if sleeping else arrive
    # 到达之后不能还挂着出发时的文案：20:35 他说回家，21:05 到家那格一直写着
    # 「收拾一下往回走，回家」——照片按 place=家 锁成家里，她嘴上却说马上到家。
    # 只有「目标本来就是路上」（travel=0，例如来接我）才沿用他的原话。
    arrival_text = str(change.get("activity") or "").strip() if travel <= 0 else ""
    out = []
    arrived_once = False
    changed = False
    for it in items:
        row = dict(it)
        start = _hhmm_to_min(row.get("start"))
        end = _hhmm_to_min(row.get("end"))
        if start < 0 or end <= start:
            out.append(row)
            continue
        if end <= cur:
            out.append(row)
            continue
        if sleeping:
            # 只把「从现在到醒来」改成睡觉，醒来之后的计划原样保留。
            # 以前这里把当天剩下的格子全改成睡觉，还留着原来的 detail/zone/outfit，
            # 结果面板标题是「睡觉」、小日常还是白天出去玩的内容，衣服也是寝衣。
            if start >= sleep_end:
                out.append(row)
                continue
            if start < cur:
                head = dict(row)
                head["end"] = _min_to_hhmm(cur)
                out.append(head)
            mid_start = max(start, cur)
            mid_end = min(end, sleep_end)
            if mid_start < mid_end:
                out.append({
                    "start": _min_to_hhmm(mid_start), "end": _min_to_hhmm(mid_end),
                    "activity": "睡觉", "place": target_place or "家",
                    "category": "sleep", "zone": "home",
                    "mood": row.get("mood") or "平静", "effects": {},
                    "outfit": "",
                })
            if end > sleep_end:
                tail = dict(row)
                tail["start"] = _min_to_hhmm(sleep_end)
                out.append(tail)
            changed = True
            continue
        keep_until = min(cur, end)
        if start <= cur < end:
            # 1) 原来的活动到此刻
            if keep_until > start:
                head = dict(row)
                head["end"] = _min_to_hhmm(keep_until)
                out.append(head)
            # 2) 在路上
            road_end = min(arrive, end)
            if road_end > cur:
                out.append({
                    "start": _min_to_hhmm(cur), "end": _min_to_hhmm(road_end),
                    "activity": ("收拾一下往家走，在路上" if _is_home(target_place)
                                 else "往%s去，在路上" % target_place),
                    "place": "路上", "category": "commute", "zone": "road",
                    "mood": row.get("mood") or "平静", "effects": {}, "transition": True,
                    # 在路上穿的就是出门那套，继承出发格；不继承的话拍照会读到空，
                    # 生图就自己编一套出来（同一天三张照片三种衣服的根源之一）
                    "outfit": str(row.get("outfit") or "").strip(),
                })
            # 3) 到达之后
            if end > arrive:
                if not arrived_once and arrival_text:
                    text, place, cat = arrival_text, target_place, category
                    arrived_once = True
                else:
                    text, place, cat = _arrive(target_place, (arrive // 60) % 24)
                out.append({
                    "start": _min_to_hhmm(arrive), "end": _min_to_hhmm(end),
                    "activity": text, "place": place, "category": cat,
                    "zone": _zone_for(place), "mood": row.get("mood") or "平静",
                    "effects": {}, "arrived": True,
                    "outfit": str(row.get("outfit") or "").strip(),
                })
            changed = True
            continue
        # 未来的格子：到达前是路上，到达后 hold_hours 内是目的地
        if start < arrive:
            out.append({
                "start": _min_to_hhmm(start), "end": _min_to_hhmm(min(arrive, end)),
                "activity": ("收拾一下往家走，在路上" if _is_home(target_place)
                             else "往%s去，在路上" % target_place),
                "place": "路上", "category": "commute", "zone": "road",
                "mood": row.get("mood") or "平静", "effects": {}, "transition": True,
            })
            if end > arrive:
                if not arrived_once and arrival_text:
                    text, place, cat = arrival_text, target_place, category
                    arrived_once = True
                else:
                    text, place, cat = _arrive(target_place, (arrive // 60) % 24)
                out.append({
                    "start": _min_to_hhmm(arrive), "end": _min_to_hhmm(end),
                    "activity": text, "place": place, "category": cat,
                    "zone": _zone_for(place), "mood": row.get("mood") or "平静",
                    "effects": {}, "arrived": True,
                    "outfit": str(row.get("outfit") or "").strip(),
                })
            changed = True
            continue
        # 以前这里是 `not _is_home(place) == _is_home(target)`：公司和外面都
        # 「不是家」，被判成没变化，于是外面只占 30 分钟，前后继续是办公室。
        # 现在只要这一格不是目标地点就跟着改：出门就一路到底。
        if (start < arrive + hold
                and str(row.get("category") or "") not in ("sleep", "meal")
                and str(row.get("place") or "").strip() != target_place):
            text, place, cat = _arrive(target_place, (start // 60) % 24)
            row["activity"] = text
            row["place"] = place
            row["category"] = cat
            row["zone"] = _zone_for(place)
            row["arrived"] = True
            changed = True
        out.append(row)
    return out if changed else items


# ---------------------------------------------------------------
# 她说「今天要上班 / 公司叫我」：休息日骨架要自己改成上班日
# （2026-11-21：周六排成休息日，上午公司电话打来，日程却还写逛商场）
# ---------------------------------------------------------------
WORK_FACT_WORDS = ("上班", "去公司", "回公司", "在公司", "公司叫", "公司让", "公司有事",
                   "公司电话", "加班", "单位", "工位", "领导叫", "被叫回公司")
WORK_NEGATIVE_WORDS = ("不用上班", "不上班", "不去公司", "不用去公司", "不用去",
                       "请假", "休息", "放假", "没去公司")

#: (起, 止, 活动, 地点, zone, category)：现在→下班之间的格按这个改
WORK_SLOTS = (
    (6 * 60, 12 * 60, "在单位上班，处理手头的事", "集团·工位", "work", "work"),
    (12 * 60, 13 * 60, "在公司附近吃午饭", "公司附近", "work", "meal"),
    (13 * 60, 18 * 60, "在单位上班", "集团·工位", "work", "work"),
    (17 * 60, 18 * 60, "下班，坐车回家", "路上", "commute", "commute"),
)


def workday_fact(text: str) -> bool:
    """这句话是不是在说「我今天要上班 / 在公司 / 被公司叫」。"""
    raw = str(text or "")
    if not raw or any(word in raw for word in WORK_NEGATIVE_WORDS):
        return False
    return any(word in raw for word in WORK_FACT_WORDS)


def apply_workday(items, now_min: int, workplace: str = ""):
    """把今天从现在到下班之间的格改成上班/午饭/下班，返回 (新列表, 改了几格)。

    已经过去的格不动；19:00 以后（到家）不动；睡觉格不动。
    ``workplace`` 是世界观里的单位名（人格识别的），没有就用「集团·工位」。
    """
    place_text = str(workplace or "").strip() or "集团·工位"
    out = []
    changed = 0
    for item in items or []:
        if not isinstance(item, dict):
            out.append(item)
            continue
        row = dict(item)
        start = _hhmm_to_min(row.get("start"))
        if start >= now_min and start < 19 * 60 and row.get("category") != "sleep":
            for begin, end, activity, place, zone, category in WORK_SLOTS:
                if begin <= start < end:
                    row["activity"] = activity
                    row["place"] = place_text if category in ("work", "commute") else place
                    row["zone"] = zone
                    row["category"] = category
                    row["detail"] = ""
                    row["spot"] = ""
                    row["transit"] = "地铁" if category in ("work", "commute") else ""
                    changed += 1
                    break
        out.append(row)
    return out, changed
