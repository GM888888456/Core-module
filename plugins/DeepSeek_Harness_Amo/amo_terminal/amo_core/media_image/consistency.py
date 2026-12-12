# -*- coding: utf-8 -*-
"""一致性：同一张脸、同一个环境、同一个姿势。

文生图最难看出来的问题不是画得丑，是「每张都在漂」：

* 上一张还是写字楼，下一张变成街边，招牌还不一样；
* 上一张是这张脸，下一张换了个人；
* 自拍却出现一只手举着手机，或者干脆抱臂站着。

这里把这些约束从主逻辑里拆出来，做成可以单独测的纯函数：

1. ``scene_anchor()`` —— 同一个地点永远给同一段环境描述，换个地点才换环境；
2. ``face_clause()`` —— 脸的锁定句，跟着提示词一起进模型；
3. ``pose_clause()`` —— 自拍/他拍的姿势约束（手机不能入镜、不许抱臂）；
4. ``split_prompts()`` —— 一条指令里要好几张时怎么切。

它不碰网络、不碰事件，只负责把话说对。
"""

from __future__ import annotations

import hashlib

#: 常见地点 → 固定环境。写具体物件而不是形容词，模型才画得出来。
#: 同一地点永远命中同一条，才谈得上「环境一致」。
SCENE_MAP: list[tuple[tuple[str, ...], str]] = [
    # 2026-11-26：地点里写着贵安机房/园区工地，却被 zone=office 画成写字楼。
    # 这三条必须排在「公司/办公室」前面。
    (
        ("机房", "机柜", "数据中心", "服务器房"),
        "机房：两排黑色机柜贴墙立着，指示灯成排地闪，头顶是走线槽和排风管，"
        "冷风从地板缝里往上冒，地面是防静电地板",
    ),
    (
        ("工地", "施工", "塔吊", "脚手架"),
        "园区工地：围挡后面是一片空地，堆着砂石和钢筋，地上有车辙，远处塔吊缓缓转动，"
        "天空开阔",
    ),
    (
        ("园区", "厂区"),
        "园区：柏油路两侧是绿化带，远处几栋玻璃幕墙的楼，路口立着指示牌，风把树叶吹得直响",
    ),
    (
        ("外部", "现场", "户外", "露天"),
        "户外：柏油场地和脚手架围着的一片空地，远处是低矮的厂房，天空开阔，白天的自然光",
    ),
    (
        ("公司", "办公室", "写字楼", "工位", "上班"),
        "现代写字楼办公室，玻璃幕墙，浅灰色地毯，白色工位隔断，"
        "墙上一块深蓝色企业招牌，窗外是城市楼群",
    ),
    (
        ("酒店", "宾馆", "民宿", "客房", "旅馆"),
        "酒店客房，浅色墙面，靠墙一张铺着白色床品的床，床头柜上有一盏暖光台灯，"
        "窗帘半开，窗外是城市或山景，地面铺着浅色地毯",
    ),
    (
        ("家", "宿舍", "房间", "卧室", "客厅", "床上", "小窝", "出租屋"),
        "布置温馨的房间，浅色墙面，木质地板，米色窗帘，"
        "靠墙一张木书桌，桌上有一盏暖光台灯和几本书",
    ),
    (
        ("咖啡", "咖啡馆", "奶茶"),
        "街角咖啡馆室内，深色木桌，皮质卡座，吧台后有一排玻璃吊灯，"
        "墙上挂着黑板菜单，靠窗位置光线明亮",
    ),
    (
        ("地铁", "公交", "车站", "站台"),
        "城市地铁站站台，灰色瓷砖墙面，顶部一排白色灯管，"
        "对面是一块蓝底白字的站名指示牌，远处有闸机",
    ),
    (
        ("街", "路边", "街道", "外面", "路上", "楼下"),
        "城市街道，人行道铺着浅色地砖，路边一排行道树，"
        "身后是连续的沿街店铺和统一制式的店招，远处有斑马线",
    ),
    (
        ("学校", "教室", "图书馆", "自习"),
        "学校自习室，长条木桌，白色立柱，成排的窗户，"
        "墙上贴着浅绿色公告板，桌上有摊开的书和笔袋",
    ),
    (
        ("餐厅", "食堂", "吃饭", "火锅"),
        "小餐厅内景，暖黄吊灯，木质方桌，靠墙一排软椅，"
        "墙上有木质菜单板，桌上摆着餐盘和水杯",
    ),
    (
        ("超市", "商场", "逛街", "便利店"),
        "商场内部，浅色抛光地砖，两侧是玻璃橱窗店铺，"
        "头顶是连续的白光条形灯带，远处有扶梯",
    ),
    (
        ("公园", "湖边", "海边", "沙滩", "山上", "景区"),
        "户外开阔场地，草地与步道，远处是连续的树木和水面，"
        "天空干净，光线自然",
    ),
]

#: 兜底环境：地点识别不出来时用它，但要按地点字符串稳定地挑一条，
#: 绝不能每次随机——随机就是背景乱跳的根源。
FALLBACK_SCENES: tuple[str, ...] = (
    "室内，浅色墙面，木质地板，靠窗有一张桌子和一株绿植，自然光从侧面进来",
    "室内，米色墙面，布艺沙发与矮几，墙上有一幅画，暖光吊灯",
    "半开放空间，木格栅隔断，地面浅灰，窗外能看到成排的树",
)

#: 环境的约束句：光有描述不够，还得明确「不许换」。
ENV_LOCK = (
    "环境固定为上述同一处空间：背景、招牌、陈设、家具位置与上一张保持一致，"
    "不要更换地点，不要出现新的店铺招牌"
)

#: 脸的约束句。模型对「同一个人」不敏感，但对具体特征敏感，所以点名细节。
#: 2026-12-06 母图换成 character_reference.png 三视图定稿（黑长直＋水手服＋粉格裙，
#: 不戴眼镜）：锁脸同时锁身材比例（155cm 娇小、约六头身），并禁画眼镜。
FACE_LOCK = (
    "人物脸部、五官和身材比例必须严格参考母图三视图：保持同一张脸"
    "（圆脸、轮廓柔和）、同样的五官比例、同样的眼睛形状与眼距；"
    "保持 155cm 娇小、约六头身的身材比例，腿身比例与母图一致；"
    "发型和衣服以文字里写的为准，不被母图锁死；"
    "禁止换脸、重新设计五官、用美颜改变人物特征；"
    "禁止拉长或压扁身材、改身高；"
    "母图人物不戴眼镜：禁止画出眼镜、镜框、画成戴眼镜的样子"
)

#: 物理/生活常态约束（2026-12-06 用户反馈：车里站起来拍不符合物理规律）。
#: 姿势必须在所在场景里做得出来；场景/道具/动作符合生活常态与合理合规。
PHYSICS_CLAUSE = (
    "姿势必须符合物理规律与生活常态：姿势只在所在场景里做得出来——"
    "车里就坐着拍（背靠座椅、安全带系着），不许在车里悬空站拍；"
    "桌前就坐下拍、床上就躺坐拍、台阶上就坐拍；"
    "不悬空、不反重力、不出违背重力的站姿；"
    "场景、道具、动作合理合规，不出现违规内容"
)

