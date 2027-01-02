"""Conservative Chinese/English search facets. These are retrieval hints, never assertions."""
import re
from decimal import Decimal

from .memory_rules import _CALENDAR, normalize, terms
from .scheduling import CLOCK, clock_value


# General domain terms, not answer text. A single cue such as "review" cannot by itself
# prove a payment, identify a person, or establish any authorization.
_GROUPS = {
    "client": "客户|顾客|甲方|委托方|委托人|customer|client",
    "supplier": "供应商|卖方|供货商|乙方|vendor|supplier",
    "review": "过目|把关|审核|批准|审阅|签批|批复|会签|审批|把把关|审查|签字|review|approv",
    "send": "发送|发给|送交|对外发|寄出|发出|提交|上交|send|submit",
    "contact": "联系|联络|沟通|邮件|电子信箱|电话|短信|微信|邮箱|email|contact|communicat",
    "lead": "负责人|谁负责|负责的|牵头|经办人|谁在负责|谁在管|接口人|对接人|主理人|项目经理|owner|person in charge",
    "agreement": "合同|协议|契约|合约|签约|contract|agreement",
    "seal": "盖章|公章|用印|印章|签章",
    "procure": "采购|购买|进货|购入|买东西|购置|purchase|procure",
    "book": r"书籍|本书|图书|小说|绘本|买书|读书|借书|新书|读完|阅读|(?:买|购|借|读)[了过完入]?[《〈]|\bbooks?\b",
    "invoice": "开票|发票|票据|开具增值税|invoice",
    "billing": "抬头|企业名|开票名称|公司全称|公司名称|billing name",
    "reimburse": "报销|差旅费|差旅开支|出差费用|出差开支|旅行开销|reimburs|expense report",
    "travel": "出差|公务出行|差旅|公干|商务旅行|business trip",
    "stay": "酒店|旅店|宾馆|客栈|住宿|入住|旅馆|民宿|hotel|lodging",
    "travel-doc": "护照|出国证件|旅行证件|passport",
    "validity": "有效期|过期|失效|到期|续期|expire|renew",
    "launch": "发布会|首发|新品|亮相|上市活动|发布活动|产品发布|开幕式|launch|premiere",
    "venue": "场地|会场|地点|地址|举办地|场馆|选址|location|venue",
    "weekly": "周报|周总结|周小结|周工作|工作小结|周度汇总|weekly report",
    "interview": "面试|招聘|应聘|候选人|求职|interview|recruit",
    "onboarding": "报到|入职|新员工|新人|新同事|入职培训|onboard|new hire",
    "hr": r"人事|人力资源|\bhr\b|human resources",
    "documents": "材料|文档|资料|附件|文件|document",
    "source": "代码|源码|源程序|仓库|版本库|代码库|gitlab|github|source code|repository",
    "incident": "故障|宕机|告警|事故|异常|中断|崩溃|断线|outage|incident",
    "rollback": "回滚|恢复旧|恢复了旧|恢复上一|降级|回退|rollback|revert",
    "production": "线上|生产环境|正式环境|production",
    "access": "访客|来访|嘉宾|来宾|宾客|客人|visitor|guest",
    "parking": "停车|泊车|车位|parking",
    "rent": "房租|租金|租房|房东|出租房|公寓租|landlord|rent",
    "entry": "钥匙|门禁|门卡|门锁|门钥|keycard",
    "cat": "(?<!熊)猫(?!头鹰)|喵星人|kitten|feline",
    "dog": "小狗|狗狗|宠物狗|犬粮|爱犬|狗粮|汪星人|puppy|canine",
    "clean": "清洁|洗澡|洗护|清洗|保洁|洗涤|cleaning|grooming",
    "cycle": "自行车|单车|脚踏车|骑行|bicycle|bike",
    "cafe": "咖啡|拿铁|美式|卡布奇诺|摩卡|意式浓缩|latte|espresso|coffee",
    "sweet": "甜度|无糖|不加糖|少糖|半糖|全糖|低糖|甜食|sugar",
    "racket": "羽毛球|网球|乒乓球|壁球|挥拍|球拍|badminton|tennis",
    "camp": "露营|野营|帐篷|营地|扎营|camping",
    "container": "箱子|盒子|纸箱|储物箱|整理箱|收纳盒|收纳箱",
    "photo": "照片|相片|相册|图片|摄影|拍照|photo|picture",
    "storage": "备份|存放|储存|保存|存储|归档|网盘|硬盘|档案|backup|storage",
    "transport": "出行|打车|高铁|火车|地铁|公交|自驾|列车|出租车|交通|train|railway",
    "air": "航班|飞机|机票|航空公司|登机|机场|flight|airline",
    "meal": "聚餐|吃饭|吃晚餐|吃午饭|餐厅|饭店|订餐|订位|餐馆|聚会|dinner|lunch|restaurant",
    "family": "家庭|家人|家里人|全家|亲人|父母|爸妈|family",
    "cooling": "空调|冷气机|制冷机|冷气|air conditioner",
    "fridge": "冰箱|冰柜|冷藏柜|fridge|refrigerator",
    "deposit": "押金|保证金|订金|定金|deposit",
    "insurance": "保险|车险|险种|保单|投保|续保|insurance",
}
_GROUPS = {key: re.compile(value) for key, value in _GROUPS.items()}
_PLACES = ("北京 上海 广州 深圳 杭州 南京 成都 武汉 重庆 苏州 天津 青岛 西安 长沙 厦门 福州 "
           "郑州 珠海 合肥 济南 昆明 大连 哈尔滨 长春 宁波 南宁 南昌 贵阳 无锡 香港 澳门 "
           "台北 纽约 伦敦 东京 新加坡 悉尼 巴黎 柏林 罗马 洛杉矶 旧金山").split()
