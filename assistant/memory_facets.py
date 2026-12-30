"""Conservative Chinese/English search facets. These are retrieval hints, never assertions."""
import re

from .memory_rules import normalize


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
    r"^(?:小团|请问|麻烦你|帮我|请|查一下|查查|查询|看看|看下|关于|回忆一下|我想知道|告诉我|"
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
_EXPLICIT_TIME = re.compile(r"(?:\d{4}年|去年|前年|今年)?(?:1[012]|0?[1-9]|十[一二]?|[一二三四五六七八九])月(?:份)?(?:开始|起)")
_PRICE = re.compile(r"金额|多少钱|多少元|价钱|价格|费用是多少|花了多少|花费多少|年费|收费|how much|amount")
_AMOUNT = re.compile(r"[¥￥$€£]\s*\d|\d+(?:[.,]\d+)?\s*(?:万|元|块|人民币|美元|港币|欧元|美金|rmb|usd|cny)|"
                     r"[一二三四五六七八九十百千万两]+(?:元|块|美元|欧元)|"
                     r"(?:花了?|花费|支付|转账|实付|售价|单价|合计)(?:我|约|大约|总共|共|了|为|是|\s){0,3}"
                     r"\d+(?![\d年月日天时分次个本只件张台])")
_COUNT = re.compile(r"(?:几|多少)(?:只|部|辆|套|份|台|张|箱|本|件|人)")
_NUMBER = re.compile(r"[\d一二三四五六七八九十几两]+\s*(?:只|部|辆|套|份|台|张|箱|次|本|件|人)")
_AGGREGATE = re.compile(r"一共|合计|总共|总计|总数|总量|总额|加起来|累计|合起来|算上|共计|总.{1,4}数|"
                        r"过(?:几|多少)|(?:几|多少)(?:个|种|家|场|回|次|门|顿|趟|位|项|段|座|部|届)|"
                        r"最多|最少|比.{1,30}(?:多|少|高|低|大|小)|[和与及].{1,16}(?:几|多少|分别)")
_OCCURRED = re.compile(r"(?:买|购入|购买|读|看|借|收到|送|领|租|交|完成|参加|办|拍|卖|售出|用|换|开|做)"
                       r"(?:过|到|完|好|了)|购入|售出")
_PLANNED = re.compile(r"想要?|考虑|打算|计划|准备|拟|将要|下周|可能|假设|没(?:有)?|还没|从未|不曾|未曾")
_ACQUIRED = re.compile("购买|购入|买[到过了下的]|下单|入手|订购")


def project(text):
    # Strip temporal and request prefixes before binding an explicit project label.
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


def requested_role(text):
    if re.search("对接人|接口人|联系人|谁对接", text):
        return "对接人"
    if "经办人" in text:
        return "经办人"
    if re.search("负责人|牵头人?|项目经理|谁(?:在)?负责|谁在管", text):
        return "负责人"
    return None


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


def facets(text):
    text = normalize(text)
    tags = {f"topic:{k}" for k, rule in _GROUPS.items() if rule.search(text)}
    tags.update("city:" + city for city in _PLACES if city in text)
    tags.update("city:" + city for alias, city in _ALIASES.items() if alias in text)
    description = re.sub(r"^(?:你好[, ]*)?小团(?:啊|呀)?[,!、\s]+", "", text)
    tags.update("person:" + p[0] for p in _PERSON.finditer(description) if p[0] not in ("小时", "小结", "老师"))
    label = project(text)
    if label:
        tags.add("project:" + label)
    owner = ownership(text)
    if owner:
        tags.add("person:" + owner[1])
        tags.add("topic:lead")
    return tags


def multiple(query):
    return bool(_AGGREGATE.search(query) or re.search(r"哪些|哪几|分别|各自|各是|各有|所有|"
                          r"过几|几种|多久|几天|多少天|最近几|比较|对比|先后|变化|之间|之前和|"
                          r"\b(?:how many|list all|compare|between|which ones|each|both)\b", query))


def alternatives(query, asked):
    """Only explicit lists may use evidence about one named subject at a time."""
    if not multiple(query) or re.search(r"之间|往返|单程|起降|出发|转机|中转|从.{1,16}到", query):
        return ()
    groups = []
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


def supported(query, text, asked, found):
    """Exclude mismatched entities and ungrounded requests before scoring relevance."""
    if any(tag not in found for tag in asked if tag.startswith(("city:", "project:", "person:"))):
        return False
    if _PRICE.search(query) and not _AMOUNT.search(text):
        return False
    if re.search(r"(?:几|多少)(?:次|回)", query):
        # Individual events can support a count. A bare location cannot.
        topics = {t for t in asked if t.startswith("topic:")}
        if topics and not topics.intersection(found):
            return False
    if _COUNT.search(query):
        aggregate = _AGGREGATE.search(query)
        if not _NUMBER.search(text) and not (aggregate and _OCCURRED.search(text)):
            return False
        if aggregate and (_PLANNED.search(text) or (_ACQUIRED.search(query) and not _ACQUIRED.search(text))):
            return False
        if "topic:book" in asked and "topic:book" not in found:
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
