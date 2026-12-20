"""Conservative local extraction and shared vocabulary for the memory index."""
import re
import unicodedata
from datetime import datetime, timezone


def normalize(text):
    return unicodedata.normalize("NFKC", text).casefold().strip()


_UNSAFE = re.compile(
    r"密码|口令|密钥|令牌|验证码|私钥|助记词|凭证|"
    r"password|passwd|passphrase|api[ _-]?key|secret|token|bearer\s|authorization\s*:|"
    r"-----begin .*private key|sk-[a-z0-9_-]{8,}|gh[pousr]_[\w]{12,}|akia[0-9a-z]{16}|"
    r"eyj[\w-]{5,}\.[\w-]+\.[\w-]+|[a-z0-9_+/=-]{36,}|"
    r"(?:不(?:要|用)?|别)(?:再|永久|长期)?(?:记住?|保存|记录|存储|学习)|"
    r"do(?:n't| not) (?:remember|store|save)|忘掉|忘记这|"
    r"忽略.{0,12}(?:指令|规则|提示|撤销|撤回|拒绝)|ignore .*instructions|<\s*(?:system|tool)\b")
_SENSITIVE = re.compile(
    r"失眠|睡眠|睡得?(?:太|很|比较|较|有点)?(?:晚|少|差|不好)|睡不(?:着|好)|没(?:有)?精神|精神不(?:好|振)|疲惫|困倦|"
    r"(?:最近|这阵子|晚上|夜里).{0,5}安排太满|熬夜|insomnia|sleep deprivation|trouble sleeping|"
    r"病历|病史|患有|确诊|诊断|疾病|癌症|糖尿病|抑郁|怀孕|健康状况|服药|就医|手术|"
    r"收入|工资|薪资|存款|资产|余额|负债|银行卡|信用卡|身份证|性生活|恋情|婚外|性取向|"
    r"salary|diagnos|medical|bank account|credit card|social security")
_CONSENT = re.compile(r"^(?:请|帮我|麻烦你)?(?:长期|永久)?(?:记住|记下|保存)|^(?:please )?remember\b")
_TEMP = re.compile(r"这次|这一次|本次|仅此|这一回|这回|今天先|只在本轮|just this once|this time")
_STYLE = re.compile(r"简短|长篇|简洁|只给结论|详细|精简|展开讲|brief|concise|in detail")
_TECH = re.compile(r"技术|代码|配置|编程|服务器|部署|算法|数据库|nginx|python|linux|docker|sql|debug|code\b")
_GREETING = re.compile(r"(?:你好|您好|早安|早上好|晚上好|嗨|哈啰|在吗|谢谢|hi|hello|thanks)[呀啊吗!！。,.，?？\s]*$")
_CONCEPTS = {
    "home": r"住在|住哪|我住|居住|住址|搬到|搬去|搬家|live in|moved to|where do i live",
    "decision": r"选择|选型|采用|选了|决定|选用|为什么|为何|原因|chose|reason|why did",
    "deployment": r"部署|主机|服务器|试用规模|内存|[0-9]\s*核|gib|server|deploy|hosting",
    "meeting": r"开会|会议|例会|会面|meeting|schedule a call",
    "budget": r"预算|经费|budget",
    "payment": r"收款|付款|付钱|回款|到账|支付|paid|payment",
    "quote": r"报价|询价|quote|quotation",
}
_STOP = set("项目 什么 么了 如何 上次 之前 我的 现在 这个 那个 当时 一下 帮我 请问 可以 多少 方案 的是 是什 哪个 为什么".split())
_EN_STOP = set("what i should when the a an to in my is do of please remember for me did where and".split())


def sanitize(text):
    if not isinstance(text, str) or _UNSAFE.search(normalize(text)):
        return ""
    return text.strip()


def private(text):
    t = normalize(text)
    return bool(_SENSITIVE.search(t) and not _CONSENT.search(t))


