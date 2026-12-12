# -*- coding: utf-8 -*-
"""拍照提示词：日程管内容、母图管身份、模型管动作。

2026-12-01 用户方案（原文）：
  场景 = 当前日程 / 服装 = 当前日程 / 发型 = 当前日程
  脸部、眼睛、眼镜 = 母图 ref_body.png
  姿态 = 模型自由生成；拍摄方式 = 自拍 / 他拍
任何一块缺了都不许让模型自己编，用系统默认值。

2026-12-06 母图换人（用户口径「锁定这张脸、锁定这个身材比例」）：
  母图 = character_reference.png 三视图定稿（黑长直＋水手服＋粉格裙，
  155cm 娇小、约六头身）；旧 ref_body.png（戴眼镜的另一张脸）
  已改名隔离，身份锁整段重写为锁脸＋锁身材比例。
2026-12-06 眼镜升级（用户口径「她戴眼镜才好看」）：
  眼镜定型为细边圆框，身份锁/锁句/negative 同步改为「佩戴＋防变形」；
  带眼镜新锚 character_reference_glasses.png 优先作母图。
2026-12-06 眼镜回退（用户口径「眼镜锁不上就不锁」）：
  回到无眼镜定稿（character_reference.png 三视图）；眼镜锚退役改名隔离；
  身份锁恢复「母图人物不戴眼镜：禁止画出眼镜」；锁脸＋锁身材不变。
"""

#: 身份锁：一句话把脸/发型/身材比例钉到母图三视图上，不再堆人设外观。
#: 2026-12-06 母图换成 character_reference.png 定稿（黑长直＋水手服＋粉格裙，
#: 155cm 娇小、约六头身、不戴眼镜）：旧版锁的是戴眼镜的旧角色，已整段重写。
IDENTITY_LOCK = (
    "【人物锁定】脸部、五官和身材比例严格参考母图三视图：脸型（圆脸、轮廓柔和）、"
    "五官比例、眼睛形状与眼距、眉眼关系、肤色、年龄感都与母图一致；"
    "155cm 娇小、约六头身、纤细匀称，腿身比例与母图一致；"
    "发型和衣服以【发型】【服装】块为准，不被母图锁死；"
    "禁止换脸、重新设计五官、改变年龄感、用美颜改变脸部特征；"
    "禁止拉长或压扁身材、改身高；"
    "母图人物不戴眼镜：禁止画出眼镜、镜框；禁止画成戴眼镜的样子或凭空换戴别的眼镜；"
    "发饰耳环只在服装块明确写了时才许出现"
)

#: 姿态：模型自由发挥，只要求“自然、生活化、符合场景和服装”
POSE_BLOCK = (
    "【姿态】按当前场景自由生成一个自然的生活姿态：站着、走着、回头、侧身、坐着、"
    "靠着看景、看向镜头都可以，不要每张都摆同一个姿势"
)

#: 自拍：前置摄像头的物理事实写死，手机本体必须看不见
SELFIE_BLOCK = (
    "【拍摄·自拍】前置摄像头自拍视角：持手机的那只手在镜头外、或被画面裁掉，"
    "因此手机本体不可见，画面里最多出现一只可见的手；"
    "禁止出现手机、手机屏幕、自拍杆，禁止出现第二只拿着手机的手"
)

#: 他拍：第三人称视角，但人物锁定照旧
OTHER_BLOCK = (
    "【拍摄·他拍】第三视角的生活抓拍：朋友随手拍、旅行抓拍都行，"
    "半身、全身、近景、侧身、背影回头都可以；人物锁定不变"
)

#: 睡前/睡着/刚醒：这个时间人在床上，眼镜和发饰都摘了。
#: 12-01 那份 IDENTITY_LOCK 写死「禁止摘掉眼镜」是白天方案，夜里必须换掉，
#: 否则她半夜躺床上拍照还戴着镜框、头上还插着发饰。
SLEEP_IDENTITY_LOCK = (
    "【人物锁定】脸型、五官比例、发型和身材比例仍然和母图是同一个人"
    "（圆脸、黑长直、155cm 约六头身）；"
    "但**她已经躺下了**：发卡发饰耳环项链全摘了、"
    "头发自然散开没有造型、素颜；"
    "禁止画出眼镜、镜框、发饰、耳环、项链或任何配饰；"
    "禁止换脸、重新设计五官、加美颜、拉长身材"
)


def is_sleep_talk(text, place=""):
    """这句话/这个场景是不是睡前或睡着了。"""
    body = str(text or "")
    spot = str(place or "")
    words = ("睡", "躺床", "床上", "被窝", "午睡", "刚醒", "赖床", "眯一会")
    if any(word in body for word in words):
        return True
    return False


#: 发型默认基线（可变项）：日程/配置给了发型就用给的；没给才用她的定妆发型。
#: 2026-12-06 lockv2：发型从锁定项移到可变项，这里只是「没安排时」的默认值。
DEFAULT_HAIRSTYLE = "黑长直发及腰配空气刘海"