_ALIASES = {"首都": "北京", "京城": "北京", "沪上": "上海", "魔都": "上海", "羊城": "广州",
            "鹏城": "深圳", "杭城": "杭州", "金陵": "南京", "蓉城": "成都", "江城": "武汉", "山城": "重庆"}
_GENERIC_PROJECTS = set(("这个 那个 已有 既有 我的 我们 之前 上个 一份 你们 全部 每个 哪个 所有 各个 其他 "
                         "当前 现在 咱们 同一个 新的 旧的 负责 第一个 第二个 上一个 下一个").split())
_PREFIX = re.compile(
    r"^(?:小团|请问|麻烦你|帮我|请|查一下|查查|查询|看看|看下|关于|回忆一下|我想知道|告诉我|更正|纠正|"
    r"(?:比较|对比)(?:一下|下)?|"
    r"还记得|记得|记住|负责|我们|咱们|你们|我|你|在|给|选|"
    r"上个?月|(?:去年|前年|今年)?[一二三四五六七八九十]+月份?(?:(?:和|与|至|到)[一二三四五六七八九十]+月份?)?|"
    r"现在|目前|当时|之前|上次|最近|当初|"
    r"昨天|前天|昨晚|今天|早上|上周|刚才|刚刚|刚|以前|前面|刚提的|"
    r"(?:说|提|聊|讨论|确认|定下|提到|交代|谈)(?:过|到|起|了)?的|的)")
_NAME = r"(?:[a-z0-9_-]{2,36}|[\u3400-\u9fff]{2,4}?)"
_PERSON = re.compile(r"(?:小|老|阿)[\u4e00-\u9fff](?=的|已|在|会|习惯|喜欢|平时|通常|偏好|负责|确认|收到|把|审核|发|什么|给|[，。、。！？,\s?]|$)")
_LEADER = re.compile(r"(?P<role>负责人|牵头人|项目经理|对接人|接口人|联系人|经办人)"
                     r"(?:从.{1,12}?(?:开始|起))?(?:目前|现在|已经|已)?(?:换成|变更为|改成|改为|是|为|由|换为|[:：])"
                     r"\s*(?P<person>" + _NAME + r")(?=担任|接手|负责|[。！,、\s]|$)")
_ASSIGNED = re.compile(r"项目(?:从.{1,12}?(?:开始|起))?(?:目前|现在|已经|已)?(?:改为|改)?由(?P<person>" + _NAME +
                       r")(?P<role>负责|牵头|对接)(?=[。！,\s]|$)")
_EXPLICIT_TIME = re.compile(r"(?:" + _CALENDAR.pattern + r")(?:开始|起)")
_PRICE = re.compile(
    r"金额|多少钱|多少元|价钱|价格|费用是多少|花(?:费了?|了)?多少(?!\s*(?:时间|天|小时|分钟|秒|年|周|个月|精力))|"
    r"年费|收费|how much(?! time)|amount")
_AMOUNT = re.compile(r"[¥￥$€£]\s*\d|\d+(?:[.,]\d+)?\s*(?:万|元|块|人民币|美元|港币|欧元|美金|rmb|usd|cny)|"
                     r"[一二三四五六七八九十百千万两]+(?:元|块|美元|欧元)|"
                     r"(?:花了?|花费|支付|转账|实付|售价|单价|合计)(?:我|约|大约|总共|共|了|为|是|\s){0,3}"
                     r"\d+(?![\d年月日天时分次个本只件张台])")
_COUNT = re.compile(r"(?:几|多少)(?:只|部|辆|套|份|台|张|箱|本|件|人)")
_NUMBER = re.compile(r"[\d一二三四五六七八九十百千两]+\s*(?:只|部|辆|套|份|台|张|箱|次|本|件|人)")
_AGGREGATE = re.compile(r"一共|合计|总共|总计|总数|总量|总额|加起来|累计|合起来|算上|共计|共花|总.{1,4}数|"
                        r"过(?:几|多少)|(?:几|多少)(?:个|种|家|场|回|次|门|顿|趟|位|项|段|座|部|届)|"
                        r"最多|最少|比.{1,30}(?:多|少|高|低|大|小)|[和与及].{1,16}(?:几|多少|分别)")