#: 自拍只钉一条物理事实：一只手拿着手机。机位、构图、姿势、表情都交给模型随场景发挥，
#: 不设固定姿势池（用户 2026-11-15 定：不要固定姿态，让她自己发挥）。
def _pick(pool, seed: str = "") -> str:
    """同一颗种子取同一条；没种子就用第一条（保持旧默认不变）。"""
    text = str(seed or "")
    if not text:
        return pool[0]
    index = int(hashlib.sha256(text.encode("utf-8")).hexdigest()[:8], 16) % len(pool)
    return pool[index]


def selfie_directive(seed: str = "") -> str:
    """自拍总指令：只钉「她自己、一只手拿着手机」，构图姿势不设固定模板。"""
    return (
        "【这是一张自拍】手机前置摄像头，画面里的就是她本人：持手机的那只手在镜头外、"
        "或被画面裁掉，所以手机本体不可见；画面里最多出现一只可见的手，"
        "禁止出现手机、手机屏幕、自拍杆，禁止出现第二只拿着手机的手。"
        "机位、构图、姿势、表情随当下场景自然发挥；画面里只有她一个人，"
        "没有摄影师、没有第二个人，不是别人站在对面拿手机拍。"
    )


#: 默认版本（老代码/测试还按常量取）
SELFIE_DIRECTIVE = selfie_directive()

#: 参考图（母图）只负责「这是谁」：长相、身高比例、发长。
#: 2026-11-23：歪头姿势就是被母图带出来的（图生图会照抄姿态），所以每次都要
#: 正向说明「姿势重新摆」，不能指望负面词。
REF_ONLY_CLAUSE = (
    "参考图只用来定她的脸型、长相、身高比例和身材；发型和衣服以文字里写的为准；"
    "姿势、头部朝向、手放哪里都重新摆；母图是三人并排的三视图，画面里只画她一个人"
)

#: 自拍姿势：必须拿着手机，但手机不能入镜（前置摄像头的物理事实）。
#: 全部写成正向句（GPT 图像系列不吃负面词）。
SELFIE_POSE = (
    "自拍：她一只手举着手机对着自己拍（前置摄像头，手机在画面外）；"
    "另一只手自然垂在身侧，手指放松微屈，或轻放在身前。"
)

#: 只有提示词明确写了在喝/吃，才让她手里拿东西。
SELFIE_POSE_WITH_PROP = (
    "自拍：她一只手拿着手机在拍，手机本身不入镜（前置摄像头看不到手机）；"
    "另一只手拿着提示词里那样吃喝的东西，动作随场景自然。"
)

#: 提示词没写吃喝时用的正向道具句（以前是负面词，模型根本不听）。
#: 2026-11-24（用户口径）：**自拍本来就是举着手机拍的**，手机在镜头外、拍不到；
#: 另一只手不拿别的道具即可。以前这里写成「双手空着/不拿手机」，和 SELFIE_POSE
#: 自相矛盾，模型就画成「握持姿势但手上没东西」——虚空打伞就是这么来的。
def no_prop_clause(selfie: bool = True) -> str:
    if selfie:
        return (
            "一只手在画面外举着手机自拍，另一只手就做姿态里说的那一个动作（按裙摆、托腮、别头发、撑膝盖）；"
            "画面上只出现她本人和她所在的那个地方，环境干净利落"
        )
    return (
        "拍摄者在镜头后方、站在画面外；画面里只有她本人；"
        "她双手自然垂在身侧或轻放在身前，手指放松；"
        "眼前只有环境本身的景物，画面干净利落"
    )


#: 兼容老代码/测试：默认按自拍处理。
NO_PROP_CLAUSE = no_prop_clause(True)

#: 他拍姿势：手机在别人手里，画面里不该出现拍摄者。
OTHER_POSE = (
    "他拍姿势：拍摄者在镜头后方、站在画面外；画面里只有她本人；"
    "她自然地做自己的事，姿态放松，视线自然落在眼前的景物上"
)

#: 不许出现的姿势/物件（配合各后端的负面词使用）。
POSE_NEGATIVE = (
    "手机出现在画面里, 手持手机入镜, 屏幕发光, 双臂环抱, 抱臂, 双手交叉抱胸, "
    "空手举着, 断手, 多只手, 手指畸形, "
    # 2026-12-06 物理/生活常态：车里站拍/悬空这类违背物理的姿势直接禁
    "standing in car, floating, levitating, impossible pose, "
    "车里站拍, 车内悬空站, 悬空"
)

#: 一致性相关的负面词（环境/人物/物件）。
CONSISTENCY_NEGATIVE = (
    "different background, changed location, different signage, different shop sign, "
    "different room, different person, different face, changed furniture, "
    # 她脸上身上没有痣、没有胎记（2026-11-17 用户要求：锁骨那颗痣去掉，不然每张变来变去）
    "mole, beauty mark, birthmark, freckles, 痣, 胎记, 雀斑, "
    # 2026-12-06 lockv2：发型/衣物是可变项，负面词不再锁它们
    # （different hairstyle / different hairstyle length / different outfit /
    #  花纹类条目全移除）；只留环境、脸、身材的防走样
    "different face shape, changed facial proportions, "
    "deformed body, elongated legs, changed height, taller, extra limbs, "
    # 2026-12-06 眼镜回退：角色无眼镜定稿，禁的是「画出眼镜」；
    # 眼镜变形/歪斜/反光那组锁定项随眼镜方案一起退役
    "glasses, eyeglasses, 眼镜, 换脸, 变脸, 身材走样, 腿变长 "
    # 2026-12-06 服装设定：汉服＋JK 为主，连衣裙/礼服不许冒出来
    "dress, one-piece dress, 连衣裙, 礼服, 吊带裙"
)