#: 没有日程时也不许空着（空着模型就会每张换一个）
DEFAULT_SCENE = "她此刻所在的地方"
#: 2026-12-06 用户设定：汉服＋JK 为主，兜底也不许是连衣裙/日常便装这种无关款
DEFAULT_OUTFIT = "JK 制服或汉服（衣柜预设）"

#: 服装块后缀：就穿这一套＋不许冒无关裙款
_OUTFIT_BLOCK_NOTE = "（就穿这一套，不要改颜色、款式或加外套；不要连衣裙、礼服或吊带裙）"


def block(label, value):
    value = str(value or "").strip()
    return "【%s】%s" % (label, value) if value else ""


def build_photo_prompt(scene="", outfit="", hairstyle="", photo_mode="normal",
                       pose="", activity="", extra=""):
    """按固定块拼提示词：场景 / 服装 / 发型 / 身份 / 姿态 / 拍摄。

    只用传进来的结构化数据，不做任何「按场景重新搭配」的推断。
    """
    scene = str(scene or "").strip() or DEFAULT_SCENE
    outfit = str(outfit or "").strip() or DEFAULT_OUTFIT
    hairstyle = str(hairstyle or "").strip() or DEFAULT_HAIRSTYLE
    parts = [
        block("场景", scene),
        block("服装", outfit + _OUTFIT_BLOCK_NOTE),
        block("发型", hairstyle),
        IDENTITY_LOCK,
    ]
    if str(pose or "").strip():
        parts.append(block("姿态", pose))
    else:
        parts.append(POSE_BLOCK)
    if str(activity or "").strip():
        parts.append(block("正在做", activity))
    if str(photo_mode or "").strip().lower() in ("selfie", "自拍"):
        parts.append(SELFIE_BLOCK)
    else:
        parts.append(OTHER_BLOCK)
    if str(extra or "").strip():
        parts.append(str(extra).strip())
    return "\n".join(parts)


def assemble_photo_prompt(scene="", outfit="", hairstyle="", photo_mode="normal",
                          pose="", activity="", activity_place="", identity="",
                          gender="", persona="", lighting="", extra="",
                          context_lines=None, no_prop=False, sleeping=False):
    """给引擎用的最终拼装：结构化字段 → 固定顺序的块。

    2026-12-01 用户方案第十二节：块顺序固定为
      场景 → 服装 → 发型 → 人物锁定 → 姿态 → 正在做 → 拍摄 → 光线 → 附注
    ``extra`` 是聊天那边顺带给的画面提示，只当姿态/画面的参考，不许改前面五块。
    """
    parts = []
    scene = str(scene or "").strip() or DEFAULT_SCENE
    outfit = str(outfit or "").strip() or DEFAULT_OUTFIT
    hairstyle = str(hairstyle or "").strip() or DEFAULT_HAIRSTYLE
    parts.append(block("场景", scene))
    parts.append(block("服装", outfit + _OUTFIT_BLOCK_NOTE))
    parts.append(block("发型", hairstyle))
    if sleeping:
        parts.append(SLEEP_IDENTITY_LOCK)
        parts.append(block("此刻", "她已经躺下了，最多睁眼看一下，别摆拍、别坐起来化妆"))
    else:
        parts.append(str(identity or "").strip() or IDENTITY_LOCK)
    if str(gender or "").strip():
        parts.append(block("性别", gender))
    if str(persona or "").strip():
        parts.append(block("身份", persona))
    parts.append(block("姿态", pose) if str(pose or "").strip() else POSE_BLOCK)
    if str(activity or "").strip():
        doing = str(activity).strip()
        if str(activity_place or "").strip():
            doing += "（%s）" % str(activity_place).strip()
        parts.append(block("正在做", doing))
    if str(lighting or "").strip():
        parts.append(block("光线", lighting))
    if str(photo_mode or "").strip().lower() in ("selfie", "自拍"):
        parts.append(SELFIE_BLOCK)
    else:
        parts.append(OTHER_BLOCK)
    if no_prop:
        parts.append(block("手", "除了持手机的那只手（在画面外），另一只手做姿态里那个动作，不拿别的道具"))
    if str(extra or "").strip():
        parts.append(block("画面提示", str(extra).strip() + "（只取动作和构图，不许改上面的场景/服装/发型/长相）"))
    lines = [line for line in parts if line]
    for line in (context_lines or []):
        text = str(line or "").strip()
        if text:
            lines.append(text)
    lines.append("手机随手拍的原片质感，真实生活抓拍，画面干净，只有人和景物本身")
    return "\n".join(lines)


__all__ = ["IDENTITY_LOCK", "SLEEP_IDENTITY_LOCK", "is_sleep_talk", "POSE_BLOCK", "SELFIE_BLOCK", "OTHER_BLOCK",
           "DEFAULT_HAIRSTYLE", "build_photo_prompt", "assemble_photo_prompt"]