_OCCURRED = re.compile(r"(?:买|购入|购买|读|看|借|收到|送|领|租|交|完成|参加|办|拍|卖|售出|用|换|开|做|"
                       r"制作|整理|看望|到访|入手|领养|收养|预订|收藏|组装|获得|试|养|去|参与|出席|参会)"
                       r"(?:过|到|完|好|了)|购入|售出|收到了?|已(?:经)?完成|刚(?:刚)?完成")
_POSSESSION = re.compile(r"我(?:家|现在|目前|手头|手上|自己|名下)?(?:还|已经|共)?(?:有|持有|拥有|养着|收藏了)")
_PLANNED = re.compile(r"想要?|考虑|打算|计划|准备|拟|将要|下周|可能|假设|没(?:有)?|还没|从未|不曾|未曾")
_ACQUIRED = re.compile("购买|购入|买[到过了下的]|下单|入手|订购")
_PURCHASE_LIST = re.compile(
    r"(?:购买|买|购入|购置|入手|订购)(?:过|了)?的?\s*"
    r"(?P<items>[\w·-]{2,14}?(?:\s*(?:、|和|与|以及)\s*[\w·-]{2,14}?){1,3}?)"
    r"(?=\s*(?:分别|各自|各花|一共|合计|总共|加起来|总计|累计|合起来|共计|共花|花(?:费了?|了)?多少|多少钱))")
_NEGATED = re.compile(r"没(?:有)?|还没|从未|不曾|未曾|取消|退款|退掉|退货|原本|原来想")


def project(text):
    # Strip temporal and request prefixes before binding an explicit project label.
    if "项目" not in text:
        return ""
    text = re.sub(r"^(?:" + _CALENDAR.pattern + r")(?:(?:和|与|至|到)(?:" + _CALENDAR.pattern + r"))?", "", text)
    text = re.sub(r"^(?:请|帮我)?(?:取消|撤销|把|将)(?:了|一下)?", "", text)
    match = re.search(r"([a-z0-9_-]+|[\u3400-\u9fff]{1,24}?)\s*项目(?!经理)", text)
    if not match:
        return ""
    raw = match[1]
    if raw in _GENERIC_PROJECTS:
        return ""
    if raw.isascii():
        return raw
    name = raw
    # Retain the project qualifier in statements such as “小张在云山项目用邮件”.
    name = re.sub(r"^(?:小|老|阿)[\u3400-\u9fff]在(?=..)", "", name)
    if match.start() and text[match.start() - 1].isdigit():
        name = re.sub("^月份?", "", name)
    while (prefix := _PREFIX.match(name)) and len(name) - prefix.end() >= 2:
        name = name[prefix.end():]
    return name if 2 <= len(name) <= 8 and name not in _GENERIC_PROJECTS else ""


# A predicate immediately before the label belongs to the report, not the name.
# Only normalize retrieval evidence here. Edits to reminders have their own binding rules.
_EVENT_SUBJECT = re.compile(
    r"(?:有哪些|参加|参与|出席|去过|去了|参会|提起|提到|谈到|讨论|聊过|聊了|说过|说了|提过|开过|开了)"
    r"(?:了|过)?(?:(?:几|多少|哪几|[一二三四五六七八九十两]+)(?:次|场|回|个)|哪些)?"
    r"(?:的|关于)?(?P<subject>[\u3400-\u9fff]{2,8})\s*项目(?!经理)")
_ROLE = re.compile(
    r"(?P<对接人>对接人|接口人|联系人|谁(?:来|在)?对接)|"
    r"(?P<经办人>经办人|谁(?:来|在)?经办)|"
    r"(?P<负责人>负责人|牵头人?|项目经理|主理人|谁(?:来|在)?负责|谁在管)")


def mentioned_project(text):
    """Extract an explicit event subject without granting permission to change that project."""
    if "项目" not in text:
        return ""
    if match := _EVENT_SUBJECT.search(text):
        label = match["subject"]
        if label not in _GENERIC_PROJECTS and "项目" not in text[:match.start()]:
            return label
    return project(re.sub(r"^(?:小团[,!、 ]*)?(?:请)?帮忙(?:查一下|看看|查查)?", "", text, count=1))


def requested_roles(text):
    """Keep each named responsibility once, in question order."""
    return tuple(dict.fromkeys(m.lastgroup for m in _ROLE.finditer(text)))


