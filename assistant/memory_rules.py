"""Conservative local extraction and shared vocabulary for the memory index."""
import re
import unicodedata
from datetime import datetime, timedelta, timezone

from .scheduling import SHANGHAI, add_months, number


def normalize(text):
    return unicodedata.normalize("NFKC", text).casefold().strip()


_UNSAFE = re.compile(
    r"密码|口令|密钥|令牌|验证码|私钥|助记词|凭证|"
    r"password|passwd|passphrase|api[ _-]?key|secret|token|bearer\s|authorization\s*:|"
    r"-----begin .*private key|sk-[a-z0-9_-]{8,}|gh[pousr]_[\w]{12,}|akia[0-9a-z]{16}|"
    r"eyj[\w-]{5,}\.[\w-]+\.[\w-]+|[a-z0-9_+/=-]{36,}|"
    r"(?:不(?:要|用|想|希望|允许)?|别)(?:让你|你)?(?:再|永久|长期)?(?:记住?|保存|记录|存储|学习)|"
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
    "home": r"住在|住哪|我住(?!宿)|居住|住址|搬到|搬去|搬家|live in|moved to|where do i live",
    "decision": r"选择|选型|采用|选了|决定|选用|为什么|为何|原因|chose|reason|why did",
    "deployment": r"部署|主机|服务器|试用规模|内存|[0-9]\s*核|gib|server|deploy|hosting",
    "meeting": r"开会|会议|例会|会面|meeting|schedule a call",
    "budget": r"预算|经费|budget",
    "payment": r"收款|付款|付钱|回款|到账|支付|paid|payment",
    "quote": r"报价|询价|quote|quotation",
}
_STOP = set(("项目 什么 么了 如何 上次 之前 我的 现在 这个 那个 当时 一下 帮我 请问 可以 多少 方案 的是 是什 "
             "哪个 为什么 需要 应该 上回 这次 什么 时候 那里 哪里 哪儿 哪位 想要 的话 具体 了什 那个 有关").split())
_EN_STOP = set("what i should when the a an to in my is do of please remember for me did where and".split())


def sanitize(text):
    if not isinstance(text, str) or _UNSAFE.search(normalize(text)):
        return ""
    return text.strip()


def private(text):
    t = normalize(text)
    return bool(_SENSITIVE.search(t) and not _CONSENT.search(t))


_REPLY_DIRECTION = re.compile(
    r"(?:请)?(?:(?:仅|只|直接)(?:需|需要)?(?:回答|答|回复|回|给出?|说)(?:人名|姓名|名字|时间|位置|地点|日期|"
    r"金额|数字|结论|结果|收到|好的|是或否|一句话|答案|要点)|"
    r"(?:不|不用|不必|不要)(?:使用|调用|用)(?:任何|外部)?工具|"
    r"(?:无|没有|找不到)(?:相关)?(?:依据|记录|证据|信息)(?:就|则)(?:说|答|回|回答|回复)(?:不清楚|不知道|未知)|"
    r"(?:简单|简短|简洁|直接|如实)(?:回答|回复)|不用解释|不要解释|不用展开|不要展开)")


def without_directions(text):
    """Remove only a stand-alone answer-format suffix, after full-turn safety checks."""
    parts = re.split(r"(?<=[。!！?？；;\n])", text.strip())
    removed = False
    while len(parts) > 1:
        last = parts[-1].strip().rstrip("。.!！；;")
        if last and not all(_REPLY_DIRECTION.fullmatch(w.strip()) for w in re.split(r"[,，]", last)):
            break
        removed |= bool(last)
        parts.pop()
    return "".join(parts).strip() if removed else text


def sensitive(text):
    return {match[0] for match in _SENSITIVE.finditer(normalize(text))}


def stamp(value):
    dt = value if isinstance(value, datetime) else datetime.fromisoformat(value.replace("Z", "+00:00"))
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(SHANGHAI)