#: 日程里的 zone → 场景。景点名字千奇百怪（「恐龙遗址园」「老界岭」），
#: 光按名字猜会把户外玩的地方画成室内；Amo 知道这一格是 hotel/scenic/street…
ZONE_SCENES: dict[str, str] = {
    "hotel": "酒店客房，浅色墙面，靠墙一张铺着白色床品的床，床头柜上有一盏暖光台灯，"
             "窗帘半开，窗外是城市或山景，地面铺着浅色地毯",
    "scenic": "户外开阔场地，草地与步道，远处是连续的树木和水面，天空干净，光线自然",
    "park": "户外公园，草地与树荫，长椅和步道，远处有人散步，光线自然",
    "street": "城市街道，人行道铺着浅色地砖，路边一排行道树，身后是沿街店铺",
    "cafe": "街角咖啡馆室内，深色木桌，皮质卡座，吧台后有一排玻璃吊灯，靠窗有大片自然光",
    "restaurant": "小餐厅内景，暖黄吊灯，木质方桌，靠墙一排软椅，桌上摆着餐盘和水杯",
    "home": "独栋别墅的客厅：三层挑高，整面落地窗对着院子，浅灰石材地面，"
            "米色布艺沙发围着一张实木长几，墙边是石材壁炉和书架，窗外有草坪与树影",
    "villa": "独栋别墅的客厅：三层挑高，整面落地窗对着院子，浅灰石材地面，"
             "米色布艺沙发围着一张实木长几，墙边是石材壁炉和书架，窗外有草坪与树影",
    "yard": "庄园前院：修剪整齐的草坪与灌木，石板小径通到台阶，旁边停着一辆深色轿车，"
            "远处是山影与围墙",
    "estate": "庄园外景：一条林荫车道通向主楼，门房在车道口，草坪铺开，"
              "远处是围墙与山影，天光开阔",
    "pool": "庄园后院泳池：深蓝色池水，池边一排躺椅与遮阳伞，"
            "旁边是白色墙面与落地窗，地面是浅色石材",
    "office": "现代写字楼办公室，玻璃幕墙，浅灰色地毯，白色工位隔断，窗外是城市天际线",
    "work": "现代写字楼办公室，玻璃幕墙，浅灰色地毯，白色工位隔断，窗外是城市天际线",
    "commute": "城市地铁站站台，灰色瓷砖墙面，顶部一排白色灯管，对面是蓝底白字的站名指示牌",
    "road": "城市街道，人行道铺着浅色地砖，路边一排行道树，身后是沿街店铺",
    "car": "豪车后排车厢内，米色真皮座椅与深色内饰，车窗外城市街景掠过、带出流动的光斑，"
           "车内顶灯柔和",
    "mall": "商场内部，浅色抛光地砖，两侧是玻璃橱窗店铺，头顶是连续的白光条形灯带",
    # 12.7.0 日程枚举新增的三个 zone：缺了它们，照片背景会退化成随机环境
    # （日程写着在卧室、照片却在咖啡馆），看起来就像她记错了地方。
    "bedroom": "卧室，靠墙一张铺着浅色床品的床，床头一盏暖光小台灯，米色窗帘半开，"
               "木质地板，床边放着一双拖鞋",
    "station": "高铁站候车大厅，高挑的白色钢结构顶棚，一排排金属候车座椅，"
               "远处是蓝色电子显示屏和检票闸机，地面是浅灰色水磨石",
    "city": "城市街景，人行道与绿化带，身后是现代楼宇和沿街店铺，行道树成排，光线自然",
}


#: 地点里出现这些词，说明人不在写字楼里 —— 地点要压过 zone。
#: 2026-11-26 用户口径：「前一秒还在贵安，后一秒就回办公室了？时间逻辑呢！」
PLACE_STRONG = (
    "机房", "机柜", "数据中心", "工地", "园区", "厂区", "现场", "户外", "外部",
    "山", "海", "湖", "沙滩", "景区", "古镇", "老街", "街", "路上", "地铁", "车站",
    "机场", "商场", "市场", "菜场", "医院", "病房", "学校", "操场", "公园", "田",
)


def match_scene(place: str, zone: str = "", extra: str = "") -> str:
    """地点 → 固定环境描述。命中不了就按地点字符串稳定地选一条兜底。

    顺序：地点里有明确的「不在写字楼」线索 → 按地点；否则 zone → 再按地点
    → 语境变体（约会/居家/季节/海边…，``extra`` 带语境词且地名没命中时才用）
    → 兜底。``zone`` 只在她待在室内、地点又没给线索时才算数。
    2026-12-06 多样性：语境变体排在 SCENE_MAP 之后——地名/zone 明确时永远
    优先，多样性不抢一致性。
    """
    text = str(place or "").strip()
    key = str(zone or "").strip().lower()
    # 2026-11-26（用户口径）：她是大小姐，坐 A8 后排——车上可以自拍、可以拍窗外，
    # 所以「车内」优先于 zone=road 的街道取景。
    if any(w in text for w in ("车上", "车内", "后排", "坐车", "车厢")):
        return ZONE_SCENES.get("car", "")
    # 2026-11-26：庄园/泳池要最先判——否则「山庄」里的「山」会命中户外强关键词，
    # 跳过 zone，最后落到「家 → 温馨房间」。
    if any(w in text for w in ("庄园", "山庄", "主楼", "门房", "车道")):
        return ZONE_SCENES.get("estate", "")
    if any(w in text for w in ("泳池", "池边")):
        return ZONE_SCENES.get("pool", "")
    # 2026-11-26（用户口径）：她的「路上」= 坐车（老周开），不是走街上；
    # 地铁/公交/站台/走路 才按街道或车站取景。
    if key == "road" and not any(w in text for w in ("地铁", "公交", "站台", "候车", "人行道", "步行", "走路")):
        return ZONE_SCENES.get("car", "")
    strong = bool(text) and any(word in text for word in PLACE_STRONG)
    if key in ZONE_SCENES and not strong:
        return ZONE_SCENES[key]
    if text:
        for words, scene in SCENE_MAP:
            if any(word in text for word in words):
                return scene
    if key in ZONE_SCENES:
        return ZONE_SCENES[key]
    # 语境变体：地名和 zone 都没命中才轮到它（多样性不抢一致性——
    # 日程 zone 是唯一真相，约会烛光只靠光线点缀叠在家/酒店场景上）
    combined = (text + " " + str(extra or "")).strip()
    ctx = context_scene(combined, seed=combined or text)
    if ctx:
        return ctx
    if not combined:
        return ""
    index = int(hashlib.sha256(combined.encode("utf-8")).hexdigest()[:8], 16)
    return FALLBACK_SCENES[index % len(FALLBACK_SCENES)]


#: 地点彻底未知时用的中性环境：必须有一条，否则模型会把背景画成任何东西。
NEUTRAL_SCENE = (
    "室内，浅色墙面，木质地板，靠墙一张木桌，桌上有一盏台灯和几本书，"
    "侧窗透进自然光"
)



#: 办公场景不写死：按地点换（总裁办公室 / 开放工位 / 会议室 / 前台 / 机房走廊 / 园区露台）
OFFICE_VARIANTS = (
    "总裁办公室：整面落地窗，深色胡桃木长桌，桌上摊着几份文件和一台笔记本，墙上一块深蓝企业招牌，窗外是城市楼群",
    "开放办公区：一排排白色工位，屏幕亮着，隔断上贴着便签，远处玻璃会议室里有人在开会",
    "会议室：长条会议桌，墙上投着数据屏，桌上散着资料和水杯，椅背上搭着外套",
    "总部前台：石材台面，背后是集团 logo 墙，旁边有人进出、刷卡",
    "机房走廊：两侧是机柜，指示灯成排闪，冷风从地板缝里往上冒",
    "园区露台：玻璃护栏，底下是草坪和停着的车，有人拎着咖啡经过",
)