def role_pairs(text, roles):
    """Bind named lists to their own roles. A shared role may follow a list of projects."""
    if not roles or len(re.findall(r"项目(?!经理)", text)) < 2:
        return ()
    # A greeting or date before the first project is not itself a list item.
    boundary = text.index("项目") + 2
    parts = re.split(r"(?:以及|[、,;和与及])\s*(?=[\w-]{2,12}\s*项目(?!经理))", text[boundary:])
    parts[0] = text[:boundary] + parts[0]
    if not 2 <= len(parts) <= 4:
        return None
    result, pending = [], []
    for part in parts:
        name = mentioned_project(part)
        if not name or len(re.findall(r"项目(?!经理)", part)) != 1:
            return None
        pending.append(name)
        if bound := requested_roles(part):
            result.extend((label, role) for label in pending for role in bound)
            pending.clear()
    return None if pending else tuple(dict.fromkeys(result))


_MEETING_KIND = re.compile(r"(?:评审|评议|审查|复盘|讨论|沟通|协调|启动|总结|例|周|晨|站|汇报|分享|答辩|研讨|交流)会|会议|开会|参会")
_ACTIVITY = re.compile(_MEETING_KIND.pattern + r"|讲座|研讨班|培训班?|课程|工作坊|论坛|沙龙|峰会|展览|展会")
_GENERAL_MEETING = ("会议", "开会", "参会")
_ATTEND = re.compile(r"参加|出席|参与|到场|去过|去了|参会|开了|开过")
_OWN_ATTENDANCE = re.compile(
    r"(?:^|[、\s]|会议?|时)(?:其实|最近|之前)?我(?:们|本人|自己)?"
    r"(?:(?:和|与|跟)[\w·]{1,8}?(?:一起|一同))?"
    r"(?:最近|此前|上午|下午|中午|晚上|刚刚?|亲自|还|又|也|曾经?|如期|线上|线下|在线|已(?:经)?){0,3}"
    r"(?:[在于][\w·]{0,10}?)?(?:(?:参加|出席|参与|去|开)(?:了|过|完)|已(?:经)?(?:参加|出席|参与|参会)|参会了|"
    r"(?:参加|出席|参与)的(?=.{1,40}(?:学过|学了|学到|听到|听了|完成了|结识了)))")
_UNCONFIRMED = re.compile(
    r"取消|作废|撤销|改期|推迟|没|不曾|未曾|未(?:能|去|参加|出席|参与|到场)|缺席|并非|不是我|"
    r"可能|好像|假设|如果|原计划|本来|准备(?:去|参加|参与|出席)|打算|计划(?:去|参加|参与|出席)|"
    r"转述|听说|例如|举例|[「」“”\"]")


def names_meeting(text):
    return bool(_MEETING_KIND.search(text))


def single_meeting(text):
    """Multiple events or multiple asserted occurrences cannot prove one attendance."""
    kinds = _ACTIVITY.findall(text)
    return (len(kinds) == 1 and _MEETING_KIND.fullmatch(kinds[0]) is not None
            and not re.search(r"(?:[2-9二两三四五六七八九十多几]|\d{2,})(?:场|次|回|个)(?:不同的?)?.{0,12}会", text))


def attendance_request(query, by_record):
    """Recognize history questions, independently of agenda lookups and reminder commands."""
    # A meeting may merely anchor a different question, e.g. how long a
    # project had already been running when the meeting took place.
    if (not multiple(query) or not re.search(r"(?:几|多少)(?:次|场|回|天)|哪些|哪几|一共多少|总共多少", query)
            or re.search(r"(?:会|会议)(?:的?时候|时|前|后)[,，\s]*(?:我|已经|项目)", query)):
        return None
    kinds = tuple(dict.fromkeys(_ACTIVITY.findall(_CALENDAR.sub(" ", query))))
    if not kinds or not any(_MEETING_KIND.fullmatch(k) for k in kinds):
        return None
    if not by_record and (not _ATTEND.search(query) or _PLANNED.search(query) or _NEGATED.search(query)):
        return None
    if re.search(r"我(?:的)?(?:同事|朋友|领导|同学)|[他她]参加|[他她]出席|谁参加|谁出席", query):
        return None
    return kinds


def event_dates(text):
    """Normalize written dates only in event evidence. Keep the original quote unchanged."""
    text = re.sub(r"(?<=\d)\s+(?=[年月日号])|(?<=[年月])\s+(?=\d)", "", text)
    return re.sub(r"(?<!\d)(\d{1,2}月)(\d{1,2}[日号])\s*([和与及、])\s*(\d{1,2}[日号])",
                  r"\1\2\3\1\4", text)