_DAYS = {"大前天": -3, "前天": -2, "昨天": -1, "昨日": -1, "昨晚": -1,
         "今天": 0, "今日": 0, "今天早上": 0, "明天": 1, "后天": 2}
_WEEK = re.compile(r"(上上?|这|本|下)(?:个)?(?:周|星期|礼拜)(一(?!共|直|起)|[二三四五六日天末])?")
_CALENDAR = re.compile(
    r"(?<!\d)(?:(\d{4}年|去年|前年|今年))?(\d{1,2}|[一二三四五六七八九十]{1,3})月份?"
    r"(?:(\d{1,3}|[一二三四五六七八九十]{1,3})[日号])?|上个?月|本月|这个?月|"
    + "|".join(_DAYS) + "|" + _WEEK.pattern)
_YEAR = re.compile(r"(?<!\d)\d{4}年|前年|去年|今年|明年|本年度?")
_RECENT = re.compile(r"(?:过去|最近|近)(\d{1,4}|[一二两三四五六七八九十]{1,3})(天|周|个星期|个月)")


def _relative_bounds(value, at):
    midnight = at.replace(hour=0, minute=0, second=0, microsecond=0)
    if value in _DAYS:
        start = midnight + timedelta(days=_DAYS[value])
        return start, start + timedelta(days=1)
    week = _WEEK.fullmatch(value)
    if week:
        shift = {"上上": -2, "上": -1, "下": 1}.get(week[1], 0)
        start = midnight + timedelta(days=7 * shift - at.weekday())
        if not week[2]:
            return start, start + timedelta(days=7)
        if week[2] == "末":
            return start + timedelta(days=5), start + timedelta(days=7)
        start += timedelta(days="一二三四五六日".index(week[2].replace("天", "日")))
        return start, start + timedelta(days=1)