def crowd_clause(place: str = "", zone: str = "") -> str:
    """画面里得有别人——她一个人在公司/街上拍照，是最假的。"""
    z = str(zone or "").strip().lower()
    t = str(place or "")
    if z in ("office", "work") or any(w in t for w in ("公司", "集团", "办公", "会议", "机房")):
        return "这一间只有她自己，办公室的门关着，画面里没有别人"
    if z in ("restaurant",) or any(w in t for w in ("餐厅", "饭店", "食堂", "咖啡")):
        return "旁边几桌有人在吃饭聊天，服务员端着盘子在走，画面里不止她一个人"
    if z in ("mall", "street", "road", "scenic") or any(w in t for w in ("街", "商场", "路", "景区", "逛")):
        return "周围有路人，前后都有人在走动，画面里不止她一个人"
    if z in ("home", "sleep"):
        return "家里只有她自己，安安静静的，画面里没有别人"
    return "画面里不止她一个人，远处有旁人在活动"


def scene_anchor(place: str, fallback_scene: str = "", zone: str = "") -> str:
    """给提示词用的环境块，**永远不为空**。

    优先级：调用方已经解析好的场景（含日程 zone 判定）→ 按地点再匹配 → 中性场景。
    以前的顺序反了：先按地点重算，结果 Amo 明确给的「户外/酒店」被丢掉，
    景点名里没有「景区」两个字就落到随机室内。
    """
    _t = str(place or "")
    _z = str(zone or "").strip().lower()
    _given = str(fallback_scene or "").strip()
    _office_like = _z in ("office", "work") or any(
        w in _t for w in ("公司", "集团", "办公", "会议", "机房", "前台"))
    if _office_like and not _given:
        _idx = int(hashlib.sha256((_t or "office").encode("utf-8")).hexdigest()[:8], 16)
        scene = OFFICE_VARIANTS[_idx % len(OFFICE_VARIANTS)]
    else:
        scene = _given or match_scene(place, zone=zone) or NEUTRAL_SCENE
    return "环境：" + scene + "。" + crowd_clause(_t, _z) + "。" + ENV_LOCK



#: 自拍身体姿态池（2026-11-26 用户口径）：不能总是同一个姿势；
#: 每一条都把「举手机的那只手」和「另一只手在干什么」写清楚，两只手都占住，
#: 模型就没有第三只手去抓杯子/伞/花/袋子。
SELFIE_BODY_POOL = (
    "站直、微微侧身对着镜头，重心落在后脚，一只手在画面外举着手机自拍，另一只手按在裙侧的缝线上。",
    "坐在窗边，一条腿随意搭在另一条上，手机举在画面外，另一只手托着腮，看着镜头。",
    "背靠墙面站着，肩膀贴着墙，手机举在画面外，另一只手把碎发别到耳后。",
    "半转过身回头看镜头，头发被带起一点，手机举在画面外，另一只手抬起来碰了碰领巾。",
    "走路走到一半停下拍，步子还没收，手机举在画面外，另一只手抬到额头前挡了一下阳光。",
    "蹲在路边拍，膝盖并在一起，手机举在画面外，另一只手撑在膝盖上。",
    "趴在床上拍，手机举在画面外，下巴搁在枕头上，另一只手的手指卷着发梢。",
    "站着把手机举高一点俯拍，手机本体不入镜，微微仰头，另一只手垂在身侧、手指放松。",
    "坐在台阶上拍，手机举在画面外，手肘搭在膝盖上，另一只手撑着下巴，眼睛看向镜头。",
    "侧身站着，一只手举着手机（画面外），另一只手抱在胸前，下巴微微抬着。",
    # 2026-12-06 多样性：语境姿势（约会/海边/居家/季节），道具仍不入镜
    "坐在公园秋千上，两手抓着链子，手机举在画面外，回头看向镜头。",
    "在海边蹲下捡贝壳，一只手撑着沙地，手机举在画面外，眯眼看海面。",
    "窝在沙发一角，一只手抱着抱枕，手机举在画面外，脚尖对着镜头方向。",
    "站在樱花树下伸手接一片落花，手机举在画面外，眼睛追着花瓣。",
)

#: 头部/身体朝向池：每次出图按种子换一条。不是固定姿势，是「别每次都歪着」。
#: 2026-11-23 用户口径：照片不能只有一个姿势，但也不能钉死成一个。
HEAD_POSE_POOL = (
    "站直，脸正对镜头，双肩水平，下巴微收",
    "身体侧过去四十五度，头转回来正对镜头",
    "微微仰起一点下巴，视线平视镜头",
    "肩膀一高一低，头顺着肩膀方向轻轻侧，但脸仍朝镜头",
    "略低一点机位，她抬眼看向镜头，头上的空间留白",
    "背对镜头半回头，露出侧脸和一只眼睛",
)


def head_pose(seed: str = "") -> str:
    """这一次她的头部朝向。同一颗种子取同一条，不同张就换。"""
    return _pick(HEAD_POSE_POOL, seed)


# ------------------------------------------------------------------ 多样性：语境/表情/构图/光线
#: 语境关键词 → 场景变体（2026-12-06 多样性：日常/正式/约会/居家/季节/海边…）。
#: 语境词常出现在 activity/提示词里而不是地名；只在 SCENE_MAP 按地名没命中时
#: 才用（地名/zone 明确时永远优先，多样性不抢一致性）。同一颗种子取同一条。
CONTEXT_SCENES: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("约会", "date", "告白", "恋爱"), (
        "夜晚的约会餐厅：靠窗座位点着蜡烛，暖黄串灯在背景里虚成光斑",
        "江边步道的约会散步：霓虹店招一路排开，风把头发吹起，远处摩天轮缓缓转",
    )),
    (("居家", "家居服", "休息", "放假", "窝着"), (
        "居家休息日：沙发上搭着毯子，午后阳光从纱帘斜进来，茶几上有马克杯和摊开的书",
        "居家家居服：玄关的全身镜前，暖白灯光，镜子旁有一株绿植",
    )),
    (("春", "夏", "秋", "冬", "樱花", "银杏", "初雪", "下雪", "蝉鸣", "海边小镇"), (
        "春天樱花道：樱花树落花成阵，花瓣落在发上，远处行人提着纸灯笼",
        "夏天海边小镇：白墙蓝窗框，阳光强烈影子分明",
        "秋天银杏大道：金黄银杏叶铺满地面，阳光从叶隙漏下来",
        "冬天初雪：肩头落着雪，呼吸带白雾，远处店铺暖光",
    )),
    (("海边", "沙滩", "海岛", "度假泳池"), (
        "海边：白沙与浅蓝海面，阳光强烈带反光，海风掀起发丝和裙摆，远处浪线",
        "度假泳池：蓝绿色泳池水面，白色躺椅与遮阳伞，水面反光映在脸上",
    )),
    (("正式", "宴会", "面试", "发布会", "晚宴"), (
        "正式宴会：宴会厅水晶吊灯，长桌摆着花艺，背景是穿正装的人影",
        "正式场合办公：会议室落地窗，墙上数据屏，灯光冷白整齐",
    )),
)