def meeting_evidence(text, kinds, by_record, asked):
    """Bind an attendance report to its own clause, project, actor and type of event."""
    if not by_record and _UNCONFIRMED.search(text):
        return False
    subjects = {s[8:] for s in asked if s.startswith("project:")}
    # Remove clocks before splitting on punctuation: "我今天 09:00 参加了"
    # must stay a single clause. Do not remove people or negation with the time.
    report = CLOCK.sub("", _CALENDAR.sub("", text))
    report = re.sub(r"^(?:上午|下午|中午|晚上|早上|凌晨)(?=我)", "", report)
    for part in re.split(r"[,。!;?：:\n]", report):
        if not any(_MEETING_KIND.search(part) if kind in _GENERAL_MEETING else kind in part for kind in kinds):
            continue
        if subjects and mentioned_project(part) not in subjects:
            continue
        if "topic:client" in asked and not _GROUPS["client"].search(part):
            continue
        if not by_record and re.search(r"(?:同事|朋友|老板|领导|主管|[他她])(?:说|曾经|也|都|亲自)?(?:参加|出席|参与|去过|开了)", part):
            continue
        if by_record or _OWN_ATTENDANCE.search(part.replace(" ", "")):
            return True
    return False


def dated_meeting_key(text):
    """Normalize only a dated event's clock and report wording, never its source."""
    value = _CALENDAR.sub("", text).replace(" ", "").rstrip("。.! ")
    matches = list(CLOCK.finditer(value))
    if len(matches) == 1:
        try:
            local = clock_value(matches[0])
        except ValueError:
            return value
        # "我今天下午四点" and "今天16:00我" identify the same start.
        value = CLOCK.sub("", value)
        return _ATTEND.sub("参加", value), local
    return value


def count_meetings(query, kinds):
    """Never turn a mixed activity search, duration or list request into an attendance count."""
    return (len(kinds) == 1 and bool(_MEETING_KIND.fullmatch(kinds[0]))
            and bool(re.search(r"(?:几|多少)(?:次|场|回)|(?:一共|总共)多少", query))
            and not re.search("几天|多少天|多长|多久|多少小时|几小时", query))


def ownership(text):
    label = project(text)
    leader = _LEADER.search(text) or _ASSIGNED.search(text)
    if (not label or not leader or len(re.findall(r"项目(?!经理)", text)) != 1
            or re.search(r"可能|也许|暂定|待定|建议|假设|是否|不再|原先|从前|也能|不确定|听说|预计", text)
            or re.search(r"未知|未定|谁|待定|待确认|不清楚|暂缺|缺席|空缺", leader["person"])):
        return None
    role = leader["role"]
    if role in ("牵头人", "项目经理", "负责", "牵头"):
        role = "负责人"
    if role in ("接口人", "联系人", "对接"):
        role = "对接人"
    return f"lead:{label}:{role}", leader["person"]


def effective_from(text):
    match = _EXPLICIT_TIME.search(text)
    return match[0] if match else ""


_COMPUTER = re.compile(
    r"(?:(?:请记住|记住|更正|纠正|目前|现在|我的|个人|当前)[, ]*){0,4}"
    r"(?:换机|换电脑|新?(?:电脑|笔记本(?:电脑)?))的?"
    r"(?P<field>预算(?:上限|限额)?|报价)(?:目前|现在|已|已经)?"
    r"(?:是|为|:|更新为|调整为|改为|改成|降至|调到)?\s*(?:人民币|¥)?\s*"
    r"(?P<value>(?:[1-9]\d{0,2}(?:,\d{3}){1,2}|[1-9]\d{0,8})(?:\.\d{1,2})?)"
    r"\s*(?:元|人民币)[。.! ]*")


def computer_price(text):
    """A single personal replacement figure, in yuan. Never parse a numeric suffix."""
    match = _COMPUTER.fullmatch(normalize(text))
    if not match:
        return None
    kind = "quote" if match["field"] == "报价" else "budget"
    return kind, Decimal(match["value"].replace(",", ""))


_LIMIT = re.compile(
    r"预算(?:上限|限额)(?:目前|现在|已|已经)?(?:确认为|调整为|更新为|改成|改为|提高到|降至|调到|是|为|:)?"
    r"\s*(?:人民币|[￥¥$€£])?\s*(?:\d+(?:,\d{3})*(?:\.\d+)?|[零一二三四五六七八九十百千两]+)"
    r"(?:万|千|百万)?(?:元|块|美元|人民币|欧元|港币|美金|usd|cny)?[。.! ]*")


def budget_limit(text):
    """Bind only a complete, definite cap. Quotes, forecasts and expenses are not updates."""
    figure = computer_price(text)
    if figure and figure[0] == "budget":
        return "computer-budget"
    body = re.sub(r"^(?:(?:更正|纠正|请记住|记住|目前|现在|当前|我的|个人|我目前的|我现在的)[, ]*){0,4}", "", text)
    if _LIMIT.fullmatch(body):
        return "budget-limit"
    label = project(body)
    if not label or not body.startswith(label):
        return ""
    rest = re.sub(r"^\s*项目的?", "", body[len(label):], count=1)
    return "budget-limit:" + label if _LIMIT.fullmatch(rest) else ""