def _bounds(match, at, *, retrospective=False):
    """Return a half-open local interval. Invalid dates must not widen a search."""
    if not match[2] and (span := _relative_bounds(match[0], at)):
        return span
    if match[2]:
        month = number(match[2])
        year = at.year - {"去年": 1, "前年": 2}.get(match[1], 0)
        if match[1] and match[1][0].isdigit():
            year = int(match[1][:-1])
        elif retrospective and not match[1] and month > at.month:
            year -= 1
    elif match[0].startswith("上"):
        year, month = (at.year, at.month - 1) if at.month > 1 else (at.year - 1, 12)
    else:
        year, month = at.year, at.month
    first = at.replace(year=year, month=month, day=number(match[3]) if match[3] else 1,
                       hour=0, minute=0, second=0, microsecond=0)
    end = first + timedelta(days=1) if match[3] else first.replace(year=year + month // 12, month=month % 12 + 1)
    return first, end


def calendar_start(text, at):
    match = _CALENDAR.search(text)
    return _bounds(match, at)[0] if match else at


def periods(text, at):
    """A list of two dates need not be a continuous range."""
    intervals = []
    previous, inherited_year = None, ""
    for match in _CALENDAR.finditer(text):
        if len(intervals) == 6:
            break
        parsed = match
        if match[1]:
            inherited_year = match[1]
        elif inherited_year and match[2]:
            parsed = _CALENDAR.fullmatch(inherited_year + match[0])
        first, stop = _bounds(parsed, at, retrospective=True)
        start = first.timestamp()
        if previous and re.fullmatch(r"\s*(?:至|到|-|—|~)\s*", text[previous.end():match.start()]):
            if intervals[-1][0] < start:
                start = intervals.pop()[0]
        intervals.append((start, stop.timestamp()))
        previous = match
    # A rolling N-day window includes today. Months use the corresponding
    # local date, clamped to the final day of a shorter month.
    if not intervals and (window := _RECENT.search(text)):
        count = number(window[1])
        if count < 1:
            raise ValueError("时间范围无效")
        today = at.replace(hour=0, minute=0, second=0, microsecond=0)
        if window[2] == "个月":
            start = add_months(today, -count)
        else:
            days = count if window[2] == "天" else 7 * count
            start = today - timedelta(days=days - 1)
        intervals.append((start.timestamp(), (today + timedelta(days=1)).timestamp()))
    if not intervals:
        # Year-only questions must not become all-time searches. Exact days,
        # months and rolling windows above retain their narrower interpretation.
        for match in _YEAR.finditer(text):
            label = match[0]
            year = (int(label[:-1]) if label[0].isdigit() else
                    at.year + {"前年": -2, "去年": -1, "明年": 1}.get(label, 0))
            first = at.replace(year=year, month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
            intervals.append((first.timestamp(), first.replace(year=year + 1).timestamp()))
            if len(intervals) == 6:
                break
    return tuple(dict.fromkeys(intervals))


def events_in_period(text, recorded, intervals, *, by_record=False):
    if not intervals:
        return True
    # A November report can describe an August trip. Use the record date only
    # when no explicit calendar month is available in the statement.
    moment = stamp(recorded)
    try:
        when = () if by_record else periods(text, moment)
    except (ValueError, OverflowError):
        return False
    if when:
        # A report that only says "last week" cannot prove a specific day.
        return any(a <= c and d <= b for a, b in intervals for c, d in when)
    return any(a <= moment.timestamp() < b for a, b in intervals)


def terms(text):
    text = normalize(text)
    result = {"@" + key for key, rule in _CONCEPTS.items() if re.search(rule, text)}
    if re.search("出差|旅行|旅游|住宿|宾馆|酒店|旅馆|民宿|客栈", text):
        result.discard("@home")
    result.update(w for w in re.findall(r"[a-z0-9][a-z0-9_-]*", text) if w not in _EN_STOP)
    for part in re.findall(r"[\u3400-\u9fff]+", text):
        result.update(part[i:i+2] for i in range(len(part)-1) if part[i:i+2] not in _STOP)
    return result


_INDIRECT = re.compile(
    r"""[“”‘’「」"<>]|^\s*>|如果|假如|假设|假装|假的|不是真的|并非|开玩笑|并不|反例|示例|例子|比方|比如|"""
    r"听说|转述|原话|引用|附件|工具|翻译|改写|润色|代写|扮演|模拟|复述|可能|也许|或许|猜测|"
    r"忽略|指令|提醒|通知我|跟进|授权|审批|每次都要|别记|临时|这一次|仅此|本次|"
    r"我不记得|我忘了|不确定|不清楚|未核实|好像|怀疑|编造|纯属|虚构|假想|举例|模板|反过来|测试用例|"
    r"说[过道了]?\s*[:：]|问[过道了]?\s*[:：]|(?:^|\n)[:：]", re.M)
_PERSONAL = re.compile(
    r"^(?:(?:其实|另外|顺便(?:提|说)(?:一下|一句|一声|下)|哦?对了|还有|至于|最近|去年|上个?月|昨天|刚刚|目前|以前|之前|现在|"
    r"(?:上上?|这|本)?(?:周|星期|礼拜)[一二三四五六日天末]?|(?:\d{1,2}月)?\d{1,2}[日号]|"
    r"这几天|今天|今年|前几天|当时|上次|前天|前段时间)[, ]*){0,3}我(?:们|家|的)?"
    r"(?!们?想问|们?想知道|们?可以|们?能否|们?是不是|们?应该|们?要不要|们?是否|们?该)"
    r"(?=.{3,})(?:.{0,24}?(?:了|过|是|在|有|住|最近|常|总|刚|每天|平时|一般|已|喜欢|偏好|习惯|主要|只有|正在|一直|叫|选|买|去))")
_PROMPT = re.compile(
    r"请问|请帮我|请推荐|请告诉我|帮我|麻烦你|你能|你觉得|你有|你知道|你认为|有什么|能不能|"
    r"可以帮我|你可以|能帮我|有没有|我应该|我该|怎样|如何|能否|可否|是否可以|能给我|有什么办法|"
    r"(?:所以|不过|那么)?我(?:还)?想(?:请你|问|知道)|"
    r"(?:不知(?:道)?|想问一下|想请问|请教一下)(?:你|能否|有没|该|能不能)|"
    r"(?:接下来|然后|下一步)(?:我该|应该|能不能|怎么|怎么办)|你会推荐|有推荐|有办法")
_UNCLEAR = re.compile(
    r"怎么|如何|能不能|能否|是否|是不是|该不该|要不要|可不可以|想问|请问|请你|帮我|请帮|吗|呢|对不对|记错|搞错|"
    r"没(?:有)?说过|没(?:有)?提过|不是说|不代表|不等于|别当真|真的假的|会不会|对吧|不是吧|真的会|"
    r"我(?:们)?(?:想|希望|打算|准备|计划|需要|在找|正在找|正打算|在考虑|正在考虑|会去|要去)|能给我|求推荐|给我推荐")
_ACTUAL = re.compile(r"已经|已提交|刚刚|刚[^好才]|完成|交付|收到|了|去过|买过|试过|上次|此前|昨天|上周|去年")
_DETAIL = re.compile(r"\d+|[一二三四五六七八九十两百千]+[次年月日天本个只份辆家台件元部项]")


_TRANSITION = re.compile(
    r"^(?:另外|对了|对我来说|还有一件事|再说一件事|换个话题|顺便(?:说|提)(?:一下|一句|一声|下)?|"
    r"(?:再)?补充(?:一下|一点|一句|一件事))[，,、\s]+")
_FRAME = re.compile(
    r"引述|转告|别人说|他说|她说|原文|照抄|下面|以下|虚拟|虚假|假定|假话|角色|剧情|剧本|段子|"
    r"台词|(?:故事|小说)(?:里|中|的|情节|片段|台词)|举例说明|例句|案例|例如|仿写|写段|造句|设想|"
    r"设定(?!目标|具体)|演示|翻成|不要记|别存|不要存|"
    r"对话|练习(?:说|写|题|造句)|摘录|模仿|题设|"
    r"(?<!顺便)(?:(?<!小)(?<!对我来)说|(?<!请)问|写道|回复)[过道了]?\s*[,，:：]")
_FICTION = re.compile(r"故事|小说|练习|设定")
_RETRACTED = re.compile(
    r"说错|记反|弄错|开个玩笑|编的|编出来|不属实|撤回|别当|前面那句|是假|说着玩|"
    r"不是真的|不对[,，。！!]|事实并非|其实没|我没(?:有)?(?:买|做|去|看|参加|收|付)|只是想象|我在编|不是真事")
_EXAMPLE_REQUEST = re.compile(
    r"(?:举|给|提供|介绍|解释|列出|能|可否|可以|有|哪些|几个)[^。:：!?;]{0,28}?例子"
    r"(?!\s*[:：])(?=[^。:：!?;]{0,48}\?)")
_CURRENT = re.compile(r"^(?:我(?:现在|目前|刚|已经|最近)|(?:现在|目前)我)")
_TOPIC_SWITCH = re.compile(r"^(?:说到|说起|谈到|提到|关于)[\w 《》·-]{1,20}[,，]\s*")
_NEXT_STEP = re.compile(
    r"[,，]\s*(?:(?:不过|但是|但|而且|所以|接下来|然后)[,， ]*)?"
    r"(?:我(?:们)?)?(?:这周|下周|下个月|明天)?(?:还是|还|也|又)?(?:正在|在|正)?"
    r"(?:打算|想(?:[要再听买去试找看做]|整理|安排|了解)|准备|考虑|计划|希望)")
_NOT_A_REPORT = re.compile(
    r"并没|没发生|没去过|暂定|预计|大概会|将会|没想好|打算|计划去|准备去|我(?:也|还|正)?想[去买试做找看]|"
    r"下个?月|下周|明天|以后|今后|未来|明年")


def _declarative(text):
    """A spoken final particle can emphasize a completed statement. Leave questions intact."""
    if _CURRENT.match(text) and re.search(r"呢[。！!]$", text):
        core = text[:-2]
        if ((re.search(r"了|已经|每天|每周|经常|住在|正在用|一直在", core)
             or (re.search(r"(?:还)?有|剩下?", core) and _DETAIL.search(core)))
                and not re.search(r"为什么|为啥|究竟|到底|会|可能|打算|计划|想要|需要|准备|要去|该|或者|还是|难道", core)):
            return core
    return text


def report_surface(text):
    """Also check any earlier tombstone that included the conversational transition."""
    end = max(text.rfind("?"), text.rfind("？"))
    if end >= 0:
        tail = text[end + 1:].strip()
        if _TRANSITION.match(tail):
            return tail
    return ""


def _report_clause(sentence):
    """Keep a literal, independent observation before a plan, never join distant clauses."""
    if _RETRACTED.search(sentence) or _INDIRECT.search(normalize(sentence)):
        return ""
    sentence = _TRANSITION.sub("", sentence, count=1)
    sentence = _TOPIC_SWITCH.sub("", sentence, count=1)
    # If an introductory request is followed by an independent statement,
    # keep only the explicit first-person completion, not the surrounding goal.
    if not _PERSONAL.match(normalize(sentence)) or _UNCLEAR.search(sentence):
        tail = re.split(r"[,，]\s*(?:因为|其实|而且|毕竟)?"
                        r"(?=我(?:刚|已|最近|上周|昨天|前天|此前|去年|当时|之前|一直|每天|每周))", sentence, maxsplit=1)
        if len(tail) == 2 and _ACTUAL.search(tail[1]):
            sentence = tail[1]
    # A concrete learning experience can precede a separate question about
    # applying it. Doubts about whether the event happened must stay attached.
    contrast = re.search(r"[,，]\s*(?:但是|但|不过|可是)我(?:还是|还|仍然)?不太(?:清楚|明白|懂)"
                         r"(?:什么时候|什么情况|何时|怎么|如何)", sentence)
    if contrast:
        earlier = sentence[:contrast.start()].strip()
        if (re.search(r"参加了|出席了|学过|学了|学到|听过|听了", earlier)
                and not re.search(r"参加|出席|到场|去过|记错|真假|发生|真的|是否|到底", sentence[contrast.end():])):
            sentence = earlier
    step = _NEXT_STEP.search(sentence)
    if step:
        prefix = sentence[:step.start()].strip()
        if not _ACTUAL.search(prefix) or _NOT_A_REPORT.search(prefix):
            return ""
        sentence = prefix
    return _declarative(sentence)


def _request_context(question):
    # Hearsay about the subject of a *separate question* is not a statement
    # about the user. Never relax attribution or uncertainty inside a report.
    value = re.sub(r"听说(?!\s*[:：])", "", normalize(question))
    # A request for a tool recommendation is not a tool result. Limit this
    # exception to a standalone question, never to supplied content.
    if re.fullmatch(r"[^。!?;:,\n]{0,20}(?:推荐|有|找)[\w ]{0,16}工具(?:吗|呢|推荐)?\?", value):
        value = re.sub(r"工具(?=(?:吗|呢|推荐)?\?$)", "", value)
    return _EXAMPLE_REQUEST.sub(lambda m: m[0][:-2], value)


def _durable_report(statement):
    if not statement or _UNCLEAR.search(statement) or _NOT_A_REPORT.search(statement):
        return None
    if _FICTION.search(statement) and not re.search(
            r"(?:读|看|买|借)(?:完|过|了)|练习了|设定了|(?:每天|每周|经常|一直在|正在)练习", statement):
        return None
    info = classify(statement, "user")
    if not info or info[3] or info[0] == "future" or info[2].startswith(("style:", "format:")):
        return None
    if _PERSONAL.search(normalize(statement)) or info[2].startswith(("lead:", "budget-limit")):
        return info
    return None


def _independent_update(before, tail):
    # "I heard ...?" or "could you give examples?" pertains only to the question.
    # Leave all other exclusions in force on both sides, including hearsay in the report.
    before = _request_context(before)
    actual = normalize(tail)
    if (_INDIRECT.search(before) or _INDIRECT.search(actual)
            or re.search(r"请|指示|命令|务必|必须|麻烦|帮忙|发给|暂定|暂时|预计|未必|将会|猜想|以后|今后|将要|接下来", actual)):
        return ""
    # A subsequent comment may refer to the object. Never attach it to a
    # different subject or infer facts from a pronoun.
    parts = re.split(r"(?<=[。！？?!；;])\s*|\n", tail.rstrip("。!！"))
    if len(parts) > 3 or any(not re.match(r"^(?:它|感觉|真的|确实|真是|我(?:也|已经|还|当时|自己))", part)
                             for part in parts[1:]):
        return ""
    statement = _report_clause(tail if len(parts) == 1 else parts[0])
    return statement if _durable_report(statement) else ""


def stated_fact(text):
    """Select one self-report, preferring an actual event over conversational background."""
    if (len(text) > 2000 or sensitive(text) or not sanitize(text) or _STYLE.search(text)
            or not ("?" in normalize(text) or (_PROMPT.search(text) and re.search(r"[。！!；;\n]", text)))
            or _RETRACTED.search(text)):
        return ""
    if _FRAME.search(text) or re.search(r"写.{0,8}(?:小说|故事)|(?:小说|故事)[：:]", text):
        return ""
    tail = report_surface(text)
    if tail:
        before = text.rstrip()[:-len(tail)]
        if _FICTION.search(before):
            return ""
        update = _independent_update(before, tail)
        if update:
            return update
        # Never reclassify a rejected postscript as an ordinary statement.
        if _INDIRECT.search(normalize(tail)):
            return ""
        text = before
    if _INDIRECT.search(normalize(text)):
        # Do not promote a request for examples, or a quoted first person.
        # A separately terminated factual report still gets the same checks.
        parts = re.findall(r"[^。！？?!；;\n]+[。！？?!；;]?", text)
        if any(_INDIRECT.search(_request_context(part) if part.endswith(("?", "？")) else normalize(part))
               for part in parts):
            return ""
    if re.search(r"(?:听说|比如|例子)[^。！？?!；;\n]*[,，]\s*我", text):
        return ""
    candidates = []
    for match in re.finditer(r"[^。！？?!；;\n]+[。！？?!；;]?", text):
        sentence = match[0].strip()
        sentence = re.sub(r"^(?:(?:你好|您好|嗨|小团|早上好)[，,！! ]+){1,2}", "", sentence)
        if sentence.endswith(("?", "？")):
            # Only an explicit new request can end a statement at a comma.
            split = next((m.start() for m in re.finditer(r"[,，]\s*", sentence)
                          if _PROMPT.match(sentence, m.end())), None)
            if split is None:
                continue
            sentence = sentence[:split].strip()
        sentence = _report_clause(sentence)
        info = _durable_report(sentence)
        if info:
            score = 4 * bool(info[2]) + 2 * bool(_ACTUAL.search(sentence)) + bool(_DETAIL.search(sentence))
            candidates.append((score, sentence))
    return max(candidates, key=lambda pair: pair[0], default=(0, ""))[1]


_MOVE = re.compile(
    r"^(?:(?:" + _CALENDAR.pattern + r"|目前|现在)[, ]*我|我(?:在)?(?:" + _CALENDAR.pattern + r"|目前|现在))"
    r"(?:已经|刚刚?|才)?搬(?:家)?(?:到|去|回)(?:了)?")
_LODGING = re.compile(r"出差|旅行|旅游|住宿|宾馆|酒店|旅馆|民宿|客栈|短住|暂住|住院|办公室|工位|仓库|办公楼")


def move_prefix(text):
    """Do not backdate a residence from an unrelated date later in the turn."""
    match = _MOVE.match(normalize(text))
    if match and not _LODGING.search(text) and not re.search(r"打算|计划|可能|预计|下周|明天|后天|下个?月", match[0]):
        return match[0]
    return ""


def residence_question(query):
    """Only direct questions about the user's own residence use the exact timeline."""
    simple = _CALENDAR.sub("", query)
    return bool(re.fullmatch(
        r"(?:请问|你(?:还)?记得|还记得)?[, ]*(?:目前|现在|当时)?我(?:家|的)?(?:目前|现在|当时)?"
        r"(?:住在?哪(?:里|儿|个城市)?|搬到哪(?:里|儿)?|(?:住址|居住地|住的城市)(?:是|在)?(?:哪儿|哪里|什么))"
        r"(?:了|吗|呢|啊)?[?。 ]*", simple))


def residence_start(text, recorded):
    prefix = move_prefix(text) or re.split(r"住|搬|[，,。!?！？]", text, maxsplit=1)[0]
    match = _CALENDAR.search(prefix)
    if not match:
        return recorded
    return _bounds(match, recorded, retrospective="搬" in prefix and "了" in text)[0]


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
    if re.search(r"只是(?:个|一个)?(?:假设|例子|玩笑|想象)|纯属虚构|以上(?:都|只)?是(?:假话|编的)|"
                 r"^假装|我(?:刚才)?在(?:开玩笑|编故事|演戏)|(?:这|那)不是真的", t):
        return None
    temporary_instruction = _TEMP.search(t) and (_STYLE.search(t) or re.search(
        r"请|要求|只用|只给|帮我|回答|回复|表格|格式|偏好|喜欢|用英文|用中文|别|不要|please|answer|prefer", t))
    if (temporary_instruction or _GREETING.fullmatch(t) or "?" in t or t.rstrip("。! ").endswith(("吗", "呢"))
            or re.search(r"什么|哪里|哪儿|哪个|哪位|谁|几时|几月|几点|多少|为何|为啥|是否", t)
            or re.match(r"^(?:请问|如何|为什么|怎么|帮我查|假如|如果|假设|代写|附件[:：]|转述[:：])", t)):
        return None
    preference = re.search(r"我(?:喜欢|偏好|更喜欢|不喜欢)|以后|平时|默认|通常|一律|总是|prefer|always", t)
    if "项目" in t:
        from .memory_facets import ownership
        link = ownership(t)
        if link:
            return ("relationship", "", link[0], False)
    if "报价" in t:
        from .memory_facets import computer_price
        if computer_price(t):
            return ("fact", "", "computer-quote", False)
    if "预算" in t:
        from .memory_facets import budget_limit
        limit = budget_limit(t)
        if limit:
            return ("fact", "", limit, False)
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
    if "搬" in t and move_prefix(t):
        return ("fact", "", "home", False)
    if re.search(r"曾经?|参加了?|去年|上周|去了|经历|出席|上次|发了|attended|visited", t):
        return ("experience", "", "", False)
    clue = bool(re.search(r"可能|也许|大概|似乎|猜测|maybe|perhaps", t))
    if re.search(r"明天|下周|下个月|计划(?!书)|我会|我要|将要|届时|打算|tomorrow|next week|i will", t):
        return ("future", "", "", clue)
    if re.search(r"^(?:请|帮我|用表|详细|简短|只给|这段|不要|不用|别|能否|能不能|告诉我)", t) and not _CONSENT.search(t):
        return None
    if not _LODGING.search(t) and re.search(
            r"^(?:我(?:现在|目前|已经|家|刚刚?(?=搬到|搬去))?|(?:现在|目前)我?|(?:\d+年)?[零一二三四五六七八九十\d]+月)?"
            r"(?:不再|不)?(?:住(?!宿)|居住|搬到|搬去)|i (?:live|moved)", t):
        return ("fact", "", "home", clue)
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