#: 语境 → 光线点缀（叠在时间光线之上，只加氛围不改昼夜）
CONTEXT_LIGHT: tuple[tuple[tuple[str, ...], str], ...] = (
    (("约会", "date", "告白"), "光线带约会氛围：烛光或暖黄串灯为主光，脸上光柔和"),
    (("居家", "家居服", "休息"), "居家光线：暖白室内光，柔和不刺眼"),
    (("海边", "沙滩", "海岛"), "户外强光：水面反光与皮肤高光，影子干净利落"),
    (("正式", "宴会", "面试", "发布会"), "正式场合光线：室内冷白或吊灯光，整齐明亮"),
    (("樱花", "初雪", "银杏", "雪"), "季节自然光：光色随季节偏冷或偏暖，环境色带季节感"),
)

#: 表情池：配合场景换表情，别每张一个笑
EXPRESSION_POOL = (
    "嘴角浅浅笑，眼神柔软",
    "抿着嘴憋笑，眼睛弯成月牙",
    "神情淡淡地回头，视线直直落进镜头",
    "微微歪头，眼睛睁大一点带着好奇",
    "噘着嘴像在思考，指尖碰了下嘴唇",
    "困倦地眯着眼，头发有点乱",
    "笑得敞开露出牙齿，肩膀耸了一下",
    "安静温柔的抿嘴笑，目光落在镜头上",
)

#: 构图池：机位/取景换着来，别每张都是同一张 selfie 模板
COMPOSITION_POOL = (
    "半身近景，脸和肩线是主体",
    "七分身构图，到膝盖以上",
    "全身小人物，环境占大面积、人小景大",
    "越肩背影回头，侧脸轮廓为主体",
    "略低机位，下巴线条干净、头顶留白",
    "略高机位俯拍，眼睛向上看镜头",
    "前景虚化框景（树叶/灯罩/窗帘边），人物在清楚区域",
)


def match_context(text: str = "") -> str:
    """从文本里认语境关键词，返回关键词本身；认不出返回空。"""
    body = str(text or "")
    for words, _variants in CONTEXT_SCENES:
        for word in words:
            if word in body:
                return word
    return ""


def context_scene(text: str = "", seed: str = "") -> str:
    """语境 → 一条场景变体；同一颗种子取同一条（多样性但不乱跳）。"""
    hit = match_context(text)
    if not hit:
        return ""
    for words, variants in CONTEXT_SCENES:
        if hit in words:
            return _pick(variants, seed or str(text or ""))
    return ""


def context_lighting(text: str = "", seed: str = "") -> str:
    """语境 → 光线点缀句；认不出语境返回空串。"""
    body = str(text or "")
    for words, clause in CONTEXT_LIGHT:
        if any(word in body for word in words):
            return clause
    return ""


def expression_clause(seed: str = "") -> str:
    """这一次的表情。同一颗种子取同一条。"""
    return _pick(EXPRESSION_POOL, seed)


# ------------------------------------------------------------------ 季节/生态一致性
#: 2026-12-07 用户反馈：冬天照片冒出桃花——景物必须和所在地（贵阳）的
#: 季节/气候/生态对得上。贵阳＝亚热带湿润气候：冬天湿冷、常绿植被为主、
#: 灰绿调、多雾；应季植物按季给，应季不符的（冬天桃花/樱花/荷花/油菜花）禁。
#: 正向景物词按季节选死（2026-12-07 用户指正：图像模型不吃负向词，
#: 全靠正向词——模型看到正向季节 token 自然出当季景物；中英文都写，
#: 英文 token 对齐 agent011/网关常见写法，中文给模型细节锚点）
SEASON_POSITIVE = {
    "春": "spring, peach and cherry blossoms, fresh green willows；"
          "春景：桃花樱花盛开、新绿柳色、湿润新草",
    "夏": "summer, lotus in bloom, lush deep-green shade；"
          "夏景：荷花盛开、浓绿荫凉、阳光强烈树影密",
    "秋": "autumn, red maple leaves, yellow ginkgo, osmanthus；"
          "秋景：银杏枫叶转黄转红、桂花开放、天高气爽",
    "冬": "winter, evergreen vegetation, cold damp evergreen forest, "
          "grey-green tones；"
          "冬景：常绿阔叶林与樟树、湿冷石阶上的苔藓蕨类、"
          "空气里一层湿雾、植被灰绿常绿为主",
}

#: 当季不符的禁景（进负面词）：冬天冒桃花/樱花这类穿帮直接禁
SEASON_NEGATIVE = {
    "春": "红叶, 银杏黄, 厚雪, 荷花",
    "夏": "红叶, 银杏黄, 雪景, 桃花",
    "秋": "桃花, 樱花, 荷花, 厚雪",
    "冬": "桃花, 樱花, 荷花, 油菜花, blossom, tropical plants, "
          "椰子树, 棕榈, 沙漠, 夏花",
}

#: 天气分带 → 气候色调（复用 agent011 的 weather_band 冷/热判定思路）
BAND_TONE = {
    "cold": "气候湿冷偏凉，光线灰白，植被常绿深沉",
    "hot": "气候湿热，光线强烈，植被浓绿茂密",
    "mild": "气候温润，光线柔和，植被常绿",
}


def season_of(month) -> str:
    """月份 → 季节（北半球）：3-5 春、6-8 夏、9-11 秋、其余冬。"""
    try:
        m = int(month)
    except Exception:
        return ""
    if 3 <= m <= 5:
        return "春"
    if 6 <= m <= 8:
        return "夏"
    if 9 <= m <= 11:
        return "秋"
    return "冬"


def season_clause(place: str = "", month=None, band: str = "") -> str:
    """季节/生态一致性正面句：当季景物＋所在地气候色调＋禁应季不符。"""
    season = season_of(month)
    if not season:
        return ""
    clause = ("季节一致性（%s·%s）：景物必须符合季节与所在地生态——%s"
              % (str(place or "").strip() or "当地", season, SEASON_POSITIVE[season]))
    tone = BAND_TONE.get(str(band or "").strip(), "")
    if tone:
        clause += "；" + tone
    clause += "；禁止应季不符的植物与景观"
    return clause


def season_negative(month=None, band: str = "") -> str:
    """当季不符的禁景负面词；月份认不出返回空串。

    2026-12-07 用户指正：图像模型不吃负向词——这条只是 best-effort
    （支持 negative 的后端顺带挡一下），主锁靠 season_clause 的正向词。
    """
    season = season_of(month)
    if not season:
        return ""
    return SEASON_NEGATIVE[season]


def composition_clause(seed: str = "") -> str:
    """这一次的构图。同一颗种子取同一条。"""
    return _pick(COMPOSITION_POOL, seed)


def selfie_pose(seed: str = "", with_prop: bool = False) -> str:
    """自拍姿势：换着来的身体姿态 + 头部朝向 + 参考图只定长相。"""
    if with_prop:
        base = SELFIE_POSE_WITH_PROP
    else:
        base = "自拍：" + _pick(SELFIE_BODY_POOL, seed)
    return base + "头部朝向：" + head_pose(seed) + "。" + REF_ONLY_CLAUSE + "。"