def facets(text):
    text = normalize(text)
    tags = {f"topic:{k}" for k, rule in _GROUPS.items() if rule.search(text)}
    tags.update("city:" + city for city in _PLACES if city in text)
    tags.update("city:" + city for alias, city in _ALIASES.items() if alias in text)
    description = re.sub(r"^(?:你好[, ]*)?小团(?:啊|呀)?[,!、\s]+", "", text)
    tags.update("person:" + p[0] for p in _PERSON.finditer(description) if p[0] not in ("小时", "小结", "老师"))
    label = mentioned_project(text)
    if label:
        tags.add("project:" + label)
        if requested_roles(text):
            tags.add("topic:lead")
        if "联系人" in text and not _GROUPS["contact"].search(text.replace("联系人", "")):
            tags.discard("topic:contact")
    owner = ownership(text)
    if owner:
        tags.add("person:" + owner[1])
        tags.add("topic:lead")
    return tags


def multiple(query):
    return bool(_AGGREGATE.search(query) or re.search(r"哪些|哪几|分别|各自|各是|各有|各花|所有|"
                          r"过几|几种|多久|几天|多少天|最近几|比较|对比|先后|变化|之间|之前和|"
                          r"\b(?:how many|list all|compare|between|which ones|each|both)\b", query))


def alternatives(query, asked):
    """Only explicit lists may use evidence about one named subject at a time."""
    if not multiple(query) or re.search(r"之间|往返|单程|起降|出发|转机|中转|从.{1,16}到", query):
        return ()
    groups = []
    purchase = _PURCHASE_LIST.search(query) if _PRICE.search(query) else None
    if purchase:
        parts = re.split(r"\s*(?:、|和|与|以及)\s*", purchase["items"])
        if (2 <= len(parts) <= 4 and all(2 <= len(p) <= 14 for p in parts)
                and len(set(parts)) == len(parts)):
            groups.append({"object:" + name for name in parts})
    if query.count("项目") >= 2:
        parts = re.split(r"(?<=项目)\s*(?:、|和|与|以及|及)\s*", query)
        labels = {project(p) for p in parts}
        if 2 <= len(parts) <= 4 and "" not in labels and len(labels) == len(parts):
            groups.append({"project:" + name for name in labels})
    for key in ("city:", "person:"):
        labels = {t for t in asked if t.startswith(key)}
        if 2 <= len(labels) <= 4:
            names = "|".join(re.escape(t.split(":", 1)[1]) for t in labels)
            if re.search(rf"(?:{names})\s*(?:、|和|与|以及|及)\s*(?:{names})", query):
                groups.append(labels)
    return tuple(groups)


def matched_facets(text, groups):
    """Object labels are local to the explicit list in this question."""
    found = facets(text)
    for group in groups:
        for tag in group:
            if tag.startswith("object:") and purchase_match(tag[7:], text):
                found.add(tag)
    return found


def required_facets(asked, found, groups):
    required = asked.copy()
    for group in groups:
        if not found.intersection(group):
            return None
        missing = group - found
        required.difference_update(missing)
        for tag in missing:
            if tag.startswith("object:"):
                # Only the object-specific topic can be missing. Shared city,
                # project, person and other constraints continue to apply.
                required.difference_update(t for t in facets(tag[7:]) if t.startswith("topic:"))
    return required


def _count_supported(query, text, asked, found):
    if "topic:book" in asked and "topic:book" not in found:
        return False
    if _PLANNED.search(query):
        return bool(_NUMBER.search(text))
    if _NEGATED.search(text):
        return False
    # Only count a completed acquisition, never a loan or an intended order.
    purchase = _ACQUIRED.search(query)
    clauses = re.split(r"[,，。!；;\n]", text) if _PLANNED.search(text) else [text]
    for clause in clauses:
        if _PLANNED.search(clause) or (purchase and not _ACQUIRED.search(clause)):
            continue
        if len(clauses) > 1 and not (terms(clause) & terms(query) or facets(clause) & asked):
            continue
        if _NUMBER.search(clause):
            return True
        # An event can be one piece of evidence even if the user didn't give
        # the lifetime total. The reader still has to resolve duplicate events.
        if _AGGREGATE.search(query) and (_OCCURRED.search(clause) or _POSSESSION.search(clause)):
            return True
    return False


def companion_event(query, text):
    """Only a completed first-person event may supplement a grounded aggregate."""
    if not _AGGREGATE.search(query) or _NEGATED.search(text):
        return False
    if _PRICE.search(query) and not _AMOUNT.search(text):
        return False
    if _ACQUIRED.search(query) and not _ACQUIRED.search(text):
        return False
    return any("我" in part and not _PLANNED.search(part) and _OCCURRED.search(part)
               for part in re.split(r"[。!；;\n]", text))