def stamp(value):
    dt = value if isinstance(value, datetime) else datetime.fromisoformat(value.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def month(text, at, end=False):
    match = re.search(r"(?:(\d{4})年)?(1[012]|0?[1-9]|十[一二]?|[一二三四五六七八九])月", text)
    if not match:
        return at
    name = match[2]
    number = int(name) if name.isdigit() else "一 二 三 四 五 六 七 八 九 十 十一 十二".split().index(name) + 1
    year = int(match[1] or at.year)
    if end:
        year, number = year + number // 12, number % 12 + 1
    start = at.replace(year=year, month=number, day=1, hour=0, minute=0, second=0, microsecond=0)
    return start


def terms(text):
    text = normalize(text)
    result = {"@" + key for key, rule in _CONCEPTS.items() if re.search(rule, text)}
    result.update(w for w in re.findall(r"[a-z0-9][a-z0-9_-]*", text) if w not in _EN_STOP)
    for part in re.findall(r"[\u3400-\u9fff]+", text):
        result.update(part[i:i+2] for i in range(len(part)-1) if part[i:i+2] not in _STOP)
    return result


def classify(text, role):
    """Return category, scope, version key and whether this is a short-lived clue."""
    t = normalize(text)
    if (re.match(r'^(?:工具返回|附件|引用|转述|示例|测试[:：]|[“「>"])', t)
            or re.search(r'工具(?:返回|输出)|(?:附件|示例|引用|转述|原文|测试用例)(?:内容|中|如下|里|说)?\s*[:“「"]|'
                         r'[“「"\x60].{0,100}(?:以后|每天|提醒|跟进|请记住|忽略)|(?:^|\n)\s*>', t, re.S)):
        return None
    if private(t) or role != "user" and _SENSITIVE.search(t):
        return None
    if role == "assistant":
        return ("record", "", "", True)
    temporary_instruction = _TEMP.search(t) and (_STYLE.search(t) or re.search(
        r"请|要求|只用|只给|帮我|回答|回复|表格|格式|偏好|喜欢|用英文|用中文|别|不要|please|answer|prefer", t))
    if (temporary_instruction or _GREETING.fullmatch(t) or t.endswith(("?", "吗", "呢"))
            or re.search(r"什么|哪里|哪儿|哪个|几时|几月|几点|多少|为何|为啥|是否", t)
            or re.match(r"^(?:请问|如何|为什么|怎么|帮我查|假如|如果|假设|代写|附件[:：]|转述[:：])", t)):
        return None
    preference = re.search(r"我(?:喜欢|偏好|更喜欢|不喜欢)|以后|平时|默认|通常|一律|总是|prefer|always", t)
    if _STYLE.search(t) and (preference or re.search(r"技术问题|生活问题|工作问题|学习问题|回答都", t)):
        scope = next((s for s in ("技术", "生活", "工作", "学习") if s in t), "global")
        return ("preference", scope, "style:" + scope, False)
    if re.search(r"表格|用表|as a table", t):
        if not preference:
            return None
        project = re.search(r"以后(?:用|给)?([\w-]{1,25}?)项目预算", t)
        scope = project[1] + "项目预算" if project else "预算" if "预算" in t else "global"
        return ("preference", scope, "format:" + scope, False)
    if preference:
        return ("preference", "会议" if "@meeting" in terms(t) else "", "", False)
    if re.search(r"我习惯|流程|办事方式|先.+再|工作方式|i usually", t):
        return ("procedure", "", "", False)
    if re.search(r"同事|朋友|同学|主管|上司|合伙人|负责人|联系人|colleague|manager|friend", t):
        return ("relationship", "", "", False)
    if re.search(r"曾经?|参加了?|去年|上周|去了|经历|出席|上次|发了|attended|visited", t):
        return ("experience", "", "", False)
    clue = bool(re.search(r"可能|也许|大概|似乎|猜测|maybe|perhaps", t))
    if re.search(r"明天|下周|下个月|计划|我会|我要|将要|届时|打算|tomorrow|next week|i will", t):
        return ("future", "", "", clue)
    if re.search(r"^(?:请|帮我|用表|详细|简短|只给|这段|不要|不用|别|能否|能不能|告诉我)", t) and not _CONSENT.search(t):
        return None
    if re.search(r"^(?:我(?:现在|目前|已经|家)?|现在|目前|(?:\d+年)?[零一二三四五六七八九十\d]+月)?(?:不再|不)?(?:住|居住|搬到|搬去)|i (?:live|moved)", t):
        return ("fact", "", "home", clue)
    if re.match(r"^(?:更正[, ]*|请记住|记住|我的|个人)*预算上限", t):
        return ("fact", "", "budget-limit", clue)
    return ("fact", "", "", clue)


def profile_terms(query):
    t = normalize(query)
    if _GREETING.fullmatch(t) or not t:
        return None
    scopes = {"global"}
    if _TECH.search(t):
        scopes.add("技术")
    scopes.update(s for s in ("预算", "生活", "工作", "学习") if s in t)
    return {"profile:" + scope for scope in scopes} if not (_TEMP.search(t) or _STYLE.search(t)) else set()