def pose_clause(selfie: bool, with_prop: bool = False, seed: str = "") -> str:
    """姿势块：姿势＋头部朝向＋表情＋构图＋参考图只定长相。

    2026-12-06 多样性：表情/构图进块（随种子换）；锁脸/锁身材/无眼镜的
    REF_ONLY_CLAUSE 原样保留，多样性不碰一致性。
    """
    if not selfie:
        body = OTHER_POSE + "。头部朝向：" + head_pose(seed) + "。" + REF_ONLY_CLAUSE + "。"
    else:
        body = selfie_pose(seed, with_prop=with_prop)
    return (body + "表情：" + expression_clause(seed) + "。构图：" + composition_clause(seed)
            + "。" + PHYSICS_CLAUSE)


# ------------------------------------------------------------------ 衣服纹样
#: 「同一套衣服」= 同一个套名 → 同一段纹样描述。
#: 文生图每张都会重画布料：格裙的格子间距、汉服的暗纹/绣花每张都不一样，
#: 于是同一天同一套衣服的几张照片看起来像三件不同的衣服。
#: 这里按套名给一套固定的纹样，写进提示词之后布料就不再随机。
#: 键是「套名主线名字」（套名的后半段，如 长安月），值是不许换的纹样。
SET_PATTERN: dict[str, str] = {
    # —— 汉服 ——
    "长安月": "藕荷色齐胸襦裙，裙身满绣缠枝莲与团花暗纹，披帛是同色暗花纱",
    "棠梨煎雪": "月白色立领袄配正红织金马面裙，裙襕是金线缠枝莲织金纹，宁绸暗花底",
    "听雨": "浅烟灰色素色褙子，料子是无纹素缎，只在袖口有一圈极细的同色滚边",
    "未央": "黛蓝色曲裾深衣，衣缘一道黑色宽镶边，通身无花，料子是哑光绢",
    "竹林雪": "竹青色交领襦裙，料子是细密竹叶暗纹，裙摆处暗纹渐稀",
    "青鸾": "石青色圆领袍，胸前背后各一团直径约十厘米的青鸾云纹刺绣",
    "软烟罗": "藕粉色寝衣，软烟罗纱料，通身只有隐约的水波纹，无绣花",
    "轻云": "米白色交领练功衫配月白灯笼裤，料子是无纹棉麻，裤脚一圈细带",
    "琉璃": "杏色坦领半臂配月白齐腰褶裙，半臂上有琉璃色小团花印纹，褶裙纯色无花",
    "雪霁": "雪青色对襟褙子配米白百迭裙，褙子料子是细竖条纹暗纹，裙身纯色",
    # —— JK ——
    "雾蓝格": "藏蓝里子配白色水手领，雾蓝色格裙，格子是等宽浅蓝细格，间距约两指宽",
    "藏青": "纯白长袖衬衫配藏青格裙，格子是藏青底色上细红白细线的大格",
    "樱粉": "纯白短袖衬衫配樱粉格裙，格子是樱粉底色配白色苏格兰格，格线细而密",
    "浅灰": "白色海军领上衣配灰蓝格裙，格子是灰蓝底色上白色粗格，格距较宽",
    "夏日": "白色短袖水手服配米色格裙，格子是米色底上驼色细格，格线很淡",
    "薄荷": "薄荷绿短袖水手服配薄荷格裙，格子是薄荷底色配白色塔特索尔格",
    "黑白": "纯白长袖衬衫配黑白格裙，格子是黑白两色等宽苏格兰格",
    "海军蓝": "白色海军领上衣配藏蓝格裙，格子是藏蓝底上白色极细格，几乎看不出格线",
    "奶油": "纯白短袖衬衫配奶油色格裙，格子是奶油底上奶咖色细格",
    "雾粉": "雾粉短袖水手服配雾粉格裙，裙子是雾粉底上白色细格，格线柔和",
}

#: 套名认不出来时的兜底：整套只穿一种颜色的纯色料子，绝不让它自己编花纹。
PLAIN_PATTERN = "整套是同一颜色的纯色料子，没有任何印花、绣花、格纹或暗纹"


# ------------------------------------------------------------------ 服装形制
#: 「形制」是汉服的朝代款式（宋制/明制/唐制…），和布料纹样是两回事。
#: 只写套名 + 件名时，模型会把褙子画成立领、把齐胸襦裙画成马面裙，
#: 或者干脆画成和服/韩服 —— 2026-11-18 用户反馈说的就是这件事。
#: 键同样是套名（套名的后半段），值是一句必须照画的形制。
SET_FORM: dict[str, str] = {
    "桃夭": ("服装形制（必须一致）：唐制齐胸襦裙，抹胸上襦只到胸线、露肩颈与后背，裙腰系在胸上，"
             "裙长及地，配同色披帛；不许画成立领、马面裙、交领或和服"),
    "薄荷": ("服装形制（必须一致）：宋制抹胸配百迭裙，抹胸平直、露肩颈，外披对襟薄纱，"
             "百迭裙褶子细密、长及脚踝；不许画成立领袄、马面裙或和服"),
    "晴空": ("服装形制（必须一致）：唐制齐胸襦裙，抹胸上襦短、露肩颈，齐胸裙腰线在胸上，"
             "裙身散开、长及地；不许画成马面裙、立领或和服"),
    "月白": ("服装形制（必须一致）：宋制抹胸配褶裙，抹胸素面、露肩颈，外搭同色薄纱披帛，"
             "褶裙长及脚踝；不许画成齐胸襦裙、立领或和服"),
    "藕荷": ("服装形制（必须一致）：明制抹胸配马面裙，抹胸平直、露肩颈，马面裙有宽裙门、"
             "两侧打褶、长及脚踝；不许画成齐胸襦裙、立领袄或和服"),
    "杏白": ("服装形制（必须一致）：唐制抹胸高腰襦裙，抹胸短、露肩颈，高腰线在胸下，"
             "细褶裙长及地；不许画成马面裙、立领或和服"),
    "鹅黄": ("服装形制（必须一致）：唐制抹胸高腰曳地襦裙，抹胸短、露肩颈，裙腰在胸下，"
             "裙摆曳地、缠枝花纹；不许画成马面裙、立领或和服"),
    "樱粉": ("服装形制（必须一致）：宋制抹胸配细褶裙，抹胸暗纹、露肩颈，外披薄纱，"
             "裙长及脚踝；不许画成齐胸襦裙、立领或和服"),
    "水色": ("服装形制（必须一致）：明制抹胸配百迭裙，抹胸细银回纹、露肩颈，"
             "百迭裙细密褶、长及脚踝；不许画成齐胸襦裙、立领袄或和服"),
    "蜜桃": ("服装形制（必须一致）：唐制抹胸齐胸裙，抹胸短、露肩颈，齐胸裙由白到粉渐变、"
             "长及地；不许画成马面裙、立领或和服"),
}

#: 私密十套：白肚兜 + 白内裤 + 白丝，一件不多一件不少。
PRIVATE_FORM = ("服装形制（必须一致）：白色系带肚兜（系颈、系腰、露背），配白色内裤与白色丝袜，"
                "三件都在、都纯白，不许加外袍、睡衣或任何别的衣物")