_PURCHASE = re.compile(
    r"(?:(?:昨|今|前)天|上周[一二三四五六日天]?)?我(?:最近|刚刚?|已经|昨天|今天|上周[一二三四五六日天]?)?"
    r"(?:在[\w·]{2,10}?)?(?:买了|买下了?|购入了?|入手了?|购买了)"
    r"(?:一[台件套张个把双本块只部辆])?(?P<name>[\w·-]{2,18})[。.!]*")
_FOLLOWUP_PRICE = re.compile(
    r"(?:这笔(?:订单)?|这次|它|一共|总共|我)?(?:实付了?|花了我?|付了|价格是|成交价(?:是|为)?|到手价(?:是|为)?)"
    r"\s*[¥$€£]?(?:\d+(?:,\d{3})*(?:\.\d{1,2})?|[零一二三四五六七八九十百千万两]+)"
    r"\s*(?:元|块|人民币|美元|欧元|港币|美金)[。.!]*")


def priced_subject(query, text):
    """Resolve a single explicit object before looking up a price in another message."""
    if not _PRICE.search(query) or _AMOUNT.search(text) or len(text) > 64:
        return ""
    match = _PURCHASE.fullmatch(text)
    if not match or re.search(r"和|与|及|还|也买|又买|买了|给|送|退|另外|以及|还有", match["name"]):
        return ""
    return match["name"] if match["name"] in query else ""


def price_continuation(subject, text):
    if subject and text.startswith(subject):
        text = text[len(subject):].removeprefix("的")
    return bool(_FOLLOWUP_PRICE.fullmatch(text))


def purchase_name(query):
    """A named purchase must not match the words 'I spent' alone."""
    if not _PRICE.search(query):
        return ""
    match = re.search(
        r"(?:购买|买|入手|购入)(?:过|了)?的?(?:[那这一][件台个套把部双本辆只])?"
        r"(?P<name>[\w·-]{2,18}?)(?=我?(?:一共|总共|总计|合计|累计|共计|共|当时)?(?:花|多少钱|价格|价钱))", query)
    if not match or re.search(r"哪些|什么|几件|多少|东西|物品|[和与]|分别|那次|上次", match["name"]):
        return ""
    return match["name"]


_BUYER = re.compile(
    r"^(?:(?:" + _CALENDAR.pattern + r"|最近|上次|前几天|去年|当时|后来)[, ]*)?我(?:们|自己)?"
    r"(?:(?:" + _CALENDAR.pattern + r"|最近|上次|刚刚?|已经|又|还|也|当时|后来|之前|今年|去年|前几天|"
    r"给自己|为自己|在[\w·]{1,12}?|(?:花了?|付了|用)[\d.一二三四五六七八九十百千万两]+(?:元|块|美元)?)){0,3}?"
    r"(?:购买|买|入手|购入|买下|购置|订购)(?:过|了|到)?的?")
_END_OF_ITEM = re.compile(
    r"$|[\s,。;!、()]|(?:一共|合计|总共|共计|总计|花(?:费|了)|实付|付了|用了|的?(?:价格|价钱|售价|到手价))|"
    r"[¥￥$€£]?\d+(?:[.,]\d+)?(?:元|块|美元)")


def purchase_match(name, text):
    """Require a completed purchase by the user and end the item before its price."""
    if _NEGATED.search(text):
        return False
    aliases = next((group for group in (("自行车", "单车", "脚踏车"), ("电脑", "计算机"),
                                        ("空调", "冷气机"), ("冰箱", "电冰箱")) if name in group), (name,))
    for part in re.split(r"[。!；;\n]", text):
        # Only the purchase clause and its immediate, unambiguous price may
        # supply the amount. A repair bill or a second item is not its price.
        head, *tail = re.split(r"、|,(?!\d{3}(?:[,.]\d|元|块|美元))", part.strip(), maxsplit=2)
        match = _BUYER.match(head)
        if not match or _PLANNED.search(head) or re.search(r"预算|预计|估计|预估", head):
            continue
        if _AMOUNT.search(text):
            if _AMOUNT.search(head):
                if any(_AMOUNT.search(t) for t in tail):
                    continue
            elif (not tail or not price_continuation(name, tail[0].strip())
                  or any(_AMOUNT.search(t) for t in tail[1:])):
                continue
        obj = head[match.end():]
        names = list(aliases)
        if len(name) >= 5 and name[:2] in obj and len(terms(name) & terms(obj)) >= 2:
            names.append(name[-2:])
        if any((pos := obj.find(noun)) >= 0 and _END_OF_ITEM.match(obj, pos + len(noun)) for noun in names):
            return True
    return False