#: JK 十套：水手服/衬衫固定版型，褶数与领型不随机。
JK_FORM = ("服装形制（必须一致）：JK 制服，上衣是水手领或衬衫（领口系领结/领巾），"
           "下装是箱褶/轮褶格裙（褶数按套名写死），配白色短袜与制服鞋；"
           "不许画成连衣裙、和服或随便一条百褶裙")

#: 寝衣（2026-11-21 取代私密套）：抹胸 + 薄纱齐胸长裙 + 薄纱披帛，长及踝。
NIGHT_FORM = ("服装形制（必须一致）：寝衣式汉服，白色系抹胸（系颈系背）+ 同色薄纱齐胸长裙长及踝 + 薄纱披帛；"
              "薄但完整遮体，不许画成吊带睡衣、睡袍、内衣或短裙")


#: 汉服但套名不在表里时的兜底：不许混朝代、不许画成别国服饰。
FORM_PLAIN = ("服装形制（必须一致）：整套按同一朝代形制画，不许混搭别的朝代款式"
              "（例如宋制不许出现立领/马面裙），也不许画成和服、韩服或影楼装")

# ------------------------------------------------------------------ 市场衣服
#: 市场（Astrbot_Amo_Marketplace）每隔一阵会上一批新衣服，名字形如
#: 「汉服·唐制黑齐胸襦裙」「JK·粉格裙」「黑风衣」「白连衣裙」。
#: 这些衣服没有套名可以查表，于是按「款式 + 颜色」推一条**确定的**花纹：
#: 同一个名字永远得到同一句，不需要人工维护表，新上架也立刻生效。
#:
#: 顺序有意义：先认具体款型（齐胸襦裙比「襦裙」更具体），再认兜底款。
_GARMENT_STYLES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("齐胸襦裙",), "齐胸襦裙，裙身满绣缠枝花，上襦纯色无花，系带与裙色同色"),
    (("百迭裙",), "百迭裙，褶子细密，裙身素面无花，只在裙门有一道窄镶边"),
    (("马面裙",), "马面裙，裙襕是织金缠枝纹，裙身底布纯色暗花"),
    (("圆领袍",), "圆领袍，通身纯色暗纹缎，圆领与袖口一道同色窄缘"),
    (("曲裾", "直裾", "深衣"), "深衣，衣缘一道宽镶边，通身素面无花"),
    (("褙子",), "对襟褙子，料子是细竖条暗纹，通身无绣花"),
    (("襦裙",), "襦裙，上襦纯色，裙身小团花暗纹，腰间一道同色系带"),
    (("练功",), "练功服，无纹棉麻，只在袖口和裤脚有一圈细边"),
    (("寝衣", "睡衣"), "寝衣，软纱料，通身只有隐约的水波纹，无绣花"),
    (("玉佩", "玉簪", "步摇", "发夹", "发带", "簪", "发饰"), "发饰/佩饰，素面无纹，只有打磨后的光泽"),
    (("履", "鞋", "靴"), "鞋，素面，鞋口一道细滚边，无花纹"),
    (("水手",), "水手服，领口与袖口是白色宽条，胸前一枚同色系领结"),
    (("衬衫",), "衬衫，纯色棉料，通身无花，袖口一道细褶"),
    (("格裙", "百褶裙"), "格纹裙，格子是等宽两色细格，格线清晰，间距约两指宽"),
    (("领结", "领带", "领绳"), "领饰，素面无纹，与上衣同色系"),
    (("袜",), "长袜，素面无花纹，袜口一道细边"),
    (("卫衣", "针织衫", "开衫"), "素面针织，通身无印花，只有自然织纹"),
    (("风衣", "外套"), "风衣，素面无花纹，只有腰带与肩线的结构线"),
    (("T恤",), "素面T恤，通身无印花"),
    (("牛仔",), "牛仔布，斜纹清晰，不做水洗做旧"),
    (("连衣裙", "长裙", "半身裙"), "裙装，通身无印花，裙摆自然垂落"),
    (("阔腿裤", "直筒裤"), "裤装，通身无花纹，裤线笔直"),
    (("挎包", "包"), "小挎包，素面无印花"),
)

#: 颜色：只需要认名字里出现的第一个颜色词
_COLORS: tuple[str, ...] = (
    "藏青", "薄荷", "奶油", "雾粉", "雾蓝", "灰蓝", "樱粉", "杏色", "米色",
    "黑", "白", "粉", "蓝", "灰", "杏", "米", "红", "紫", "绿", "黄", "棕",
)


def _color_of(name: str) -> str:
    """取名字里的主色。

    「黑白玉簪」这种双色要保留成「黑白」，不能只取第一个「黑」——
    以前它会变成「黑小件」，看起来像漏了字。
    """
    for word in _COLORS:
        if word in name:
            # 双色：颜色后面紧跟另一个颜色词（黑白/粉白/灰蓝…）
            for other in _COLORS:
                if other != word and (word + other) in name:
                    return word + other
            return word
    return ""


def _style_of(name: str) -> str:
    for words, text in _GARMENT_STYLES:
        if any(word in name for word in words):
            return text
    return ""


def market_pattern(name: str) -> str:
    """市场衣服按「款式 + 颜色」生成固定花纹。同一个名字永远同一句。

    「汉服·唐制黑齐胸襦裙」→「黑色齐胸襦裙，裙身满绣缠枝花…」
    认不出款式 → 纯色兜底（绝不让模型自己编花纹）。
    """
    text = str(name or "").strip()
    if not text:
        return ""
    # 去掉「汉服·」「JK·」「制服·」这类前缀，只留款型与颜色
    body = text.split("·", 1)[-1].strip() if "·" in text else text
    color = _color_of(body)
    style = _style_of(body)
    if not style:
        return PLAIN_PATTERN
    if not color or color in style:
        return style
    # 颜色直接贴在款式前：粉色格纹裙 / 黑色水手服 / 黑白发饰
    return "%s色%s" % (color, style)


def set_pattern(look: str = "") -> str:
    """按「此刻穿着」找这套衣服的固定纹样；认不出套名就退回纯色。

    ``look`` 是衣柜里的整套描述，形如
    「JK·樱粉｜短袖白衬衫，JK·樱粉｜樱粉格裙，…」。取第一个「套名｜件名」的
    套名后半段（樱粉）去表里查；查不到再拿套名整体查一次。
    同一套永远返回同一句，这是「花纹不再变」的唯一依据。
    """
    text = str(look or "").strip()
    if not text:
        return ""
    head = text.split("，", 1)[0].split(",", 1)[0].strip()
    name = head.split("｜", 1)[0].strip() if "｜" in head else head
    if not name:
        return ""
    if name in SET_PATTERN:
        return SET_PATTERN[name]
    tail = name.split("·", 1)[1].strip() if "·" in name else ""
    if tail:
        if tail in SET_PATTERN:
            return SET_PATTERN[tail]
        for key, value in SET_PATTERN.items():
            if key and key in name:
                return value
    # 内置套名查不到 → 当成市场衣服，按「款式 + 颜色」推一条确定的花纹
    generated = market_pattern(name)
    if generated:
        return generated
    # 什么款式都认不出（西装、休闲服）：纯色，不编花纹
    return PLAIN_PATTERN