def supported(query, text, asked, found):
    """Exclude mismatched entities and ungrounded requests before scoring relevance."""
    if any(tag not in found for tag in asked if tag.startswith(("city:", "project:", "person:"))):
        return False
    if _PRICE.search(query) and not _AMOUNT.search(text):
        return False
    if any(tag.startswith("object:") for tag in asked):
        if _NEGATED.search(text) or not any(
                _AMOUNT.search(s) and any(purchase_match(t[7:], s) for t in asked if t.startswith("object:"))
                for s in re.split(r"[。!；;\n]", text)):
            return False
    if re.search(r"(?:几|多少)(?:次|回)", query):
        # Individual events can support a count. A bare location cannot.
        topics = {t for t in asked if t.startswith("topic:")}
        if topics and not topics.intersection(found):
            return False
    if _COUNT.search(query) and not _count_supported(query, text, asked, found):
        return False
    if re.search(r"(?:哪一?[部本首]|具体叫|全名|片名|书名|节目名)", query) and not re.search(
            r"《.+》|叫(?:做|作)?[\w·]+|名(?:为|字是|称是)", text):
        return False
    if re.search(r"(?<!几)(?<!多少)号(?:码)?(?:是|多少|是什么|叫|[？?]|$)|编号|单号|序列号|航班号|车次", query):
        if not re.search(r"[a-z]*\d{2,}|[一二三四五六七八九〇零]{3,}", text):
            return False
    # For a specific object or agreement do not substitute a related but different one.
    if (asked - found) & _STRICT:
        return False
    if ("topic:client" in asked and "topic:client" not in found
            and "topic:supplier" not in asked):
        return False
    return True


def planning_topics(query):
    """A date can name the proposed activity, not the age of a preference."""
    if (not re.search(r"推荐|建议|适合我|比较合适|哪里好|去哪儿?好", query)
            or not re.search(r"我|去哪|哪里|哪儿", query)
            or re.search(r"上次|之前|以前|当时|曾经|提过|说过|推荐过|推荐了|建议过|建议了|"
                         r"同事|朋友|家人|孩子|别人|给他|给她|替他|替她|提醒|通知|取消|改期", query)):
        return set()
    subject = _CALENDAR.sub(" ", query)
    subject = re.sub(r"我(?:的|想|打算|计划|准备|喜欢|偏好|不喜欢)?|平时|一般|周末|推荐|建议|比较合适|"
                     r"适合|可以|有没有|根据|喜好|有什|什么|能否|哪里|哪儿|去哪|一下", " ", subject)
    return {word for word in terms(subject) if len(word) >= 2 and not word.startswith("@")}


def relevant_preference(text, topics):
    """Require a direct first-person preference and a shared subject beyond the date."""
    own = re.match(r"^(?:(?:平时|通常|一般)我|我(?:平时|通常|一直|一般|比较|个人)?)(?:更喜欢|喜欢|不喜欢|偏好)", text)
    return bool(own and topics.intersection(terms(_CALENDAR.sub(" ", text[own.end():]))))


def background_allowed(query):
    """Do not pull loosely related private events into ordinary instructions."""
    return bool(re.search(r"以前|上次|之前|过去|我(?:的|家|平时|喜欢|曾|经常|通常|一般|们)|哪|谁|何时|"
                          r"何地|多少|几点|怎么|记得|记住|回忆|历史|还记|怎么|[?？]|what|who|when|where", query))


_PERSONAL_CUE = re.compile(r"(?<!给)(?<!帮)(?<!替)(?<!诉)我(?!想问|想知道|需要你|希望你)")
_PLACE_QUERY = re.compile(r"在(?:什么地方|哪)|地点|位置|地方|去(?:了)?哪|哪里|哪儿|何处")
_PLACE_HINT = re.compile(r"(?:在|去|从|到|位于|地点|放|存|搁|住).{1,25}|[路街区站店院场馆湖河山镇村室楼园边里旁层柜]")
_GENERIC = set("你我他她它的了是又和与或到过有不去在哪上下来日天年周一二三四五六七八九十个会们有多少次"
               "些几后前近最这那平时常通经般习惯从喜欢也还之刚里以什么儿没得吗呢对请问间地方每自己记知道点位置")


def personal_question(query):
    return bool(_PERSONAL_CUE.search(query) and re.search(r"哪|谁|何|几|多少|什么|[?？]", query))


def personal_match(query, text):
    if not re.search(r"(?:^|[，,。 ！!]|昨天|今天|上周|以前|最近|当时)我", text):
        return False
    if _PLACE_QUERY.search(query) and not _PLACE_HINT.search(text):
        return False
    return any("\u3400" <= c <= "\u9fff" and c not in _GENERIC and c in text for c in query)


_STRICT = {"topic:" + tag for tag in (
    "stay travel-doc agreement invoice insurance deposit dog cat fridge cooling parking cycle entry "
    "reimburse weekly onboarding interview launch air rent racket camp photo"
).split()}