def set_form(look: str = "") -> str:
    """按套名取一句服装形制；认不出套名但看着是汉服，用 FORM_PLAIN。

    解析规则和 set_pattern 保持一致：先看「套名」整体，再看「·」后面的部分。
    """
    text = str(look or "").strip()
    if not text:
        return ""
    head = text.split("，", 1)[0].split(",", 1)[0].strip()
    name = head.split("｜", 1)[0].strip() if "｜" in head else head
    if not name:
        return ""
    if name in SET_FORM:
        return SET_FORM[name]
    tail = name.split("·", 1)[1].strip() if "·" in name else ""
    if tail and tail in SET_FORM:
        return SET_FORM[tail]
    for key, value in SET_FORM.items():
        if key and key in name:
            return value
    if "私密" in name:
        return PRIVATE_FORM
    if "寝衣" in name:
        return NIGHT_FORM
    # 2026-11-21：衣柜里 10 套 JK 外显改名「百褶」，判定上仍然是 JK（提示词里照写 JK 制服）
    if ("JK" in name.upper() or "制服" in name or "水手" in name
            or "格裙" in name or "百褶" in name):
        return JK_FORM
    if "汉服" in name:
        return FORM_PLAIN
    return ""


def form_clause(look: str = "") -> str:
    """给提示词用的形制句；不是汉服就不加。"""
    value = set_form(look)
    if not value:
        return ""
    return value if value.startswith("服装形制") else ("服装形制（必须一致）：" + value)


def pattern_clause(look: str = "") -> str:
    """给提示词用的纹样句；没有衣服就不加。"""
    value = set_pattern(look)
    return ("布料纹样（必须一致）：" + value) if value else ""


def split_prompts(text: str, limit: int = 4) -> list[str]:
    """一条指令里要好几张图时，按换行 / 分号 / 竖线切开。

    只切明确的分隔符，不猜「和」——「猫和狗」是一张图，不是两张。
    """
    raw = str(text or "")
    for sep in ("\n", "；", ";", "|", "｜"):
        raw = raw.replace(sep, "\u0000")
    parts = [item.strip() for item in raw.split("\u0000")]
    return [item for item in parts if item][: max(1, int(limit or 1))]

#: 提示词里明说的地点 → 场景。优先级高于日程 zone：
#: 否则会出现「她说在办公室自拍，照片背景却是街上」（日程刚好换格、或缓存还是上一格）。
#: 顺序重要：先具体词，再泛词（「公司楼下的街上」会先命中「街上」）。
PLACE_WORDS = (
    (("办公室", "工位", "会议室", "写字楼", "公司楼下"), "office"),
    (("车上", "车内", "后排", "坐车", "在车里", "车厢"), "car"),
    (("别墅", "独栋"), "villa"),
    (("前院", "院子", "草坪", "台阶"), "yard"),
    (("庄园", "山庄", "主楼", "车道", "大门", "门房"), "estate"),
    (("泳池", "池边", "躺椅"), "pool"),
    (("街上", "路边", "马路", "人行道", "街头", "路上走"), "street"),
    (("地铁", "站台", "换乘"), "commute"),
    (("咖啡馆", "咖啡厅", "咖啡店", "奶茶店"), "cafe"),
    (("餐厅", "饭馆", "火锅店", "食堂", "小吃店"), "restaurant"),
    (("商场", "购物中心", "超市"), "mall"),
    (("公园", "草坪", "长椅"), "park"),
    (("酒店", "宾馆", "客房"), "hotel"),
    (("卧室", "床上", "被窝"), "bedroom"),
    (("家里", "客厅", "沙发", "阳台", "厨房"), "home"),
    (("高铁站", "火车站", "机场", "候车"), "station"),
    (("景区", "山上", "湖边", "海边", "古镇"), "scenic"),
    (("公司", "上班", "加班"), "office"),
)


def place_words_scene(text: str = "") -> str:
    """从提示词里认出地点词，返回对应场景；认不出返回空。"""
    body = str(text or "")
    if not body:
        return ""
    for words, zone in PLACE_WORDS:
        for word in words:
            if word in body:
                return ZONE_SCENES.get(zone, "")
    return ""


#: life-sim「当日着装」状态里可能用的键（2026-12-06 Agent 10 统一读取接口）。
#: ``get_today_outfit`` 是 human_state.py 上的方法名（返回衣物＋发型＋伞＋因果的
#: dict）；其余键兼容早期形状。发型是可变项，单独一组键。
OUTFIT_KEYS = ("outfit", "today_outfit", "current_outfit", "look", "clothes")
HAIR_KEYS = ("hairstyle", "hair", "today_hairstyle")
STATE_PROBE_KEYS = OUTFIT_KEYS + HAIR_KEYS + ("get_today_outfit",)


def look_from_state(state_like):
    """读 life-sim 当日状态 → ``(outfit, hairstyle)``；缺哪块哪块空串。

    容忍的形状，别因为状态还没接好就拦着生图（fail-open）：

    * dict（snapshot 之类），键见 OUTFIT_KEYS / HAIR_KEYS；
    * 对象属性（``state.outfit`` / ``state.today_outfit`` …，值可为字符串或 dict）；
    * 对象方法（``state.get_today_outfit()`` / ``state.current_outfit()``）或
      ``state.snapshot()`` 返回的 dict——Agent 10 的统一接口就是
      ``get_today_outfit()`` 返回 dict（衣物＋发型＋伞＋因果）。
    """
    holders = []
    if isinstance(state_like, dict):
        holders.append(state_like)
    else:
        for key in STATE_PROBE_KEYS:
            value = getattr(state_like, key, None)
            if callable(value):
                try:
                    value = value()
                except Exception:
                    value = ""
            holders.append({key: value})
            # Agent 10 统一接口 get_today_outfit() 返回的是 dict（衣物＋发型…），
            # 内层字段要并进候选 holder，否则 {"get_today_outfit": {...}} 挖不到
            if isinstance(value, dict):
                holders.append(value)
        snap = getattr(state_like, "snapshot", None)
        if callable(snap):
            try:
                data = snap()
            except Exception:
                data = {}
            if isinstance(data, dict):
                holders.append(data)
    outfit = hair = ""
    for holder in holders:
        if not isinstance(holder, dict):
            continue
        for key in OUTFIT_KEYS:
            item = holder.get(key)
            if isinstance(item, str) and item.strip():
                outfit = outfit or item.strip()
            elif isinstance(item, dict):
                outfit = outfit or str(item.get("outfit") or item.get("name")
                                       or item.get("text") or "").strip()
                for hair_key in HAIR_KEYS:
                    value = item.get(hair_key)
                    if isinstance(value, str) and value.strip():
                        hair = hair or value.strip()
        for key in HAIR_KEYS:
            item = holder.get(key)
            if isinstance(item, str) and item.strip():
                hair = hair or item.strip()
        if outfit and hair:
            break
    return outfit, hair


def outfit_from_state(state_like) -> str:
    """读 life-sim 的「今日着装」；没就位返回空串（调用方 fail-open 默认着装）。"""
    return look_from_state(state_like)[0]
